"""Cameras.

- ComelitCamera: live JPEG/MJPEG backed by the monitor's WebRTC connection (one per
  video endpoint), with the comelit_intercom_wifi.record action.
- ComelitSnapshotCamera: still image of the last doorbell call, for the HomeKit Bridge
  (which exposes cameras, not image entities) doorbell notification.
"""

import asyncio
import logging
from pathlib import Path

import av
from homeassistant.components.camera import Camera, async_get_still_stream
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .api import ComelitAuthError, ComelitError
from .const import SIGNAL_SNAPSHOT, STREAM_GIVE_UP
from .entity import ComelitEntity, endpoint_unique_id, hub_device_info
from .snapshot import async_load_snapshot, placeholder_image

PARALLEL_UPDATES = 0
_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass, entry, async_add_entities):
    data = entry.runtime_data
    entities: list[Camera] = [
        ComelitCamera(entry, endpoint)
        for endpoint in data.endpoints
        if endpoint.id in data.videos
    ]
    if data.doorbell is not None:
        entities.append(ComelitSnapshotCamera(entry))
    async_add_entities(entities)


class ComelitCamera(ComelitEntity, Camera):
    _attr_name = None
    _attr_brand = "Comelit"
    _attr_model = "ViP WebRTC"
    _attr_frame_interval = 0.25

    def __init__(self, entry, endpoint):
        Camera.__init__(self)
        ComelitEntity.__init__(self, entry, endpoint)
        self._attr_unique_id = endpoint_unique_id(entry, endpoint.id, "camera")
        self._attr_entity_registry_enabled_default = "CAMERA" in endpoint.categories
        self.video = entry.runtime_data.videos[endpoint.id]
        self._attr_is_recording = False
        self._image_failed = False
        self._auth_rejected = False

    async def handle_async_still_stream(self, request, interval):
        """Keep a live view open while the video reconnects.

        Home Assistant ends the stream at the first missing image, and the viewer would then
        have to close and open the camera again.
        """
        async def next_image():
            loop = asyncio.get_running_loop()
            give_up = loop.time() + STREAM_GIVE_UP
            while loop.time() < give_up and not self.video.closed:
                # Nothing is written while waiting, so a viewer who left must be noticed here:
                # otherwise the monitor would be called for nobody.
                if request.transport is None or request.transport.is_closing():
                    return None
                if (wait := self.video.retry_in) > 0:
                    await asyncio.sleep(min(wait, 1))
                    continue
                if (image := await self.async_camera_image()) or self._auth_rejected:
                    return image
                await asyncio.sleep(0.1)
            return None

        return await async_get_still_stream(request, next_image, self.content_type, interval)

    async def async_camera_image(self, width=None, height=None):
        try:
            image = await self.video.image()
        except ComelitAuthError as err:
            self._auth_rejected = True
            self.start_reauth()
            self._report_image_failure(err)
            return None
        except (ComelitError, TimeoutError) as err:
            self._report_image_failure(err)
            return None
        self._auth_rejected = False
        if self._image_failed:
            _LOGGER.info("Comelit camera %s video recovered", self.endpoint.name)
            self._image_failed = False
        return image

    def _report_image_failure(self, error: Exception) -> None:
        # HA's MJPEG callback expects None when no image is available. Raising
        # here aborts an already prepared HTTP response with an aiohttp traceback.
        if not self._image_failed:
            _LOGGER.warning(
                "Comelit camera %s temporarily unavailable: %s",
                self.endpoint.name,
                str(error) or "Video request timed out",
            )
            self._image_failed = True
        else:
            _LOGGER.debug("Comelit camera %s: %s", self.endpoint.name, error)

    async def async_record(self, filename: str, duration: int = 20):
        if not Path(filename).is_absolute():
            raise ServiceValidationError(
                "The recording filename must be an absolute path"
            )
        destination = await self.hass.async_add_executor_job(Path(filename).resolve)
        if destination.suffix.lower() != ".mp4":
            raise ServiceValidationError("The recording filename must end in .mp4")
        if not await self.hass.async_add_executor_job(
            self.hass.config.is_allowed_path, str(destination)
        ):
            raise ServiceValidationError(
                "The recording directory is not in allowlist_external_dirs"
            )
        if self._attr_is_recording:
            raise HomeAssistantError("A recording is already running for this camera")
        self._attr_is_recording = True
        self.async_write_ha_state()
        try:
            await self.video.record(destination, duration)
        except ComelitAuthError as err:
            self.start_reauth()
            raise HomeAssistantError(str(err)) from err
        except (ComelitError, OSError, TimeoutError, ValueError, av.FFmpegError) as err:
            raise HomeAssistantError(
                "Comelit recording failed; existing output was preserved"
            ) from err
        finally:
            self._attr_is_recording = False
            self.async_write_ha_state()

    async def async_will_remove_from_hass(self):
        await self.video.close()
        await super().async_will_remove_from_hass()


class ComelitSnapshotCamera(Camera):
    """Still-image camera that returns the snapshot of the last call (no video stream)."""

    _attr_has_entity_name = True
    _attr_translation_key = "snapshot_camera"
    _attr_brand = "Comelit"
    _attr_model = "Doorbell snapshot"

    def __init__(self, entry) -> None:
        super().__init__()
        self._entry = entry
        self._image: bytes | None = None
        self._attr_unique_id = f"{entry.entry_id}_snapshot_camera"
        self._attr_device_info = hub_device_info(entry)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        stored = await async_load_snapshot(self.hass, self._entry.entry_id)
        if stored:
            self._image = stored[0]
        self.async_on_remove(async_dispatcher_connect(
            self.hass, f"{SIGNAL_SNAPSHOT}_{self._entry.entry_id}", self._on_snapshot))

    @callback
    def _on_snapshot(self, payload: dict) -> None:
        self._image = payload["image"]
        self.async_write_ha_state()

    async def async_camera_image(self, width: int | None = None,
                                 height: int | None = None) -> bytes | None:
        return self._image if self._image is not None else placeholder_image()[0]
