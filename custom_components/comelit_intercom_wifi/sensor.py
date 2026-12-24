"""Diagnostic sensors for the doorbell push: last message received, channel expiry."""
from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import SIGNAL_HEALTH
from .entity import hub_device_info


async def async_setup_entry(hass, entry, async_add_entities):
    if entry.runtime_data.doorbell is not None:
        async_add_entities([ComelitLastPush(entry), ComelitChannelExpires(entry)])


class _HealthSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _key = ""

    def __init__(self, entry) -> None:
        self._entry = entry
        # Kept here: the state is still read (to be stored) after the doorbell has stopped
        self._health = entry.runtime_data.doorbell.health
        self._attr_translation_key = self._key
        self._attr_unique_id = f"{entry.entry_id}_{self._key}"
        self._attr_device_info = hub_device_info(entry)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(
            self.hass, f"{SIGNAL_HEALTH}_{self._entry.entry_id}", self._updated))

    @callback
    def _updated(self) -> None:
        self.async_write_ha_state()


class ComelitLastPush(_HealthSensor, RestoreSensor):
    """When the cloud last delivered anything on our channel (rings, call events...)."""

    _key = "last_push"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Survive restarts: pushes are rare, so the last one is worth keeping.
        if self._health.last_push is None and (last := await self.async_get_last_sensor_data()):
            if isinstance(last.native_value, datetime):
                self._health.last_push = last.native_value

    @property
    def native_value(self) -> datetime | None:
        return self._health.last_push


class ComelitChannelExpires(_HealthSensor):
    """Expiry of our push channel; it is renewed automatically 30 days before."""

    _key = "channel_expires"

    @property
    def native_value(self) -> datetime | None:
        return self._health.channel_expires
