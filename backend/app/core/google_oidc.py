"""Google sign-in: the server-side OpenID Connect authorization-code flow.

The browser is only ever redirected to Google and back. Everything that decides
who the person is happens here: PKCE (the code verifier never leaves our
Redis), a one-time `state` bound to the browser that started the flow by a
short-lived cookie, a `nonce` that must come back inside the ID token, the code
exchange over TLS with the client secret, and a full check of the ID token
(RS256 against Google's JWKS, issuer, audience, expiry, nonce, subject,
verified email). The tokens and the secret are never logged.

The redirect after the callback is always the site's own front door: there is
no `next` or `redirect` parameter anywhere, so nothing can be turned into an
open redirect.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlencode

import httpx

from app.core import jwt_rs256
from app.core.config import settings
from app.core.logging import get_logger
from app.core.redis import get_redis

logger = get_logger(__name__)

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
CALLBACK_PATH = "/api/v1/auth/google/callback"
FLOW_TTL_SECONDS = 300
BINDER_COOKIE = "9xaipal_oauth"
TIMEOUT_SECONDS = 8.0
JWKS_TTL = 3600.0
JWKS_RETRY_GAP = 30.0

# Test seam: an httpx transport (MockTransport) in place of the network.
_transport: Optional[httpx.AsyncBaseTransport] = None
_keys: dict = {}
_keys_fetched_at = 0.0


class GoogleSignInError(Exception):
    """The sign-in cannot go on. `code` is a short reason for the log, never shown with details."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class GoogleIdentity:
    subject: str
    email: str
    email_verified: bool
    name: str
    # Google's hosted-domain claim, lower-cased: the Workspace domain that owns the account, or "".
    # With it, and only with it, Google is authoritative for a non-Gmail address.
    hd: str = ""


def reset_key_cache() -> None:
    global _keys, _keys_fetched_at
    _keys, _keys_fetched_at = {}, 0.0


def redirect_uri() -> str:
    return settings.public_origin + CALLBACK_PATH


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=_transport, follow_redirects=False)


