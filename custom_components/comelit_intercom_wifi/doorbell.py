"""Doorbell push: FCM listener + Nimbus push channel + call snapshot download.

Registers one PUSH_MOBILE channel on the account, bound to the same monitor as the phone's
channel (or derived from device discovery). The phone's own channel is never touched.
Imports firebase_messaging, so this module is only loaded when the doorbell is enabled.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval

from .api import ComelitAuthError, ComelitClient, ComelitError
from .channels import (DEFAULT_PROFILE_ID, build_channel, new_channel_id,
                       new_firebase_installation_id, parse_instant, pick_vip_channel,
                       remote_device_from_endpoint_ids, renewal_reason)
from .const import (CHANNEL_FAILURES_ISSUE, CONF_CHANNEL_ID, CONF_CLIENT_ID,
                    CONF_FCM_CREDENTIALS, DISCONNECTED_ISSUE_AFTER, DOMAIN, ISSUE_CHANNEL,
                    ISSUE_DISCONNECTED, SIGNAL_DOORBELL, SIGNAL_HEALTH, SIGNAL_SNAPSHOT)
from .fcm_push import FcmListener
from .snapshot import SnapshotError, async_fetch_snapshot, async_save_snapshot

_LOGGER = logging.getLogger(__name__)
CHECK_INTERVAL = timedelta(hours=12)   # access tokens last 7 days, channels ~1 year
CONNECTION_POLL = timedelta(minutes=1)
# Reconnecting when the FCM library gave up, or is stuck without a connection
STUCK_AFTER = timedelta(minutes=5)      # the library's own retries take about 3 minutes
RESTART_BACKOFF = (1, 2, 4, 8, 15)      # minutes until the next attempt; the last repeats
TOKEN_CHECK_TRIES = 3
REGISTER_AFTER = 3                      # attempts before checking the credentials again


@dataclass
class PushHealth:
    """What the diagnostic entities show about the doorbell push."""

    connected: bool = False
    last_push: datetime | None = None          # any FCM message for our channel
    channel_expires: datetime | None = None
    last_check: datetime | None = None
    check_ok: bool = True
    check_failures: int = 0                    # consecutive
    disconnected_since: datetime | None = None


async def async_ensure_channel(hass: HomeAssistant, entry: ConfigEntry,
                               client: ComelitClient, endpoint_ids: list[str],
                               fcm_token: str) -> datetime | None:
    """Register our push channel, or renew it if missing / token changed / near expiry.

    Returns when the (possibly new) channel expires.
    """
    channels = await client.list_channels()
    channel_id = entry.data.get(CONF_CHANNEL_ID) or new_channel_id()
    ours = next((c for c in channels if c.get("channelId") == channel_id), None)
    reason = renewal_reason(ours, fcm_token, datetime.now(timezone.utc))
    if reason is None:
        return parse_instant(ours.get("expiresAt"))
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
    return parse_instant(body["expiresAt"])


def issue_id(kind: str, entry: ConfigEntry) -> str:
    return f"{kind}_{entry.entry_id}"


class DoorbellPush:
    """Owns the FCM connection, the periodic channel check and the push health."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: ComelitClient,
                 endpoint_ids: list[str]) -> None:
        self._hass = hass
        self._entry = entry
        self._client = client
        self._endpoint_ids = endpoint_ids
        self._fcm: FcmListener | None = None
        self._fcm_token = ""
        self._unsubs: list = []
        self._restart_task: asyncio.Task | None = None
        self._restarts = 0                         # since the connection was last up
        self._last_restart: datetime | None = None
        self.health = PushHealth()

    async def async_start(self) -> None:
        self._fcm = FcmListener(self._entry.data.get(CONF_FCM_CREDENTIALS),
                                self._save_creds, self._on_event, self._on_push)
        self._fcm_token = await self._fcm.async_start()
        try:
            self.health.channel_expires = await async_ensure_channel(
                self._hass, self._entry, self._client, self._endpoint_ids, self._fcm_token)
        except BaseException:
            await self.async_stop()
            raise
        self.health.last_check = _now()
        self.health.connected = self._fcm.connected
        self._unsubs.append(async_track_time_interval(
            self._hass, self._async_periodic_check, CHECK_INTERVAL))
        self._unsubs.append(async_track_time_interval(
            self._hass, self._poll_connection, CONNECTION_POLL))

    async def async_stop(self) -> None:
        while self._unsubs:
            self._unsubs.pop()()
        if self._restart_task is not None:
            task, self._restart_task = self._restart_task, None
            task.cancel()
            await asyncio.wait([task])
        if self._fcm is not None:
            fcm, self._fcm = self._fcm, None
            await fcm.async_stop()

    @callback
    def async_remove_issues(self) -> None:
        for kind in (ISSUE_CHANNEL, ISSUE_DISCONNECTED):
            ir.async_delete_issue(self._hass, DOMAIN, issue_id(kind, self._entry))

    # --- health --------------------------------------------------------------------------
    @callback
    def _publish(self) -> None:
        async_dispatcher_send(self._hass, f"{SIGNAL_HEALTH}_{self._entry.entry_id}")

    @callback
    def _set_issue(self, kind: str, active: bool, **placeholders: str) -> None:
        if active:
            ir.async_create_issue(
                self._hass, DOMAIN, issue_id(kind, self._entry), is_fixable=False,
                severity=ir.IssueSeverity.WARNING, translation_key=kind,
                translation_placeholders={"title": self._entry.title, **placeholders})
        else:
            ir.async_delete_issue(self._hass, DOMAIN, issue_id(kind, self._entry))

    async def _async_periodic_check(self, _time=None) -> None:
        health = self.health
        health.last_check = _now()
        try:
            health.channel_expires = await async_ensure_channel(
                self._hass, self._entry, self._client, self._endpoint_ids, self._fcm_token)
        except ComelitAuthError as err:
            # The password changed or the account was blocked: ask for it again.
            _LOGGER.warning("Comelit rejected the account during the push channel check: %s",
                            err)
            health.check_ok = False
            self._entry.async_start_reauth(self._hass)
        except ComelitError as err:
            _LOGGER.warning("Comelit push channel check failed, will retry: %s", err)
            health.check_ok = False
            health.check_failures += 1
            if health.check_failures >= CHANNEL_FAILURES_ISSUE:
                self._set_issue(ISSUE_CHANNEL, True, error=str(err))
        else:
            health.check_ok = True
            health.check_failures = 0
            self._set_issue(ISSUE_CHANNEL, False)
        self._publish()

    @callback
    def _poll_connection(self, _time=None) -> None:
        if self._fcm is None:
            return
        health, connected = self.health, self._fcm.connected
        if connected:
            if health.disconnected_since is not None:
                _LOGGER.info("Doorbell push connection restored")
            health.disconnected_since = None
            self._restarts, self._last_restart = 0, None
            self._set_issue(ISSUE_DISCONNECTED, False)
        elif health.disconnected_since is None:
            health.disconnected_since = _now()
        elif (_now() - health.disconnected_since).total_seconds() >= DISCONNECTED_ISSUE_AFTER:
            self._set_issue(ISSUE_DISCONNECTED, True)
        if not connected and self._restart_due():
            self._restarts += 1
            self._last_restart = _now()
            self._restart_task = self._hass.async_create_background_task(
                self._async_restart(self._restarts), "comelit doorbell push restart")
        if connected != health.connected:
            health.connected = connected
            self._publish()

    def _restart_due(self) -> bool:
        if self._restart_task is not None and not self._restart_task.done():
            return False
        now = _now()
        if not self._fcm.gave_up:     # still retrying by itself: leave it some time
            return now - (self._last_restart or self.health.disconnected_since) >= STUCK_AFTER
        if self._last_restart is None:
            return True
        wait = RESTART_BACKOFF[min(self._restarts, len(RESTART_BACKOFF)) - 1]
        return now - self._last_restart >= timedelta(minutes=wait)

    async def _async_restart(self, attempt: int) -> None:
        _LOGGER.warning("Doorbell push connection lost, reconnecting (attempt %s)", attempt)
        try:
            token = await self._fcm.async_restart(register=attempt > REGISTER_AFTER)
        except Exception as err:  # noqa: BLE001 - the library raises many types; retried later
            _LOGGER.warning("Could not restart the doorbell push connection: %s",
                            err or type(err).__name__)
            return
        if token != self._fcm_token:  # the cloud must send to the new token from now on
            self._fcm_token = token
            for _ in range(TOKEN_CHECK_TRIES):   # do not wait 12 h if this fails
                await self._async_periodic_check()
                if self.health.check_ok:
                    break
                await asyncio.sleep(CONNECTION_POLL.total_seconds())

    def _on_push(self) -> None:
        """Any FCM message arrived (may run outside the event loop thread)."""
        def _record() -> None:
            self.health.last_push = _now()
            self._publish()
        self._hass.loop.call_soon_threadsafe(_record)

    # --- events --------------------------------------------------------------------------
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
                self._entry.async_start_reauth(self._hass)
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


def _now() -> datetime:
    return datetime.now(timezone.utc)
