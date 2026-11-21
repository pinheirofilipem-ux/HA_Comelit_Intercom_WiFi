#!/usr/bin/env python3
"""READ-ONLY probe of YOUR OWN Comelit account. Run it on your own computer.

It logs in, then performs two GET requests (device discovery and the list of push channels
the official app registered) and prints their STRUCTURE with sensitive values masked, so the
output is safe to paste. It writes nothing to disk and never prints tokens or passwords.

    pip install aiohttp
    python probe_comelit.py          # asks for your email and password (nothing is stored)

Still glance over the output before pasting: ids keep only 4 leading and 4 trailing characters + length.
"""
import asyncio, base64, getpass, hashlib, json, os, re, secrets, sys
from urllib.parse import parse_qs, urlparse
import aiohttp

# ---- login (copy of the login in custom_components/comelit_intercom_wifi/api.py, so this file is standalone) ----
import base64
import hashlib
import secrets
from urllib.parse import parse_qs, urlparse


API = "https://api.comelitgroup.com"
CLIENT_ID = "kgDV0WRlQcSF4jPsz887lOTPyVVtP7Oh"
REDIRECT_URI = "https://app.comelitgroup.com/oauth_redirect/comelit"


class AuthError(Exception):
    """Login failed. Messages never include credentials, codes or tokens."""


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


async def async_login(session: aiohttp.ClientSession, email: str, password: str) -> dict:
    """Return the token response dict ({"access_token", "expires_in", ...})."""
    verifier = secrets.token_urlsafe(32)
    state = secrets.token_urlsafe(16)
    timeout = aiohttp.ClientTimeout(total=30)
    try:
        async with session.post(
            f"{API}/o-auth-2/auth", allow_redirects=False, timeout=timeout,
            json={"username": email, "password": password, "responseType": "code",
                  "clientId": CLIENT_ID, "redirectUri": REDIRECT_URI, "scope": "all",
                  "state": state, "codeChallenge": _challenge(verifier),
                  "codeChallengeMethod": "S256"}) as resp:
            if resp.status in (400, 401, 403):
                raise AuthError("Comelit rejected the account credentials")
            if resp.status in (301, 302, 303, 307, 308):
                location = resp.headers.get("Location", "")
            elif 200 <= resp.status < 300:
                # the API answers 200 with the redirect target in the JSON body
                body = await resp.json(content_type=None)
                location = body.get("location", "") if isinstance(body, dict) else ""
                if not location:
                    keys = sorted(body) if isinstance(body, dict) else type(body).__name__
                    raise AuthError(f"Login answered without a redirect location (keys: {keys})")
            else:
                raise AuthError(f"Unexpected login response (HTTP {resp.status})")
        parsed, expected = urlparse(location), urlparse(REDIRECT_URI)
        query = parse_qs(parsed.query)
        if ((parsed.scheme, parsed.netloc, parsed.path)
                != (expected.scheme, expected.netloc, expected.path)
                or query.get("state") != [state] or len(query.get("code", [])) != 1):
            raise AuthError("Invalid authorization redirect")
        async with session.post(
            f"{API}/o-auth-2/token", allow_redirects=False, timeout=timeout,
            data={"grant_type": "authorization_code", "client_id": CLIENT_ID,
                  "redirect_uri": REDIRECT_URI, "scope": "all",
                  "code": query["code"][0], "code_verifier": verifier}) as resp:
            if resp.status >= 300:
                raise AuthError(f"Token request failed (HTTP {resp.status})")
            token = await resp.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError):
        raise AuthError("Cannot communicate with Comelit") from None
    if not isinstance(token, dict) or not isinstance(token.get("access_token"), str):
        raise AuthError("No access token in response")
    return token


class _Auth:
    API = API
    async_login = staticmethod(async_login)
auth = _Auth

SHOW = {"capabilities", "displayCategories", "family", "context", "channelType", "clientType",
        "os", "appId", "appVersion", "enabled", "modes", "osVersion", "deviceVendor",
        "deviceType", "model", "expiresAt", "categories"}
ENUMLIKE = re.compile(r"^[A-Za-z]+$")


def mask(value, key=""):
    if isinstance(value, dict):
        return {k: mask(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [mask(v, key) for v in value]
    if isinstance(value, str):
        if key in SHOW and not key.lower().endswith("token"):
            return value
        return (f"{value[:4]}...{value[-4:]}(len {len(value)})" if len(value) > 12
                else f"{value[:2]}..(len {len(value)})") if value else ""
    return value


def jwt_claim_names(token):
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return sorted(json.loads(base64.urlsafe_b64decode(part)))
    except Exception:
        return "not a JWT"


async def get(session, token, path):
    async with session.get(auth.API + path, headers={
            "Authorization": f"bearer {token}", "User-Agent": "okhttp/4.12.0"}) as resp:
        text = await resp.text()
        try:
            body = json.loads(text) if text else None
        except ValueError:
            body = "<non-json>"
        return resp.status, body


async def main():
    email = os.environ.get("COMELIT_EMAIL") or input("Comelit email: ")
    password = os.environ.get("COMELIT_PASSWORD") or getpass.getpass("Password: ")
    async with aiohttp.ClientSession() as session:
        token = await auth.async_login(session, email, password)
        access = token["access_token"]
        print("token response keys:", sorted(token), "| expires_in:", token.get("expires_in"))
        print("access token JWT claim names:", jwt_claim_names(access))
        for title, path in (
                ("DISCOVERY", "/servicerest/devicecom/endpoints/discovery"),
                ("PUSH_MOBILE CHANNELS", "/servicerest/channelservice/channels/bulk/PUSH_MOBILE")):
            status, body = await get(session, access, path)
            print(f"\n=== {title} (HTTP {status}) ===")
            print(json.dumps(mask(body), indent=2))


asyncio.run(main())
