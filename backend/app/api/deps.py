"""FastAPI dependencies."""

import os
from typing import AsyncIterator
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.connection import async_session_factory
from app.core.config import Settings, settings
from app.core import quota, tracing
from app.core.client_ip import client_ip


async def get_db() -> AsyncIterator[AsyncSession]:
    """Yield a database session per request."""
    async with async_session_factory() as session:
        yield session


def get_settings() -> Settings:
    """Return app settings."""
    return settings


# ------------------------------------------------------------------
# Auth: session cookie -> current user.
# ------------------------------------------------------------------


async def _resolve_session_user(request: Request, db: AsyncSession) -> dict | None:
    """Session cookie -> user row, or None if missing/invalid/expired.

    Pure session resolution — no capacity/admission check. Shared by
    get_current_user (which enforces admission on top of this) and
    get_current_user_optional (which deliberately does NOT — GET /me needs
    to know a user is logged in even while they're queued, so it can report
    that instead of "not logged in").
    """
    from app.core.auth import get_session_user_id
    from app.database.repositories import users as user_repo

    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        return None

    user_id = await get_session_user_id(token)
    if not user_id:
        return None

    return await user_repo.get_user_by_id(db, user_id)


def _trace_user(user: dict) -> None:
    """Tag the current request's trace with who made it (id only)."""
    tracing.set_attributes(**{"user.id": str(user.get("id"))})


async def get_current_user(
    request: Request, db: AsyncSession = Depends(get_db)
) -> dict:
    """The logged-in, ADMITTED user — 401 if the session cookie is missing/
    invalid/expired, or 423 (via NotAdmitted) if the site is at its
    concurrent-active-user cap and this session hasn't been let in yet (see
    app.core.capacity). Every real endpoint depends on this, so a queued
    user's requests are refused here regardless of what their tab shows.

    A cross-tenant resource access (a valid session hitting someone else's
    paper/study/etc.) is NOT this dependency's job — that 404s at the point
    the resource is loaded (see the endpoints' `_require_document`-style
    helpers), not here. This only establishes "who is asking, and are they
    allowed in right now".
    """
    from app.api.errors import NotAdmitted
    from app.core import capacity

    user = await _resolve_session_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Session expired — please log in again")

    admitted, queue_position = await capacity.touch_and_check_admission(user["id"])
    if not admitted:
        raise NotAdmitted(queue_position)

    _trace_user(user)
    quota.reader.set((user["id"], user.get("created_at")))
    return user


async def get_current_user_optional(
    request: Request, db: AsyncSession = Depends(get_db)
) -> dict | None:
    """Like get_current_user, but returns None instead of 401 — for GET /auth/me,
    which the frontend polls on load precisely to find out whether anyone is
    logged in. Deliberately does NOT enforce the capacity/admission check
    get_current_user does: /me is exactly what a queued user's tab polls to
    learn when they've been let in, so it must keep answering for them."""
    return await _resolve_session_user(request, db)


# ------------------------------------------------------------------
# Rate limiting for the auth endpoints specifically. The app-wide
# RateLimitMiddleware (app/core/security.py) is deliberately generic and, per
# its own docstring, isn't even correctly shared across the API's
# --workers 2 processes — nowhere near tight enough to blunt credential
# stuffing or invite-code brute-forcing. This is a separate, stricter,
# Redis-backed limiter (Redis is already required for sessions), so it works
# correctly regardless of worker count.
# ------------------------------------------------------------------

_AUTH_RATE_LIMIT = 10  # attempts
_AUTH_RATE_WINDOW_SECONDS = 60


async def enforce_auth_rate_limit(request: Request) -> None:
    from app.core.auth_limits import source_key
    from app.core.redis import get_redis

    ip = source_key(client_ip(request))
    key = f"authrl:{ip}"
    r = get_redis()
    count = await r.incr(key)
    ttl = await r.ttl(key)
    if count == 1 or ttl < 0:      # also heals a key that lost its expiry (the process died between INCR and EXPIRE)
        await r.expire(key, _AUTH_RATE_WINDOW_SECONDS)
        ttl = _AUTH_RATE_WINDOW_SECONDS
    if count > _AUTH_RATE_LIMIT:
        raise HTTPException(
            status_code=429,
            detail="Too many attempts — slow down and retry shortly.",
            headers={"Retry-After": str(max(1, ttl))},
        )


