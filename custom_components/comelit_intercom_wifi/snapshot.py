"""Download the call snapshot whose URL arrives in the push (extra.image-url).

No Home Assistant imports. The access token is only ever sent to Comelit hosts, never to
another host (a signed storage URL must be fetched without our Authorization header).
"""
from __future__ import annotations

from urllib.parse import urlparse

import aiohttp

MAX_BYTES = 5 * 1024 * 1024
COMELIT_SUFFIX = ".comelitgroup.com"


class SnapshotError(Exception):
    """Could not download the snapshot (message never contains the URL or a token)."""


def image_url_from_push(data: dict) -> str | None:
    """Pull extra.image-url out of a decoded push ('data' may be a JSON string)."""
    import json
    inner = data.get("data")
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except ValueError:
            return None
    extra = inner.get("extra") if isinstance(inner, dict) else None
    url = extra.get("image-url") if isinstance(extra, dict) else None
    return url if isinstance(url, str) and url.startswith("https://") else None


def _is_comelit_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == COMELIT_SUFFIX[1:] or host.endswith(COMELIT_SUFFIX)


async def async_fetch_snapshot(session: aiohttp.ClientSession, url: str,
                               access_token: str | None) -> tuple[bytes, str, dict]:
    """Return (image bytes, content type, info). Tries without credentials first; on 401/403
    and only for Comelit hosts, retries with the bearer token."""
    info: dict = {"host": urlparse(url).hostname, "authenticated": False}
    timeout = aiohttp.ClientTimeout(total=20)
    attempts: list[dict[str, str]] = [{}]
    if access_token and _is_comelit_host(url):
        attempts.append({"Authorization": f"bearer {access_token}",
                         "User-Agent": "okhttp/4.12.0"})
    last_status = None
    for headers in attempts:
        try:
            async with session.get(url, headers=headers, timeout=timeout,
                                   allow_redirects=False) as resp:
                last_status = resp.status
                if resp.status == 200:
                    # NB: content.read(n) returns only what has arrived so far (a truncated
                    # JPEG!), so read the stream to the end in chunks, with a size cap.
                    chunks, total = [], 0
                    async for chunk in resp.content.iter_chunked(65536):
                        total += len(chunk)
                        if total > MAX_BYTES:
                            raise SnapshotError("snapshot too large")
                        chunks.append(chunk)
                    body = b"".join(chunks)
                    if resp.content_length is not None and len(body) != resp.content_length:
                        raise SnapshotError("snapshot download was truncated")
                    info["authenticated"] = bool(headers)
                    return body, resp.content_type, info
        except (aiohttp.ClientError, TimeoutError):
            raise SnapshotError("cannot communicate with the snapshot host") from None
    raise SnapshotError(f"snapshot request failed (HTTP {last_status})")


def image_size(body: bytes) -> tuple[int, int] | None:
    """(width, height) of a JPEG or PNG without third-party libraries, or None."""
    if body[:8] == b"\x89PNG\r\n\x1a\n" and len(body) >= 24:
        return int.from_bytes(body[16:20], "big"), int.from_bytes(body[20:24], "big")
    if body[:2] != b"\xff\xd8":
        return None
    i = 2
    while i + 9 < len(body):
        if body[i] != 0xFF:
            i += 1
            continue
        marker = body[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        length = int.from_bytes(body[i + 2:i + 4], "big")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return int.from_bytes(body[i + 7:i + 9], "big"), int.from_bytes(body[i + 5:i + 7], "big")
        i += 2 + length
    return None


def url_shape(url: str) -> str:
    """Host + path with id-like segments replaced by <id>, and query parameter NAMES only.
    Safe to paste: it shows how snapshot URLs are built without the ids or signatures."""
    import re
    parsed = urlparse(url)
    parts = ["<id>" if (len(seg) >= 12 or re.fullmatch(r"[0-9a-fA-F-]{8,}|\d+", seg)) else seg
             for seg in parsed.path.split("/")]
    names = sorted({q.split("=")[0] for q in parsed.query.split("&") if q})
    return f"{parsed.hostname}{'/'.join(parts)}" + (f"?{'&'.join(n + '=<v>' for n in names)}" if names else "")


def snapshot_from_push(data: dict) -> dict | None:
    """{'snapshot_url', 'call_id', 'image_index'} for a push carrying a call snapshot URL."""
    import json
    url = image_url_from_push(data)
    if not url:
        return None
    inner = data.get("data")
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except ValueError:
            inner = {}
    inner = inner if isinstance(inner, dict) else {}
    extra = inner.get("extra") if isinstance(inner.get("extra"), dict) else {}
    return {"snapshot_url": url, "call_id": str(inner.get("callId", "")),
            "image_index": extra.get("image-index")}


def decode_b64_image(value: str) -> bytes | None:
    """Decode an embedded image string: optional data: URI prefix, std or urlsafe base64,
    padding optional, whitespace ignored. None if it does not decode to a JPEG/PNG."""
    import base64
    if "base64," in value[:64]:
        value = value.split("base64,", 1)[1]
    value = "".join(value.split()).replace("-", "+").replace("_", "/")
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4))
    except ValueError:
        return None
    return raw if raw[:2] == b"\xff\xd8" or raw[:4] == b"\x89PNG" else None


