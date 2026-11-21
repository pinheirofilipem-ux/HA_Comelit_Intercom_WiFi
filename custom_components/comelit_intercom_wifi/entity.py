"""Device identity shared by the entities.

- Endpoint entities (live camera, release buttons): one device per discovered endpoint,
  linked to the account ("hub") device.
- Doorbell entities (event, snapshot, ringing, snapshot camera): the hub device.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .api import Endpoint
from .const import DOMAIN, MANUFACTURER


def hub_device_info(entry: ConfigEntry) -> DeviceInfo:
    return DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})


class ComelitEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, endpoint: Endpoint):
        self.entry = entry
        self.endpoint = endpoint
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, endpoint.id)},
            name=endpoint.name,
            manufacturer=MANUFACTURER,
            model="ViP endpoint",
        )
        if hub_id := getattr(entry.runtime_data, "hub_device_id", None):
            self._attr_device_info["via_device_id"] = hub_id

    def start_reauth(self):
        self.entry.async_start_reauth(self.hass)


def endpoint_unique_id(entry: ConfigEntry, endpoint_id: str, kind: str) -> str:
    return f"{entry.unique_id}_{endpoint_id}_{kind}"
