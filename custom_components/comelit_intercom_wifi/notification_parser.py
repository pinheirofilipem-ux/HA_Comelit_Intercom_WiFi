"""Port of com.comelitgroup.sdk.notification.ComelitNotificationParser (app 7.5.0-7).

Pure Python, no Home Assistant imports. Input is the FCM `data` map (str -> str).
Assumption (TODO confirm in ComelitNotificationParserKt.parse): the Kotlin wrapper turns that
map into a JSON object and calls parse(payload). Everything below mirrors the decompiled code.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

# Nimbus.LOG_EVENT_ID is a constant whose string value we have not seen. TODO confirm.
LOG_EVENT_ID_KEY = "eventId"


@dataclass
class Notification:
    kind: str                 # call_start | call_end | call_answered | call_snapshot |
                              # face_detected | call_recorded
    profile_id: int = -1
    call_id: str = ""
    caller_name: str = ""
    unit_id: str = ""
    endpoint_id: str = ""
    reason: str = ""          # CallEndReason name (NORMAL / NOT_SELECTED / ...)


def _obj(value: Any) -> dict | None:
    """kotlinx getJsonObject: accept a dict, or a JSON string holding an object."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _str(d: dict | None, key: str) -> str:
    v = (d or {}).get(key)
    return "" if v is None or isinstance(v, (dict, list)) else str(v)


def _int(d: dict | None, key: str, default: int = -1) -> int:
    try:
        return int((d or {}).get(key))
    except (TypeError, ValueError):
        return default


def _call(payload: dict) -> dict | None:
    return _obj(payload.get("call"))


def _call_ids(payload: dict) -> tuple[dict, str, str, str] | None:
    call = _call(payload)
    if call is None:
        return None
    return call, _str(call, "callId"), _str(call, "callerName"), _str(call, "unitId")


def _parse_by_event(event: str, payload: dict, profile: int) -> Notification | None:
    """Shared by the SDK payload and the cloud payload (call-* events)."""
    if event == "call-recorded":
        return Notification("call_recorded", profile)
    ids = _call_ids(payload)
    if ids is None:
        return None
    call, call_id, caller, unit = ids
    extra = _obj(payload.get("extra"))
    if event == "call-start":
        return Notification("call_start", profile, call_id, caller, unit, _str(call, "endpointId"))
    if event == "call-answered":
        return Notification("call_answered", profile, call_id, caller, unit)
    if event == "call-snapshot":
        return Notification("call_snapshot", profile, call_id, caller, unit)
    if event == "call-face-detected":
        return Notification("face_detected", profile, call_id, caller, unit)
    if event == "call-end":
        reason = _str(extra, "reason") or "NORMAL"
        return Notification("call_end", profile, call_id, caller, unit, reason=reason)
    return None


def _parse_sdk(raw: dict) -> Notification | None:
    inner = _obj(raw.get("comelitPayload"))
    if inner is None:
        return None
    return _parse_by_event(_str(raw, "event"), inner, _int(inner, "profile-id"))


def _parse_cloud(raw: dict) -> Notification | None:
    # Android FCM payload: "notification" is a stringified object carrying "body".
    notif = _obj(raw.get("notification"))
    if notif is None:
        return None
    body = _str(notif, "body")
    data = _obj(raw.get("data"))          # stringified or plain object
    if data is None:
        return None
    profile = _int(raw, "profile-id")
    event = _str(raw, "event")
    if not event:
        return None
    if event == "incoming-call":          # legacy incoming call
        call_id = _int(data, "callId", None)  # type: ignore[arg-type]
        endpoint = _str(data, "endpointId")
        if call_id is None or not endpoint:
            return None
        return Notification("call_start", profile, str(call_id), _str(data, "friendlyName"),
                            endpoint_id=endpoint)
    if event == "system-info" and body == "image-recognition":
        return Notification("call_snapshot", profile, str(_int(data, "callId")))
    if event == "system-info" and body == "call event":
        extra = _obj(data.get("extra"))
        if extra is None:
            return None
        call_id = str(_int(data, "callId"))
        log_event = _int(extra, LOG_EVENT_ID_KEY)
        reason = "NOT_SELECTED" if _int(extra, "eventParam") == 2 else "NORMAL"
        if log_event == 3:
            return Notification("call_end", profile, call_id, reason=reason)
        if log_event == 7:
            return Notification("call_answered", profile, call_id)
        return None
    if event == "face-detected":
        return Notification("face_detected", profile, str(_int(data, "callId")))
    if event == "system-info" and body == "memo-recorded":
        return Notification("call_recorded", profile)
    return _parse_by_event(event, data, profile)


def parse(data: dict[str, Any]) -> Notification | None:
    try:
        if data.get("comelitPayload") is not None:
            return _parse_sdk(data)
        return _parse_cloud(data)
    except (AttributeError, TypeError, ValueError):
        return None
