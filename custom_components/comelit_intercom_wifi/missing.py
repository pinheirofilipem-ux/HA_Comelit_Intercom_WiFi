"""Known endpoints that Comelit left out of the device list.

The cloud sometimes returns an incomplete list (or an endpoint without its capability). The
door button or camera is then not created and Home Assistant only shows it as "no longer
provided". Here that is reported in Repairs, and the list is requested again until the
endpoint is back; reloading the entry then restores its entities under the same ids.
"""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later

from .api import ComelitAuthError, ComelitClient, ComelitError, Endpoint
from .const import CONF_ENABLE_VIDEO, DOMAIN, ISSUE_MISSING
from .entity import endpoint_unique_id

_LOGGER = logging.getLogger(__name__)
RETRY_MINUTES = (1, 2, 5, 15, 30)      # the last one repeats


def missing_entities(hass: HomeAssistant, entry: ConfigEntry,
                     endpoints: list[Endpoint]) -> dict[str, str]:
    """{unique_id: device name} of registered endpoint entities that `endpoints` lacks.

    Disabled entities do not count, and deleting an entity makes it unknown again.
    """
    kinds = ["activate"]
    if entry.options.get(CONF_ENABLE_VIDEO, True):
        kinds.append("camera")
    provided = {endpoint_unique_id(entry, ep.id, "activate") for ep in endpoints if ep.power}
    provided |= {endpoint_unique_id(entry, ep.id, "camera") for ep in endpoints if ep.camera}
    devices = dr.async_get(hass)
    result = {}
    for entity in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        if (entity.disabled_by is not None or entity.unique_id in provided
                or not entity.unique_id.startswith(f"{entry.unique_id}_")
                or not entity.unique_id.endswith(tuple(f"_{kind}" for kind in kinds))):
            continue
        device = devices.async_get(entity.device_id) if entity.device_id else None
        result[entity.unique_id] = (
            (device and (device.name_by_user or device.name)) or entity.entity_id)
    return result


class MissingEndpoints:
    """Reports the missing endpoints of one loaded entry and waits for them."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: ComelitClient) -> None:
        self._hass = hass
        self._entry = entry
        self._client = client
        self._issue_id = f"{ISSUE_MISSING}_{entry.entry_id}"
        self._attempt = 0
        self._cancel: CALLBACK_TYPE | None = None
        self._stopped = False

    @callback
    def async_start(self, endpoints: list[Endpoint]) -> None:
        if missing := self._report(endpoints):
            _LOGGER.warning(
                "Comelit did not return these known devices: %s. Their entities are "
                "unavailable; asking again until they are back",
                ", ".join(sorted(set(missing.values()))))
            self._schedule()

    @callback
    def async_stop(self) -> None:
        self._stopped = True
        if self._cancel is not None:
            self._cancel()
            self._cancel = None
        ir.async_delete_issue(self._hass, DOMAIN, self._issue_id)

    @callback
    def _report(self, endpoints: list[Endpoint]) -> dict[str, str]:
        missing = missing_entities(self._hass, self._entry, endpoints)
        if missing:
            ir.async_create_issue(
                self._hass, DOMAIN, self._issue_id, is_fixable=False,
                severity=ir.IssueSeverity.WARNING, translation_key=ISSUE_MISSING,
                translation_placeholders={
                    "title": self._entry.title,
                    "devices": ", ".join(sorted(set(missing.values())))})
        else:
            ir.async_delete_issue(self._hass, DOMAIN, self._issue_id)
        return missing

    @callback
    def _schedule(self) -> None:
        minutes = RETRY_MINUTES[min(self._attempt, len(RETRY_MINUTES) - 1)]
        self._attempt += 1
        self._cancel = async_call_later(self._hass, minutes * 60, self._async_check)

    async def _async_check(self, _now=None) -> None:
        self._cancel = None
        loaded = self._entry.runtime_data.endpoints
        try:
            endpoints = await self._client.discover()
        except ComelitAuthError:
            if not self._stopped:       # signing in again reloads the entry
                self._entry.async_start_reauth(self._hass)
            return
        except ComelitError as err:
            _LOGGER.debug("Could not ask for the missing Comelit devices: %s", err)
            endpoints = loaded
        if self._stopped:
            return
        # Compare with what is loaded now: the user may have deleted an entity meanwhile.
        before = missing_entities(self._hass, self._entry, loaded)
        after = missing_entities(self._hass, self._entry, endpoints)
        if after.keys() < before.keys():    # some are back and none of the others was lost
            _LOGGER.info("Missing Comelit devices are back, reloading")
            self._hass.config_entries.async_schedule_reload(self._entry.entry_id)
        elif self._report(loaded):
            self._schedule()
