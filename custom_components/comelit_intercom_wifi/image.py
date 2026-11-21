"""Image entity holding the snapshot of the last call (also kept on disk to survive restarts)."""
from __future__ import annotations

from homeassistant.components.image import ImageEntity
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.util import dt as dt_util

from .const import SIGNAL_SNAPSHOT
from .entity import hub_device_info
from .snapshot import async_load_snapshot, placeholder_image


async def async_setup_entry(hass, entry, async_add_entities):
    if entry.runtime_data.doorbell is not None:
        async_add_entities([ComelitSnapshotImage(hass, entry)])


class ComelitSnapshotImage(ImageEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "snapshot"
    _attr_content_type = "image/jpeg"

    def __init__(self, hass, entry) -> None:
        super().__init__(hass)
        self._entry = entry
        self._image: bytes | None = None
        self._attr_unique_id = f"{entry.entry_id}_snapshot"
        self._attr_device_info = hub_device_info(entry)

    async def async_added_to_hass(self) -> None:
        stored = await async_load_snapshot(self.hass, self._entry.entry_id)
        if stored:
            self._image, self._attr_content_type = stored[0], stored[1]
            self._attr_image_last_updated = dt_util.utc_from_timestamp(stored[2])
        self.async_on_remove(async_dispatcher_connect(
            self.hass, f"{SIGNAL_SNAPSHOT}_{self._entry.entry_id}", self._on_snapshot))

    @callback
    def _on_snapshot(self, payload: dict) -> None:
        self._image = payload["image"]
        self._attr_content_type = payload.get("content_type") or "image/jpeg"
        self._attr_image_last_updated = dt_util.utcnow()
        # a consumer waits for this entity to change with the call_id of the ring it handles
        self._attr_extra_state_attributes = {"call_id": payload.get("call_id")}
        self.async_write_ha_state()

    async def async_image(self) -> bytes | None:
        if self._image is None:     # nothing since the last restart: neutral placeholder
            body, ctype = placeholder_image()
            self._attr_content_type = ctype
            return body
        return self._image