async def begin() -> tuple[str, str]:
    """Start a flow. Returns (authorize URL to redirect to, binder to put in the cookie)."""
    state, nonce, verifier, binder = (secrets.token_urlsafe(32) for _ in range(4))
    await get_redis().set(
        f"oauthflow:{_hash(state)}",
        json.dumps({"nonce": nonce, "verifier": verifier, "binder": _hash(binder)}),
        ex=FLOW_TTL_SECONDS,
    )
    query = urlencode({
        "client_id": settings.google_oauth_client_id,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": _challenge(verifier),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    })
    return f"{AUTHORIZE_URL}?{query}", binder


async def _take_flow(state: str, binder: Optional[str]) -> dict:
    """Use a pending flow exactly once (it is deleted whatever happens next)."""
    if not state or len(state) > 200:
        raise GoogleSignInError("state")
    r = get_redis()
    key = f"oauthflow:{_hash(state)}"
    pipe = r.pipeline()
    pipe.get(key)
    pipe.delete(key)
    raw, _ = await pipe.execute()
    if raw is None:
        raise GoogleSignInError("state_unknown")
    try:
        flow = json.loads(raw)
    except ValueError:
        raise GoogleSignInError("state") from None
    if not binder or not secrets.compare_digest(flow.get("binder", ""), _hash(binder)):
        raise GoogleSignInError("binder")
    return flow


async def discard_flow(state: str, binder: Optional[str]) -> None:
    """Use up a pending flow without finishing it (Google answered with an error)."""
    await _take_flow(state, binder)


async def _exchange(code: str, verifier: str) -> str:
    try:
        async with _client() as client:
            response = await client.post(TOKEN_URL, data={
                "code": code,
                "client_id": settings.google_oauth_client_id,
                "client_secret": settings.google_oauth_client_secret,
                "redirect_uri": redirect_uri(),
                "grant_type": "authorization_code",
                "code_verifier": verifier,
            })
            body = response.json()
    except (httpx.HTTPError, ValueError):
        raise GoogleSignInError("token_unreachable") from None
    token = body.get("id_token") if isinstance(body, dict) else None
    if response.status_code != 200 or not isinstance(token, str) or not token:
        raise GoogleSignInError("token_refused")
    return token


async def _load_keys(force: bool) -> None:
    global _keys, _keys_fetched_at
    now = time.monotonic()
    fresh = bool(_keys) and now - _keys_fetched_at < JWKS_TTL
    if fresh and not force:
        return
    if force and _keys and now - _keys_fetched_at < JWKS_RETRY_GAP:
        return
    try:
        async with _client() as client:
            response = await client.get(JWKS_URL)
            data = response.json()
        keys = {}
        for jwk in data.get("keys", []):
            if isinstance(jwk, dict) and isinstance(jwk.get("kid"), str) and jwk.get("kty") == "RSA":
                keys[jwk["kid"]] = jwt_rs256.rsa_key_from_jwk(jwk)
    except (httpx.HTTPError, ValueError, AttributeError, jwt_rs256.TokenError):
        raise GoogleSignInError("jwks_unreachable") from None
    if not keys:
        raise GoogleSignInError("jwks_unreachable")
    _keys, _keys_fetched_at = keys, now


async def verify_id_token(id_token: str, nonce: str, *, clock=time.time) -> GoogleIdentity:
    try:
        header = jwt_rs256.unverified_header(id_token)
        kid = header.get("kid")
        if not isinstance(kid, str):
            raise jwt_rs256.TokenError("kid")
        await _load_keys(False)
        if kid not in _keys:
            await _load_keys(True)
        if kid not in _keys:
            raise jwt_rs256.TokenError("kid")
        claims = jwt_rs256.verify(id_token, lambda _k: _keys[kid], now=clock)
    except jwt_rs256.TokenError as exc:
        raise GoogleSignInError(f"id_token_{exc.code}") from None
    if claims.get("iss") not in ISSUERS:
        raise GoogleSignInError("id_token_issuer")
    aud = claims.get("aud")
    audiences = aud if isinstance(aud, list) else [aud]
    if settings.google_oauth_client_id not in audiences:
        raise GoogleSignInError("id_token_audience")
    if len(audiences) > 1 and claims.get("azp") != settings.google_oauth_client_id:
        raise GoogleSignInError("id_token_azp")
    iat = claims.get("iat")
    if isinstance(iat, bool) or not isinstance(iat, (int, float)) or iat > clock() + jwt_rs256.LEEWAY_SECONDS:
        raise GoogleSignInError("id_token_iat")
    got_nonce = claims.get("nonce")
    if not isinstance(got_nonce, str) or not secrets.compare_digest(got_nonce, nonce):
        raise GoogleSignInError("id_token_nonce")
    sub, email = claims.get("sub"), claims.get("email")
    if not isinstance(sub, str) or not sub or len(sub) > 255 or not isinstance(email, str) or not email:
        raise GoogleSignInError("id_token_claims")
    # Google sends a boolean; a string "true" is accepted only because older
    # tokens did that. Anything else is not verified.
    verified = claims.get("email_verified")
    verified = verified is True or verified == "true"
    name = claims.get("name")
    hd = claims.get("hd")
    return GoogleIdentity(
        sub, email.strip(), verified, name.strip()[:120] if isinstance(name, str) else "",
        hd.strip().lower() if isinstance(hd, str) else "",
    )


async def complete(code: str, state: str, binder: Optional[str]) -> GoogleIdentity:
    """Finish a flow: returns the verified Google identity or raises GoogleSignInError."""
    if not code or len(code) > 2048:
        raise GoogleSignInError("code")
    flow = await _take_flow(state, binder)
    id_token = await _exchange(code, flow["verifier"])
    return await verify_id_token(id_token, flow["nonce"])