# ------------------------------------------------------------------
# Lightweight concurrency limiter for the expensive /ask path.
# On "your computer = server" with multiple users (or even one user with
# many tabs/sub-threads + research), we do not want 10+ simultaneous
# LLM calls (router + research rounds + synthesis) all hitting the same
# Ollama instance at once. This causes OOM, extreme latency, or GPU
# thrashing.
#
# Each uvicorn worker gets its own semaphore (with --workers 2 this gives
# reasonable headroom). A request waits at most ask_acquire_timeout_s for a
# slot and each user may hold ask_max_inflight_per_user at once (ask_slot).
# Tune via MAX_CONCURRENT_ASKS, ASK_MAX_INFLIGHT_PER_USER and
# ASK_ACQUIRE_TIMEOUT_S in the environment / .env.
# ------------------------------------------------------------------
import asyncio
from contextlib import asynccontextmanager

_max_concurrent_asks = int(os.getenv("MAX_CONCURRENT_ASKS", "3"))
_ask_semaphore = asyncio.Semaphore(_max_concurrent_asks)
# user id -> heavy LLM requests currently running or waiting for a slot
# (per uvicorn worker process, like the semaphore itself).
_user_inflight: dict[str, int] = {}


class AskBusy(HTTPException):
    """No LLM slot for this request right now: 429 when the user already has
    their own request running, 503 when the whole pool stayed full."""

    def __init__(self, status_code: int, detail: str, retry_after: int):
        super().__init__(status_code, detail, headers={"Retry-After": str(retry_after)})


@asynccontextmanager
async def ask_slot(user_id) -> AsyncIterator[None]:
    """Hold one global LLM slot for `user_id`, fairly.

    Refuses at once when the user is at their own cap, and gives up after
    `ask_acquire_timeout_s` when the pool is full. Everything is undone in
    `finally`, so an exception, a cancelled task or a closed stream generator
    (client disconnect) never leaks a slot.
    """
    uid = str(user_id)
    if _user_inflight.get(uid, 0) >= settings.ask_max_inflight_per_user:
        raise AskBusy(
            429,
            "You already have an answer being written. Wait for it to finish, then try again.",
            5,
        )
    # No await between the check above and this increment, so two requests of
    # the same user cannot both pass the check.
    _user_inflight[uid] = _user_inflight.get(uid, 0) + 1
    try:
        try:
            async with asyncio.timeout(settings.ask_acquire_timeout_s):
                await _ask_semaphore.acquire()
        except TimeoutError:
            raise AskBusy(
                503, "The AI is busy right now. Please try again in a moment.", 10
            ) from None
        try:
            yield
        finally:
            _ask_semaphore.release()
    finally:
        left = _user_inflight.get(uid, 1) - 1
        if left > 0:
            _user_inflight[uid] = left
        else:
            _user_inflight.pop(uid, None)


@asynccontextmanager
async def ai_slot(user_id) -> AsyncIterator[None]:
    """A slot for an answer that is about to be written, counted against the day's AI limit. Enter it only after the
    question's target is known to exist."""
    async with ask_slot(user_id):
        if not await quota.take("ai", str(user_id)):
            raise AskBusy(429, quota.DETAIL["ai"], quota.seconds_to_midnight())
        yield


async def get_ask_limiter(
    current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db),
) -> AsyncIterator[None]:
    """FastAPI dependency that limits concurrent /ask executions per user and
    globally.

    Must be a plain async generator (NOT @asynccontextmanager): FastAPI wraps
    the generator into a context manager itself. Decorating it again returns
    an _AsyncGeneratorContextManager that FastAPI then tries to use as an
    async iterator, which raises TypeError at dependency resolution time.
    """
    await db.commit()                 # hold no database connection while waiting for a slot
    async with ask_slot(current_user["id"]):
        yield
