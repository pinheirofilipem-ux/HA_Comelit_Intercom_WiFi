"""Pure helpers for decoding FCM web-push style data messages (no third-party imports)."""
from __future__ import annotations


def param(header: str, name: str) -> str | None:
    """Value of `name` in a header like 'dh=BAS...;p256ecdsa=BI...' or 'salt=abc'.

    firebase-messaging 0.4.5 does value[3:]/[5:] and so breaks when the header carries more
    than one parameter or different ordering; this finds the parameter by name instead.
    """
    for part in header.replace(",", ";").split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key.strip().lower() == name:
            return value.strip()
    return None


def pad_b64(value: str) -> str:
    """Re-add the '=' padding that urlsafe_b64decode needs."""
    return value + "=" * (-len(value) % 4)
