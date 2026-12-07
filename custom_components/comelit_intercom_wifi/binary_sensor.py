"""Binary sensor that is ON while the bell is ringing: one ON transition per call.

Link it to a HomeKit camera as the doorbell trigger. It turns ON when this call's snapshot
has arrived (or after SNAPSHOT_WAIT seconds), so the notification shows the right picture,
and OFF on answered / missed_call (or after RING_MAX seconds).
"""
from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_call_later

from .entity import hub_device_info
from .const import (EVENT_ANSWERED, EVENT_MISSED_CALL, EVENT_RING, RING_MAX,
                    SIGNAL_DOORBELL, SIGNAL_HEALTH, SIGNAL_SNAPSHOT, SNAPSHOT_WAIT)


async def async_setup_entry(hass, entry, async_add_entities):
    if entry.runtime_data.doorbell is not None:
        async_add_entities([ComelitRinging(entry), ComelitPushConnected(entry)])


class ComelitRinging(BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "ringing"
    _attr_icon = "mdi:bell-ring"
    _attr_is_on = False

    def __init__(self, entry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_ringing"
        self._attr_device_info = hub_device_info(entry)
        self._call_id: str | None = None
        self._pending = False
        self._wait_cancel = None
        self._off_cancel = None

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(
            self.hass, f"{SIGNAL_DOORBELL}_{self._entry.entry_id}", self._on_event))
        self.async_on_remove(async_dispatcher_connect(
            self.hass, f"{SIGNAL_SNAPSHOT}_{self._entry.entry_id}", self._on_snapshot))
        self.async_on_remove(self._cancel_all)

    @callback
    def _cancel_wait(self) -> None:
        if self._wait_cancel:
            self._wait_cancel()
            self._wait_cancel = None

    @callback
    def _cancel_all(self) -> None:
        self._cancel_wait()
        if self._off_cancel:
            self._off_cancel()
            self._off_cancel = None

    @callback
    def _set(self, on: bool) -> None:
        if self._attr_is_on != on:
            self._attr_is_on = on
            self.async_write_ha_state()

    @callback
    def _on_event(self, evt: dict) -> None:
        kind = evt.get("event_type")
        if kind == EVENT_RING:
            self._cancel_all()
            self._set(False)              # so a second call is a fresh OFF -> ON transition
            self._call_id = str(evt.get("call_id") or "")
            self._pending = True
            self._wait_cancel = async_call_later(self.hass, SNAPSHOT_WAIT, self._wait_done)
        elif kind in (EVENT_ANSWERED, EVENT_MISSED_CALL):
            call_id = str(evt.get("call_id") or "")
            if not call_id or call_id == self._call_id:
                self._cancel_all()
                self._pending = False
                self._set(False)

    @callback
    def _on_snapshot(self, payload: dict) -> None:
        if self._pending and str(payload.get("call_id") or "") == self._call_id:
            self._start()

    @callback
    def _wait_done(self, _now) -> None:
        self._wait_cancel = None
        if self._pending:
            self._start()

    @callback
    def _start(self) -> None:
        self._pending = False
        self._cancel_wait()
        self._set(True)
        self._off_cancel = async_call_later(self.hass, RING_MAX, self._expire)

    @callback
    def _expire(self, _now) -> None:
        self._off_cancel = None
        self._set(False)


class ComelitPushConnected(BinarySensorEntity):
    """ON while doorbell events can arrive: FCM connected and the last channel check OK."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "push_connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_push_connected"
        self._attr_device_info = hub_device_info(entry)

    @property
    def _health(self):
        return self._entry.runtime_data.doorbell.health

    @property
    def is_on(self) -> bool:
        return self._health.connected and self._health.check_ok

    @property
    def extra_state_attributes(self) -> dict:
        h = self._health
        return {
            "fcm_connected": h.connected,
            "channel_check_ok": h.check_ok,
            "last_channel_check": h.last_check.isoformat() if h.last_check else None,
            "consecutive_check_failures": h.check_failures,
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(
            self.hass, f"{SIGNAL_HEALTH}_{self._entry.entry_id}", self.async_write_ha_state))
