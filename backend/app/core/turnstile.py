"""Cloudflare Turnstile verification for the public auth endpoints.

Signup and login are the two unauthenticated writes on this API. Each must
carry a one-time token the browser's Turnstile widget produced; this module
asks Cloudflare whether that token is genuine.

Switch: TURNSTILE_SECRET_KEY. Unset means the check is skipped (local dev,
tests) with one warning per process. Set means it is enforced.

What happens when the check cannot be completed, by endpoint:

* signup fails CLOSED (503). An outage must not become an open door for
  account spam, and a new user can simply retry in a few minutes.
* login fails OPEN, but only when Cloudflare itself is down or our secret is
  broken, and only because ``enforce_auth_rate_limit`` already ran before this
  check (so the open path is still limited per IP) and the password is still
  verified. A Cloudflare outage therefore never locks existing users out.

A token that is missing, spent, expired, minted for another action or solved on
another hostname is always a 400, in both endpoints. Tokens are single use:
Cloudflare enforces that, the frontend resets its widget after every attempt.
The token and the secret are never logged.
"""

from __future__ import annotations

from typing import Optional

import httpx
from fastapi import HTTPException, Request

from app.core.client_ip import client_ip
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
_TIMEOUT_SECONDS = 5.0
_MAX_TOKEN_LENGTH = 2048  # Cloudflare's documented maximum

_REFUSED = "Human check failed. Please complete the check and try again."
_UNAVAILABLE = "We could not run the human check right now. Please try again in a few minutes."

# Error codes that mean WE are broken (wrong or revoked secret, Cloudflare
# having a bad day), not that the visitor failed.
_SERVICE_ERRORS = {"missing-input-secret", "invalid-input-secret", "internal-error"}

# Test seam: an httpx transport (MockTransport) in place of the network.
_transport: Optional[httpx.AsyncBaseTransport] = None
_warned_disabled = False


def enabled() -> bool:
    return bool(settings.turnstile_secret_key)


async def _siteverify(data: dict) -> dict:
    """POST to Cloudflare. Raises httpx.HTTPError on timeout, network failure
    or a non-2xx answer, which callers treat as 'Cloudflare unreachable'."""
    async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS, transport=_transport) as client:
        resp = await client.post(SITEVERIFY_URL, data=data)
        resp.raise_for_status()
        return resp.json()


def _visitor_ip(request: Request) -> Optional[str]:
    # The real client address as the rest of the app sees it (X-Real-IP, trusted
    # only when it comes from our own proxy). Cloudflare takes it as an optional
    # extra signal, so "unknown" is left out.
    ip = client_ip(request)
    return None if not ip or ip == "unknown" else ip


async def require_human(
    request: Request,
    token: Optional[str],
    *,
    action: str,
    fail_open: bool,
) -> None:
    """Raise HTTPException unless the request carries a valid Turnstile token."""
    global _warned_disabled
    if not enabled():
        if not _warned_disabled:
            _warned_disabled = True
            logger.warning("Turnstile is OFF (TURNSTILE_SECRET_KEY is not set): signup and login are not checked")
        return

    if not token or len(token) > _MAX_TOKEN_LENGTH:
        raise HTTPException(status_code=400, detail=_REFUSED)

    data = {"secret": settings.turnstile_secret_key, "response": token}
    ip = _visitor_ip(request)
    if ip:
        data["remoteip"] = ip

    try:
        result = await _siteverify(data)
    except (httpx.HTTPError, ValueError) as exc:
        return _cannot_verify(action, fail_open, f"Cloudflare unreachable ({type(exc).__name__})")

    if not isinstance(result, dict):
        return _cannot_verify(action, fail_open, "unreadable answer from Cloudflare")

    codes = set(result.get("error-codes") or [])
    if not result.get("success"):
        if codes & _SERVICE_ERRORS:
            return _cannot_verify(action, fail_open, f"Cloudflare reported {sorted(codes & _SERVICE_ERRORS)}")
        logger.info("Turnstile refused a %s token: %s", action, sorted(codes))
        raise HTTPException(status_code=400, detail=_REFUSED)

    hostname = str(result.get("hostname") or "").lower()
    if hostname not in settings.turnstile_hostname_list:
        logger.warning("Turnstile token for %s solved on unexpected hostname %r", action, hostname)
        raise HTTPException(status_code=400, detail=_REFUSED)

    if result.get("action") != action:
        logger.warning("Turnstile token for %s carried action %r", action, result.get("action"))
        raise HTTPException(status_code=400, detail=_REFUSED)


def _cannot_verify(action: str, fail_open: bool, why: str) -> None:
    if fail_open:
        logger.warning("Turnstile %s check skipped, %s; letting it through (rate limit still applies)", action, why)
        return
    logger.error("Turnstile %s check could not run, %s; refusing", action, why)
    raise HTTPException(status_code=503, detail=_UNAVAILABLE)
