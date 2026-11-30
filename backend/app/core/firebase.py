"""Firebase Authentication, spoken to by our own server over its REST API.

There is no Firebase SDK in the browser: the page posts to us, we call Identity
Toolkit with httpx, and we verify the ID token that comes back ourselves (RS256
against Google's securetoken certificates, issuer, audience, expiry, subject,
auth_time) before a session is opened. Passwords go from the request to Google
and nowhere else: never stored, logged, echoed or put into an error. An error
carries a short Firebase code only; the request address (which holds the public
API key) is never part of one.

Switch: FIREBASE_API_KEY + FIREBASE_PROJECT_ID (+ FIREBASE_AUTH_MODE=on), see
``settings.firebase_enabled``. This module does not look at the switch; callers do.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Optional

import httpx
from cryptography import x509

from app.core import jwt_rs256
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)
# httpx logs every request URL at INFO and ours carry the API key in the query.
_httpx_log = logging.getLogger("httpx")
_httpx_log.setLevel(max(_httpx_log.level, logging.WARNING))

IDENTITY_URL = "https://identitytoolkit.googleapis.com/v1"
CERTS_URL = "https://www.googleapis.com/robot/v1/metadata/x509/securetoken@system.gserviceaccount.com"
TIMEOUT_SECONDS = 8.0
CERTS_DEFAULT_TTL = 3600.0
CERTS_MAX_TTL = 86400.0
CERTS_RETRY_GAP = 30.0
LEEWAY = 30
# A token we asked for a moment ago must have been authenticated a moment ago.
MAX_AUTH_AGE_SECONDS = 600

# Test seam: an httpx transport (MockTransport) in place of the network.
_transport: Optional[httpx.AsyncBaseTransport] = None
_keys: dict = {}
_keys_fetched_at = 0.0
_keys_ttl = CERTS_DEFAULT_TTL


class FirebaseError(Exception):
    """A refused or failed Firebase call. `code` is Firebase's own short code
    (EMAIL_EXISTS, WEAK_PASSWORD, INVALID_LOGIN_CREDENTIALS ...), or UNREACHABLE /
    BAD_RESPONSE when we could not talk to it. Never carries the request."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code

    @property
    def is_outage(self) -> bool:
        return self.code in ("UNREACHABLE", "BAD_RESPONSE")


@dataclass(frozen=True)
class FirebaseSession:
    id_token: str
    uid: str


@dataclass(frozen=True)
class FirebaseIdentity:
    uid: str
    email: str
    provider: str
    auth_time: float


def reset_key_cache() -> None:
    global _keys, _keys_fetched_at, _keys_ttl
    _keys, _keys_fetched_at, _keys_ttl = {}, 0.0, CERTS_DEFAULT_TTL


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=_transport, follow_redirects=False)


async def _call(action: str, body: dict) -> dict:
    try:
        async with _client() as client:
            response = await client.post(
                f"{IDENTITY_URL}/{action}", params={"key": settings.firebase_api_key}, json=body
            )
            data = response.json()
    except httpx.HTTPError:
        raise FirebaseError("UNREACHABLE") from None
    except ValueError:
        raise FirebaseError("BAD_RESPONSE") from None
    if response.status_code >= 400 or not isinstance(data, dict):
        message = ""
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict):
            message = str(error.get("message", ""))
        elif isinstance(error, str):
            message = error
        code = re.split(r"\s*:\s*", message, maxsplit=1)[0].strip().upper()
        if response.status_code >= 500 or not re.fullmatch(r"[A-Z0-9_]{3,80}", code):
            raise FirebaseError("BAD_RESPONSE")
        raise FirebaseError(code)
    return data


def _session(body: dict) -> FirebaseSession:
    token, uid = body.get("idToken"), body.get("localId")
    if not isinstance(token, str) or not token or not isinstance(uid, str) or not uid:
        raise FirebaseError("BAD_RESPONSE")
    return FirebaseSession(token, uid)


async def sign_up(email: str, password: str) -> FirebaseSession:
    return _session(await _call("accounts:signUp", {"email": email, "password": password, "returnSecureToken": True}))


