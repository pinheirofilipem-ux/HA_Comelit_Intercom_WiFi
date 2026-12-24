"""Comelit Intercom Wi-Fi: live video, door release and doorbell events in one integration.

- Video + release: device discovery, WebRTC through the monitor, PowerController command.
- Doorbell: FCM push channel registered on the account (ring / answered / missed_call),
  call snapshot, "ringing" sensor and still camera for HomeKit.
One Comelit login (ComelitClient) is shared by all of it.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import probatio as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import service
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.importlib import async_import_module

from .api import ComelitAuthError, ComelitClient, ComelitError, Endpoint
from .const import (
    CONF_CHANNEL_ID,
    CONF_ENABLE_DOORBELL,
    CONF_ENABLE_VIDEO,
    CONF_RESOLUTION,
    DEFAULT_RESOLUTION,
    DOMAIN,
    ISSUE_CHANNEL,
    ISSUE_DISCONNECTED,
    ISSUE_MISSING,
    MANUFACTURER,
)
from .missing import MissingEndpoints

if TYPE_CHECKING:
    from .doorbell import DoorbellPush
    from .media import VideoManager

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.EVENT,
    Platform.IMAGE,
    Platform.SENSOR,
]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class ComelitData:
    """Data owned by one config entry."""

    client: ComelitClient
    endpoints: list[Endpoint]
    videos: dict[str, VideoManager] = field(default_factory=dict)
    doorbell: DoorbellPush | None = None
    hub_device_id: str | None = None

    async def close(self) -> None:
        await asyncio.gather(*(video.close() for video in self.videos.values()))
        if self.doorbell is not None:
            doorbell, self.doorbell = self.doorbell, None
            await doorbell.async_stop()


type ComelitConfigEntry = ConfigEntry[ComelitData]


def hub_device_identifier(entry: ConfigEntry) -> tuple[str, str]:
    """The account-level device: doorbell entities live here, endpoints hang off it."""
    return (DOMAIN, entry.entry_id)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Keep the action registered even when an account is temporarily unavailable."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        "record",
        entity_domain=Platform.CAMERA,
        schema={
            vol.Required("filename"): cv.string,
            vol.Optional("duration", default=20): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=300)
            ),
        },
        func="async_record",
    )
    return True


async def _async_load_videos(
    hass: HomeAssistant, entry: ComelitConfigEntry, client: ComelitClient,
    endpoints: list[Endpoint],
) -> dict[str, Any]:
    if not entry.options.get(CONF_ENABLE_VIDEO, True):
        return {}
    if not any(endpoint.camera for endpoint in endpoints):
        return {}
    # Load the WebRTC dependency only for actual setup, so removal and the config flow
    # still work if it could not be installed. The doorbell keeps working without it.
    try:
        media = await async_import_module(hass, f"{__package__}.media")
    except ImportError as err:
        _LOGGER.error(
            "The Comelit video dependency could not be loaded (%s); live video is "
            "disabled. Check the installation logs", err)
        return {}
    resolution = entry.options.get(CONF_RESOLUTION, DEFAULT_RESOLUTION)
    return {
        endpoint.id: media.VideoManager(client, endpoint.id, resolution)
        for endpoint in endpoints
        if endpoint.camera
    }


async def _async_start_doorbell(
    hass: HomeAssistant, entry: ComelitConfigEntry, client: ComelitClient,
    endpoints: list[Endpoint],
) -> DoorbellPush | None:
    if not entry.options.get(CONF_ENABLE_DOORBELL, True):
        if channel_id := entry.data.get(CONF_CHANNEL_ID):
            # Doorbell switched off: do not leave a channel the cloud keeps pushing to.
            try:
                await client.delete_channel(channel_id)
            except ComelitError as err:
                _LOGGER.warning("Could not delete the Comelit push channel: %s", err)
            else:
                hass.config_entries.async_update_entry(
                    entry, data={k: v for k, v in entry.data.items() if k != CONF_CHANNEL_ID})
        return None
    try:
        doorbell_mod = await async_import_module(hass, f"{__package__}.doorbell")
    except ImportError as err:
        _LOGGER.error(
            "The doorbell push dependency (firebase-messaging) could not be loaded (%s); "
            "doorbell events are disabled", err)
        return None
    doorbell = doorbell_mod.DoorbellPush(
        hass, entry, client, [endpoint.id for endpoint in endpoints])
    await doorbell.async_start()
    return doorbell


async def async_setup_entry(hass: HomeAssistant, entry: ComelitConfigEntry) -> bool:
    client = ComelitClient(
        async_get_clientsession(hass), entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD]
    )
    try:
        endpoints = await client.discover()
    except ComelitAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except ComelitError as err:
        raise ConfigEntryNotReady(str(err)) from err

    hub = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={hub_device_identifier(entry)},
        name="Comelit Intercom",
        manufacturer=MANUFACTURER,
        model="ViP Wi-Fi monitor",
    )

    data = ComelitData(client, endpoints,
                       await _async_load_videos(hass, entry, client, endpoints),
                       hub_device_id=hub.id)
    try:
        data.doorbell = await _async_start_doorbell(hass, entry, client, endpoints)
    except ComelitAuthError as err:
        await data.close()
        raise ConfigEntryAuthFailed(str(err)) from err
    except ComelitError as err:
        await data.close()
        raise ConfigEntryNotReady(str(err)) from err
    entry.runtime_data = data

    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await data.close()
        raise

    missing = MissingEndpoints(hass, entry, client)
    entry.async_on_unload(missing.async_stop)
    missing.async_start(endpoints)

    async def stop(event):
        await data.close()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop))

    # Our own data updates (FCM credentials, channel id) also fire the update listener:
    # reload only when the user changed the options.
    options_at_setup = dict(entry.options)

    async def _options_updated(hass_: HomeAssistant, updated: ConfigEntry) -> None:
        if dict(updated.options) != options_at_setup:
            await hass_.config_entries.async_reload(updated.entry_id)

    entry.async_on_unload(entry.add_update_listener(_options_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ComelitConfigEntry) -> bool:
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        if entry.runtime_data.doorbell is not None:
            entry.runtime_data.doorbell.async_remove_issues()
        await entry.runtime_data.close()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete our push channel from the cloud and the stored snapshot."""
    from .snapshot import async_delete_snapshot

    await async_delete_snapshot(hass, entry.entry_id)
    for kind in (ISSUE_CHANNEL, ISSUE_DISCONNECTED, ISSUE_MISSING):
        ir.async_delete_issue(hass, DOMAIN, f"{kind}_{entry.entry_id}")
    channel_id = entry.data.get(CONF_CHANNEL_ID)
    if not channel_id:
        return
    client = ComelitClient(
        async_get_clientsession(hass), entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD]
    )
    try:
        await client.delete_channel(channel_id)
    except ComelitError as err:
        _LOGGER.warning("Could not delete the Comelit push channel: %s", err)
