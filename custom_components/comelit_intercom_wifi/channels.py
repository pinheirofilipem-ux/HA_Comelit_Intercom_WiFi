"""Pure helpers for the Nimbus push channel (PUSH_MOBILE) that delivers doorbell events.

Everything here mirrors the decompiled app 7.5.0-7 (ChannelsService / ChannelsRequester /
UpdateChannelsWorker). Confirmed unless marked TODO. No Home Assistant or network imports:
the HTTP calls live in api.ComelitClient.
"""
from __future__ import annotations

import base64
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from .const import (APP_VERSION_CODE, CHANNEL_CONTEXT, CHANNEL_TYPE_PUSH_MOBILE,
                    FCM_ANDROID_PACKAGE)


def new_firebase_installation_id() -> str:
    """The app uses FirebaseInstallations.getId() as clientId (22 chars, urlsafe base64)."""
    raw = bytearray(os.urandom(17))
    raw[0] = 0b01110000 | (raw[0] & 0x0F)
    return base64.urlsafe_b64encode(bytes(raw)).decode()[:22]


def expires_at_iso(days: int = 365) -> str:
    """kotlinx Instant ISO-8601 with milliseconds. The app's own channel expires in ~1 year
    (seen: updatedAt 2026-11-xx -> expiresAt 2027-11-17T11:53:36.585Z)."""
    t = datetime.now(timezone.utc) + timedelta(days=days)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


RENEW_MARGIN = timedelta(days=30)


def parse_instant(value: str | None) -> datetime | None:
    """Parse a kotlinx Instant ('2027-11-17T11:53:36.585Z')."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def renewal_reason(channel: dict[str, Any] | None, fcm_token: str, now: datetime,
                   margin: timedelta = RENEW_MARGIN) -> str | None:
    """Why our channel must be (re)registered, or None if it is healthy."""
    if channel is None:
        return "missing"
    if channel.get("token") != fcm_token:
        return "token changed"
    if channel.get("enabled") is False:
        return "disabled"
    expires = parse_instant(channel.get("expiresAt"))
    if expires is None or expires - now < margin:
        return "expiring"
    return None


def pick_vip_channel(channels: list[dict[str, Any]]) -> dict[str, Any] | None:
    """An existing VIP channel registered by the official app on the same account.

    Its remoteDevice (uuid, family, model, apartmentId) and profileId are exactly what a new
    channel needs to be bound to the same monitor (verified on a real PL6741 account: the
    server derives eventSources UNIT=apartmentId and DEVICE=remoteDevice.uuid from it).
    """
    for ch in channels:
        if ch.get("context") == "VIP" and isinstance(ch.get("remoteDevice"), dict) \
                and ch.get("profileId"):
            return ch
    return None


# endpointId of the apartment/doorbell endpoints (seen on a real PL6741 account):
#   _DA_<apartmentId>_<deviceUuid>-<5 digits>_VIP#EN#SB100001
# RemoteDevice.apartmentId / .uuid are exactly those two segments.
_ENDPOINT_RE = re.compile(
    r"^_DA_(?P<apt>[0-9a-fA-F-]{36})_(?P<uuid>[0-9a-fA-F-]{36}-\d{5})(?:_|$)")
DEFAULT_MODEL = "siWP"   # Utilities.getModel() for the PL6741 (People Wi-Fi), as sent by the app
DEFAULT_PROFILE_ID = "1"


def remote_device_from_endpoint_id(endpoint_id: str, model: str = DEFAULT_MODEL) -> dict | None:
    """Fallback when the account has no phone channel to copy: derive the binding from
    a discovered endpointId."""
    m = _ENDPOINT_RE.match(endpoint_id)
    if not m:
        return None
    return build_remote_device(uuid=m["uuid"], model=model, apartment_id=m["apt"])


def remote_device_from_endpoint_ids(endpoint_ids, model: str = DEFAULT_MODEL) -> dict | None:
    """First RemoteDevice derivable from the discovered endpoint ids, or None."""
    for endpoint_id in endpoint_ids:
        rd = remote_device_from_endpoint_id(str(endpoint_id), model)
        if rd:
            return rd
    return None


def build_remote_device(*, uuid: str | None, model: str | None, apartment_id: str | None,
                        family: str = CHANNEL_CONTEXT) -> dict[str, str]:
    """RemoteDevice(uuid, family, model, apartmentId) - all nullable, nulls are omitted.

    In the app: uuid = Utilities.getDeviceUuid(unit), family = ChannelContext name ("VIP"),
    model = Utilities.getModel(unit), apartmentId = unit.getApartmentId().
    """
    fields = {"uuid": uuid, "family": family, "model": model, "apartmentId": apartment_id}
    return {k: v for k, v in fields.items() if v is not None}


def build_channel(*, fcm_token: str, client_id: str, channel_id: str, profile_id: str,
                  remote_device: dict[str, str] | None = None,
                  device_vendor: str = "google", device_type: str = "Pixel 8",
                  os_version: str = "14", enabled: bool = True) -> dict[str, Any]:
    """PushMobileChannel body, as built by UpdateChannelsWorker.refreshChannels.

    Confirmed from the worker:
    - clientType MOBILE; clientId = Firebase installation id; appId = package name;
      appVersion = version CODE ("705000700"); deviceVendor/Type = Build.BRAND/MODEL;
      os = "android"; osVersion = Build.VERSION.RELEASE
    - channelId = random UUID kept per unit; voipToken AND token are both the FCM token
    - context = ChannelContext of the unit (VIP); profileId = str(main system id)
    - capabilities = [] (default); modes = [] (secondary constructor)
    TODO: expiresAt uses UtilsKt.channelDefaultExpiresAt() (duration unknown);
    remoteDevice: see build_remote_device (field names confirmed); optional in the model but it
    is what binds the channel to a specific monitor, so pass it.
    """
    body: dict[str, Any] = {
        "clientType": "MOBILE",
        "clientId": client_id,
        "appId": FCM_ANDROID_PACKAGE,
        "appVersion": APP_VERSION_CODE,
        "deviceVendor": device_vendor,
        "deviceType": device_type,
        "os": "android",
        "osVersion": os_version,
        "modes": [],
        "channelType": CHANNEL_TYPE_PUSH_MOBILE,
        "channelId": channel_id,
        "voipToken": fcm_token,
        "expiresAt": expires_at_iso(),
        "token": fcm_token,
        "context": CHANNEL_CONTEXT,
        "profileId": profile_id,
        "enabled": enabled,
        "capabilities": [],
    }
    if remote_device is not None:
        body["remoteDevice"] = remote_device
    return body


def new_channel_id() -> str:
    return str(uuid.uuid4())