async def sign_in(email: str, password: str) -> FirebaseSession:
    return _session(
        await _call("accounts:signInWithPassword", {"email": email, "password": password, "returnSecureToken": True})
    )


async def send_password_reset(email: str) -> None:
    await _call("accounts:sendOobCode", {"requestType": "PASSWORD_RESET", "email": email})


async def lookup(id_token: str) -> tuple[Optional[int], str]:
    """(passwordUpdatedAt in ms or None, the address Firebase holds for the account now)."""
    body = await _call("accounts:lookup", {"idToken": id_token})
    users = body.get("users")
    if not isinstance(users, list) or not users or not isinstance(users[0], dict):
        raise FirebaseError("BAD_RESPONSE")
    account = users[0]
    value = account.get("passwordUpdatedAt")
    updated: Optional[int] = None
    if not isinstance(value, bool) and isinstance(value, (int, float, str)):
        try:
            updated = int(float(value))
        except ValueError:
            updated = None
    email = account.get("email")
    return updated, email if isinstance(email, str) else ""


# ── ID token verification ────────────────────────────────────────────────────


async def _load_keys(force: bool = False) -> None:
    global _keys, _keys_fetched_at, _keys_ttl
    now = time.monotonic()
    fresh = bool(_keys) and now - _keys_fetched_at < _keys_ttl
    if fresh and not force:
        return
    if force and _keys and now - _keys_fetched_at < CERTS_RETRY_GAP:
        return  # an unknown key id must not turn into a flood of certificate downloads
    try:
        async with _client() as client:
            response = await client.get(CERTS_URL)
            data = response.json()
        keys = {
            kid: x509.load_pem_x509_certificate(pem.encode()).public_key()
            for kid, pem in data.items()
            if isinstance(kid, str) and isinstance(pem, str)
        }
    except (httpx.HTTPError, ValueError, AttributeError):
        raise FirebaseError("UNREACHABLE") from None
    if not keys:
        raise FirebaseError("UNREACHABLE")
    match = re.search(r"max-age=(\d+)", response.headers.get("cache-control", ""))
    _keys_ttl = min(max(float(match.group(1)), CERTS_DEFAULT_TTL / 6), CERTS_MAX_TTL) if match else CERTS_DEFAULT_TTL
    _keys, _keys_fetched_at = keys, now


async def verify_id_token(id_token: str, *, clock=time.time) -> FirebaseIdentity:
    """Check an ID token against Google's securetoken certificates. Raises
    jwt_rs256.TokenError (bad token) or FirebaseError (could not fetch the keys)."""
    header = jwt_rs256.unverified_header(id_token)
    kid = header.get("kid")
    if header.get("alg") != "RS256" or not isinstance(kid, str):
        raise jwt_rs256.TokenError("header")
    await _load_keys()
    if kid not in _keys:
        await _load_keys(force=True)
    if kid not in _keys:
        raise jwt_rs256.TokenError("kid")
    claims = jwt_rs256.verify(id_token, lambda _k: _keys[kid], now=clock)
    project = settings.firebase_project_id
    if claims.get("iss") != f"https://securetoken.google.com/{project}":
        raise jwt_rs256.TokenError("issuer")
    if claims.get("aud") != project:
        raise jwt_rs256.TokenError("audience")
    sub, auth_time, email = claims.get("sub"), claims.get("auth_time"), claims.get("email")
    if not isinstance(sub, str) or not sub or len(sub) > 128:
        raise jwt_rs256.TokenError("sub")
    if isinstance(auth_time, bool) or not isinstance(auth_time, (int, float)):
        raise jwt_rs256.TokenError("auth_time")
    if auth_time > clock() + LEEWAY or clock() - auth_time > MAX_AUTH_AGE_SECONDS:
        raise jwt_rs256.TokenError("auth_time")
    if not isinstance(email, str) or not email:
        raise jwt_rs256.TokenError("email")
    info = claims.get("firebase")
    provider = info.get("sign_in_provider") if isinstance(info, dict) else ""
    return FirebaseIdentity(sub, email, provider if isinstance(provider, str) else "", float(auth_time))