_placeholder_cache: tuple[bytes, str] | None = None


def placeholder_image() -> tuple[bytes, str]:
    """A neutral 640x480 image shown until the first snapshot arrives (e.g. after a restart),
    so consumers never get a broken image. JPEG via Pillow (always present in Home Assistant),
    falling back to a plain PNG built by hand."""
    global _placeholder_cache
    if _placeholder_cache is not None:
        return _placeholder_cache
    try:
        from io import BytesIO
        from PIL import Image, ImageDraw, ImageFont
        img = Image.new("RGB", (640, 480), (38, 42, 50))
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.load_default(size=26)
        except TypeError:           # older Pillow: fixed-size default font
            font = ImageFont.load_default()
        text = "No doorbell snapshot yet"
        left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
        draw.text(((640 - (right - left)) / 2, (480 - (bottom - top)) / 2), text,
                  fill=(150, 156, 166), font=font)
        out = BytesIO()
        img.save(out, format="JPEG", quality=80)
        _placeholder_cache = (out.getvalue(), "image/jpeg")
    except Exception:  # noqa: BLE001 - Pillow missing or broken: hand-made PNG
        import struct
        import zlib

        def chunk(kind: bytes, data: bytes) -> bytes:
            return (struct.pack(">I", len(data)) + kind + data
                    + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

        row = b"\x00" + bytes((38, 42, 50)) * 640
        png = (b"\x89PNG\r\n\x1a\n"
               + chunk(b"IHDR", struct.pack(">IIBBBBB", 640, 480, 8, 2, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress(row * 480, 9)) + chunk(b"IEND", b""))
        _placeholder_cache = (png, "image/png")
    return _placeholder_cache


# --- persistence of the last snapshot (so it survives restarts) ---------------------------

def _snapshot_file(hass, entry_id: str) -> str:
    return hass.config.path(".storage", f"comelit_intercom_wifi_{entry_id}.snapshot")


def _write(path: str, content_type: str, body: bytes) -> None:
    import os
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(content_type.encode() + b"\n" + body)
    os.replace(tmp, path)


def _read(path: str):
    import os
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
        ctype, _, body = raw.partition(b"\n")
        if not body or image_size(body) is None:
            return None
        return body, ctype.decode(), os.path.getmtime(path)
    except OSError:
        return None


async def async_save_snapshot(hass, entry_id: str, body: bytes, content_type: str) -> None:
    """Keep the last snapshot on disk (HA .storage, not exposed over HTTP)."""
    try:
        await hass.async_add_executor_job(_write, _snapshot_file(hass, entry_id), content_type, body)
    except OSError:
        pass


async def async_load_snapshot(hass, entry_id: str):
    """Return (body, content_type, mtime) of the stored snapshot, or None."""
    return await hass.async_add_executor_job(_read, _snapshot_file(hass, entry_id))


async def async_delete_snapshot(hass, entry_id: str) -> None:
    import os

    def _rm():
        try:
            os.remove(_snapshot_file(hass, entry_id))
        except OSError:
            pass
    await hass.async_add_executor_job(_rm)
