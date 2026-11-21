"""Doorbell push: FCM listener + Nimbus push channel + call snapshot download.

Registers one PUSH_MOBILE channel on the account, bound to the same monitor as the phone's
channel (or derived from device discovery). The phone's own channel is never touched.
Imports firebase_messaging, so this module is only loaded when the doorbell is enabled.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval

from .api import ComelitAuthError, ComelitClient, ComelitError
from .channels import (DEFAULT_PROFILE_ID, build_channel, new_channel_id,
                       new_firebase_installation_id, pick_vip_channel,
                       remote_device_from_endpoint_ids, renewal_reason)
from .const import (CONF_CHANNEL_ID, CONF_CLIENT_ID, CONF_FCM_CREDENTIALS,
                    SIGNAL_DOORBELL, SIGNAL_SNAPSHOT)
from .fcm_push import FcmListener
from .snapshot import SnapshotError, async_fetch_snapshot, async_save_snapshot

_LOGGER = logging.getLogger(__name__)
CHECK_INTERVAL = timedelta(hours=12)   # access tokens last 7 days, channels ~1 year


async def async_ensure_channel(hass: HomeAssistant, entry: ConfigEntry,
                               client: ComelitClient, endpoint_ids: list[str],
                               fcm_token: str) -> None:
    """Register our push channel, or renew it if missing / token changed / near expiry."""
    channels = await client.list_channels()
    channel_id = entry.data.get(CONF_CHANNEL_ID) or new_channel_id()
    ours = next((c for c in channels if c.get("channelId") == channel_id), None)
    reason = renewal_reason(ours, fcm_token, datetime.now(timezone.utc))
    if reason is None:
        return
    _LOGGER.info("Comelit push channel needs registration (%s)", reason)

    source = ours if ours and ours.get("remoteDevice") and ours.get("profileId") \
        else pick_vip_channel(channels)
    if source is not None:
        profile_id, remote_device = source["profileId"], source["remoteDevice"]
    else:   # no channel to copy the monitor binding from: derive it from discovery
        remote_device = remote_device_from_endpoint_ids(endpoint_ids)
        profile_id = DEFAULT_PROFILE_ID
        if remote_device is None:
            raise ComelitError("Could not determine the monitor binding for doorbell push")

    client_id = entry.data.get(CONF_CLIENT_ID) or new_firebase_installation_id()
    body = build_channel(fcm_token=fcm_token, client_id=client_id, channel_id=channel_id,
                         profile_id=profile_id, remote_device=remote_device)
    if ours is not None:
        # Delete our own channel by id, then create it again. (The app's bulk "refresh" call
        # has an unverified scope, so it is deliberately not used: it must never be able to
        # touch the phone's channel.)
        try:
            await client.delete_channel(channel_id)
        except ComelitError as err:
            _LOGGER.debug("Could not delete the old channel before renewing: %s", err)
    await client.register_channel(body)
    if entry.data.get(CONF_CLIENT_ID) != client_id or entry.data.get(CONF_CHANNEL_ID) != channel_id:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_CLIENT_ID: client_id, CONF_CHANNEL_ID: channel_id})


class DoorbellPush:
    """Owns the FCM connection and the periodic channel check for one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: ComelitClient,
                 endpoint_ids: list[str]) -> None:
        self._hass = hass
        self._entry = entry
        self._client = client
        self._endpoint_ids = endpoint_ids
        self._fcm: FcmListener | None = None
        self._unsub_check = None

    async def async_start(self) -> None:
        self._fcm = FcmListener(self._entry.data.get(CONF_FCM_CREDENTIALS),
                                self._save_creds, self._on_event)
        fcm_token = await self._fcm.async_start()
        try:
            await async_ensure_channel(self._hass, self._entry, self._client,
                                       self._endpoint_ids, fcm_token)
        except BaseException:
            await self.async_stop()
            raise

        async def _periodic_check(_now) -> None:
            try:
                await async_ensure_channel(self._hass, self._entry, self._client,
                                           self._endpoint_ids, fcm_token)
            except ComelitError as err:
                _LOGGER.warning("Comelit push channel check failed, will retry: %s", err)

        self._unsub_check = async_track_time_interval(
            self._hass, _periodic_check, CHECK_INTERVAL)

    async def async_stop(self) -> None:
        if self._unsub_check:
            self._unsub_check()
            self._unsub_check = None
        if self._fcm is not None:
            fcm, self._fcm = self._fcm, None
            await fcm.async_stop()

    def _save_creds(self, creds: dict) -> None:
        self._hass.config_entries.async_update_entry(
            self._entry, data={**self._entry.data, CONF_FCM_CREDENTIALS: creds})

    def _on_event(self, evt: dict) -> None:
        """Called by the FCM client; may run outside the event loop thread."""
        if "snapshot_url" in evt:
            self._hass.loop.call_soon_threadsafe(
                lambda: self._hass.async_create_task(self._handle_snapshot(evt)))
            return
        self._hass.loop.call_soon_threadsafe(
            async_dispatcher_send, self._hass,
            f"{SIGNAL_DOORBELL}_{self._entry.entry_id}", evt)

    async def _handle_snapshot(self, evt: dict) -> None:
        """Download the call snapshot (needs our token) and hand it to the entities."""
        session = async_get_clientsession(self._hass)
        for attempt in range(2):
            try:
                token = await self._client.access_token()
                body, ctype, _ = await async_fetch_snapshot(session, evt["snapshot_url"], token)
            except ComelitAuthError as err:
                _LOGGER.warning("Could not log in to download the doorbell snapshot: %s", err)
                return
            except (SnapshotError, ComelitError) as err:
                if attempt == 0:      # token may have expired: log in again once
                    self._client.invalidate_token()
                    continue
                _LOGGER.warning("Could not download the doorbell snapshot: %s", err)
                return
            await async_save_snapshot(self._hass, self._entry.entry_id, body, ctype)
            async_dispatcher_send(self._hass, f"{SIGNAL_SNAPSHOT}_{self._entry.entry_id}", {
                "image": body, "content_type": ctype, "call_id": evt.get("call_id")})
            return
