"""FCM listener (adapted in spirit from simllll/hass-comelit-icona fcm_push.py).

Registers a token in the Comelit app's Firebase project and dispatches doorbell events.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

from firebase_messaging import FcmPushClient, FcmRegisterConfig

from . import notification_parser, push_decode, snapshot
from .const import (EVENT_ANSWERED, EVENT_MISSED_CALL, EVENT_RING, FCM_ANDROID_PACKAGE, FCM_API_KEY,
                    FCM_APP_ID, FCM_PROJECT_ID, FCM_SENDER_ID)

_LOGGER = logging.getLogger(__name__)
REGISTER_TIMEOUT = 60   # s


# Legacy ("Notifica") push, from ComelitFirebaseMessagingService.vipPushNotificationParser.
# The FCM data map carries an "event" key; ones we care about:
_LEGACY_EVENTS = {
    "incoming-call": EVENT_RING,         # call from an entrance panel
}


def parse_doorbell(data: dict[str, Any]) -> dict[str, Any] | None:
    """Map an FCM data payload to {event_type, ...}, or None if not a doorbell event.

    1. New/WebRTC path (ComelitNotificationParser): call-start => ring; call-end =>
       missed_call unless reason is NOT_SELECTED (answered on another device).
    2. Legacy Notifica path: data["event"] incoming-call. (The floor-door call, "incoming-event", never reaches
       the cloud channel on the tested system, so it is deliberately not supported.)
    Only keys are ever logged by the caller, never values.
    """
    n = notification_parser.parse(data)
    if n is not None:
        if n.kind == "call_start":
            return {"event_type": EVENT_RING, "call_id": n.call_id, "profile_id": n.profile_id,
                    "endpoint_id": n.endpoint_id}
        if n.kind == "call_end":
            # Verified on a real PL6741 account: eventParam 2 (=> NOT_SELECTED) for an ANSWERED
            # call, eventParam 0 (=> NORMAL) for a call nobody answered.
            kind = EVENT_ANSWERED if n.reason == "NOT_SELECTED" else EVENT_MISSED_CALL
            return {"event_type": kind, "call_id": n.call_id, "profile_id": n.profile_id}
        return None
    event = str(data.get("event", "")).strip().lower()
    if event in _LEGACY_EVENTS:
        return {"event_type": _LEGACY_EVENTS[event], "raw_event": event}
    return None


_INTERNAL_KEYS = {"crypto-key", "encryption", "subtype", "from", "message_type"}


class ComelitFcmClient(FcmPushClient):
    """FcmPushClient that tolerates the message formats the Comelit cloud actually sends.

    The stock client assumes `crypto-key: dh=<key>` / `encryption: salt=<salt>` exactly, and a
    decryption error shuts the whole client down. Here: parameters are found by name,
    padding is restored, and if the message is not decryptable/encrypted its app_data is
    passed on as the payload. Only key names are logged, never values.

    It also waits for a reconnection to finish before reading again. The stock client keeps
    reading the closed connection while the new one is being opened, counts the same stored
    error three times within milliseconds and shuts down for good.
    """

    async def _receive_msg(self):  # noqa: ANN202 - protobuf message
        # Only the listen task reads, and never while it holds this lock itself.
        if self.reset_lock is not None and self.reset_lock.locked():
            async with self.reset_lock:
                pass
            if not self.do_listen:
                return None
        return await super()._receive_msg()

    @property
    def gave_up(self) -> bool:
        """True once the library has stopped trying to connect; it never resumes by itself."""
        return not self.do_listen or (bool(self.tasks) and self.tasks[0].done())

    def _handle_data_message(self, msg) -> None:  # noqa: ANN001 - protobuf stanza
        app = {x.key: x.value for x in msg.app_data}
        if app.get("message_type") == "deleted_messages":
            return
        payload: dict[str, Any] | None = None
        mode = "plain"
        crypto_key, encryption = app.get("crypto-key"), app.get("encryption")
        if crypto_key and encryption and self.credentials:
            dh = push_decode.param(crypto_key, "dh")
            salt = push_decode.param(encryption, "salt")
            if dh and salt:
                try:
                    raw = self._decrypt_raw_data(
                        self.credentials, push_decode.pad_b64(dh),
                        push_decode.pad_b64(salt), msg.raw_data)
                    decoded = json.loads(raw.decode("utf-8"))
                    payload = decoded if isinstance(decoded, dict) else {"message": decoded}
                    mode = "encrypted"
                except Exception:  # noqa: BLE001 - fall back to plain app_data
                    mode = "decrypt-failed"
        if payload is None:
            payload = {k: v for k, v in app.items() if k not in _INTERNAL_KEYS}
        _LOGGER.info("push received (%s), app_data keys=%s, payload keys=%s",
                     mode, sorted(app), sorted(payload))
        try:
            self.callback(payload, msg.persistent_id, self.callback_context)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Doorbell callback failed")


class FcmListener:
    def __init__(self, credentials: dict | None, on_creds: Callable[[dict], None],
                 on_event: Callable[[dict], None],
                 on_push: Callable[[], None] | None = None) -> None:
        self._config = FcmRegisterConfig(
            project_id=FCM_PROJECT_ID, app_id=FCM_APP_ID, api_key=FCM_API_KEY,
            messaging_sender_id=FCM_SENDER_ID, bundle_id=FCM_ANDROID_PACKAGE)
        self._on_event = on_event
        self._on_push = on_push
        self._on_creds = on_creds
        self._client = self._new_client(credentials)

    def _new_client(self, credentials: dict | None,
                    persistent_ids: list[str] | None = None) -> ComelitFcmClient:
        return ComelitFcmClient(self._on_message, self._config, credentials, self._on_creds,
                                received_persistent_ids=persistent_ids)

    async def async_start(self) -> str:
        """Register (or reuse) credentials, start listening, return the FCM token."""
        token = await self._client.checkin_or_register()
        await self._client.start()
        return token

    async def async_restart(self, *, register: bool = False) -> str:
        """Replace the client by a fresh one and return the FCM token.

        The stored credentials are reused as they are, unless `register` asks to check them
        with Google again (which may produce a new token).
        """
        old = self._client
        await self.async_stop()
        self._client = self._new_client(old.credentials, old.persistent_ids)
        if register or not old.credentials:
            async with asyncio.timeout(REGISTER_TIMEOUT):
                return await self.async_start()
        await self._client.start()
        return old.credentials["fcm"]["registration"]["token"]

    async def async_stop(self) -> None:
        if self._client.stopping_lock is not None:   # else never started: stop() would fail
            await self._client.stop()
        # stop() does nothing if the library is already shutting down: make sure no task stays
        for task in self._client.tasks:
            task.cancel()

    @property
    def connected(self) -> bool:
        """True while the connection to the FCM servers is up (logged in, listening)."""
        return self._client.is_started()

    @property
    def gave_up(self) -> bool:
        return self._client.gave_up

    def _on_message(self, notification: dict, persistent_id: str, obj: Any = None) -> None:
        # persistent_ids are tracked by the library via the stored credentials
        if self._on_push is not None:
            self._on_push()            # any message proves the channel delivers
        data = notification.get("data", notification) if isinstance(notification, dict) else {}
        evt = parse_doorbell(data)
        snap = snapshot.snapshot_from_push(data)
        if snap:
            self._on_event(snap)       # {"snapshot_url", "call_id", "image_index"}
        if evt:
            self._on_event(evt)
        elif not snap:
            # "event" is a short enum-like name (e.g. system-info); safe to log, values are not
            _LOGGER.info("Push not mapped to a doorbell event (event=%s, keys=%s)",
                         str(data.get("event", ""))[:30], sorted(data))
