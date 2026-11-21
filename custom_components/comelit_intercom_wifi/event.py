"""Doorbell event entity: ring / answered / missed_call (events carry endpoint_id, call_id).

Attributes tell a display (wall tablet, dashboard) what to show and press on a ring:
- camera_entity: the option, or else this integration's own live camera of the entrance;
- release_entity: the option, or else this integration's own door release button;
- snapshot_entity (on each event): the image entity that receives this call's snapshot.
"""
from __future__ import annotations

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .api import Endpoint
from .const import CONF_CAMERA_ENTITY, CONF_RELEASE_ENTITY, DOMAIN, EVENT_TYPES, SIGNAL_DOORBELL
from .entity import endpoint_unique_id, hub_device_info


async def async_setup_entry(hass, entry, async_add_entities):
    if entry.runtime_data.doorbell is not None:
        async_add_entities([ComelitDoorbell(entry)])


def default_camera_endpoint(endpoints: list[Endpoint], videos) -> Endpoint | None:
    """The entrance camera: a CAMERA-category video endpoint, else any video endpoint."""
    cams = [ep for ep in endpoints if ep.camera and ep.id in videos]
    return next((ep for ep in cams if "CAMERA" in ep.categories), cams[0] if cams else None)


def default_release_endpoint(endpoints: list[Endpoint]) -> Endpoint | None:
    """The door lock: a lock-like PowerController endpoint, else the first one."""
    powers = [ep for ep in endpoints if ep.power]
    lockish = ("LOCK", "SMARTLOCK", "DOOR")
    return next((ep for ep in powers if any(c in ep.categories for c in lockish)),
                powers[0] if powers else None)


class ComelitDoorbell(EventEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "doorbell"
    _attr_device_class = EventDeviceClass.DOORBELL
    _attr_event_types = EVENT_TYPES

    def __init__(self, entry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_doorbell"
        self._attr_device_info = hub_device_info(entry)

    def _registry_entity(self, domain: str, unique_id: str) -> str | None:
        return er.async_get(self.hass).async_get_entity_id(domain, DOMAIN, unique_id)

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        opts, data = self._entry.options, self._entry.runtime_data
        attrs: dict[str, str] = {}
        camera = opts.get(CONF_CAMERA_ENTITY)
        if not camera and (ep := default_camera_endpoint(data.endpoints, data.videos)):
            camera = self._registry_entity("camera", endpoint_unique_id(self._entry, ep.id, "camera"))
        release = opts.get(CONF_RELEASE_ENTITY)
        if not release and (ep := default_release_endpoint(data.endpoints)):
            release = self._registry_entity(
                "button", endpoint_unique_id(self._entry, ep.id, "activate"))
        if camera:
            attrs[CONF_CAMERA_ENTITY] = camera
        if release:
            attrs[CONF_RELEASE_ENTITY] = release
        return attrs

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(
            self.hass, f"{SIGNAL_DOORBELL}_{self._entry.entry_id}", self._handle))

        # The camera / button entities may be registered after this one, or renamed later:
        # refresh the display attributes whenever such an entity changes in the registry.
        @callback
        def _relevant(data) -> bool:
            return str(data.get("entity_id", "")).split(".")[0] in ("camera", "button")

        @callback
        def _registry_updated(_event) -> None:
            self.async_write_ha_state()

        self.async_on_remove(self.hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, _registry_updated, event_filter=_relevant))

    @callback
    def _handle(self, evt: dict) -> None:
        extra = {k: evt[k] for k in ("endpoint_id", "call_id") if evt.get(k)}
        snapshot_entity = self._registry_entity("image", f"{self._entry.entry_id}_snapshot")
        if snapshot_entity:
            extra["snapshot_entity"] = snapshot_entity
        self._trigger_event(evt["event_type"], extra)
        self.async_write_ha_state()
