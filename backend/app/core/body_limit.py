"""A ceiling on request bodies, applied before any route reads them.

FastAPI reads a JSON or form body whole, also on the sign-in routes, so without this one request can fill the server's
memory. The upload routes are left out: app/core/upload_guard.py gives them their own, larger ceiling. Questions may
carry pictures, so the ask routes take more, from an admitted reader only, one at a time each. A body must keep
coming, and all the bodies held at once share one ceiling."""
import asyncio
import re

from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.api.errors import NotAdmitted

TOO_LARGE = "This request is too large."
ASK_ROUTE = re.compile(r"/api/v1/(papers|documents)/[^/]+/ask(/stream)?")
ASK_LIMIT = 45 * 1024 * 1024           # four 8 MB pictures as base64, and the question
_large = asyncio.Semaphore(3)          # large bodies being read at once; the rest wait their turn
SLOT_WAIT_SECONDS = 30
IDLE_SECONDS = 20                      # longest silence inside a body
GRACE_SECONDS = 30                     # after this, a body must have averaged MIN_BYTES_PER_SECOND
MIN_BYTES_PER_SECOND = 32 * 1024
HELD_LIMIT = 200 * 1024 * 1024         # bytes of request bodies this process holds at once
SMALL_BODY = 64 * 1024                 # an ordinary request: never refused because others are large
_held = 0
_reading: set[str] = set()             # readers with a large body in hand


def paced(receive, seconds: float | None = None):
    """``receive`` that raises TimeoutError for a body that stalls, trickles or takes longer than ``seconds``. Once
    the body is in, waiting (for the client to go away) is not timed."""
    started, total, done = None, 0, False

    async def next_message():
        nonlocal started, total, done
        if done:
            return await receive()
        clock = asyncio.get_running_loop().time
        started = clock() if started is None else started
        allowed = GRACE_SECONDS + total / MIN_BYTES_PER_SECOND
        left = started + (min(allowed, seconds) if seconds else allowed) - clock()
        if left <= 0:
            raise TimeoutError
        message = await asyncio.wait_for(receive(), min(IDLE_SECONDS, left))
        total += len(message.get("body", b""))
        done = message["type"] != "http.request" or not message.get("more_body", False)
        return message

    return next_message


async def _admitted(scope) -> dict | None:
    """The reader, by the same check every endpoint makes (app/api/deps.py::get_current_user). None without a session;
    raises NotAdmitted."""
    from app.api.deps import get_current_user
    from app.database.connection import async_session_factory

    async with async_session_factory() as db:
        try:
            return await get_current_user(Request(scope), db)
        except HTTPException:
            return None


class BodyLimitMiddleware:
    def __init__(self, app, limit: int, exempt: tuple[str, ...] = (), seconds: float = 60):
        self.app, self.limit, self.exempt, self.seconds = app, limit, frozenset(exempt), seconds

    async def __call__(self, scope, receive, send):
        global _held
        if scope["type"] != "http" or (scope["method"] == "POST" and scope["path"] in self.exempt):
            return await self.app(scope, receive, send)

        async def refuse(status, detail, **more):
            await JSONResponse({"detail": detail, **more}, status_code=status,
                               headers={"Retry-After": "10"} if status in (429, 503) else None)(scope, receive, send)

        length = dict(scope["headers"]).get(b"content-length", b"0")
        length = int(length) if length.isdigit() else 0
        limit, seconds, reader = self.limit, self.seconds, None
        ask = scope["method"] == "POST" and ASK_ROUTE.fullmatch(scope["path"])
        if ask and (length > limit or not length):
            try:
                user = await _admitted(scope)
            except NotAdmitted as waiting:
                if length > limit:
                    return await refuse(423, "The site is at capacity right now. Please wait.",
                                        code="NOT_ADMITTED", queue_position=waiting.queue_position)
                user = None
            else:
                if user is None and length > limit:
                    return await refuse(401, "Session expired — please log in again")
            if user is not None:
                reader, limit, seconds = str(user["id"]), ASK_LIMIT, max(seconds, 300)
        if length > limit:
            return await refuse(413, TOO_LARGE)
        if reader is not None:
            if reader in _reading:
                return await refuse(429, "Your earlier question is still being handled. Try again in a moment.")
            _reading.add(reader)

        # Read it here (at most `limit` bytes are kept), then hand the same messages on.
        messages, total, held = [], 0, 0
        next_message = paced(receive, seconds)

        async def read() -> int:
            """0, or the status to refuse with."""
            nonlocal total, held
            global _held
            while True:
                message = await next_message()
                messages.append(message)
                if message["type"] != "http.request":
                    return 0
                size = len(message.get("body", b""))
                total, held, _held = total + size, held + size, _held + size
                if total > limit:
                    return 413
                if _held > HELD_LIMIT and total > SMALL_BODY:
                    return 503
                if not message.get("more_body", False):
                    return 0

        try:
            try:
                if reader is None:
                    status = await read()
                else:
                    try:
                        async with asyncio.timeout(SLOT_WAIT_SECONDS):
                            await _large.acquire()
                    except TimeoutError:
                        return await refuse(503, "The server is busy. Please try again in a moment.")
                    try:
                        status = await read()
                    finally:
                        _large.release()
            except TimeoutError:
                return await refuse(408, "The request took too long to arrive.")
            if status:
                messages.clear()
                return await refuse(status, TOO_LARGE if status == 413 else
                                    "The server is busy. Please try again in a moment.")

            async def replay():
                return messages.pop(0) if messages else await receive()

            return await self.app(scope, replay, send)
        finally:
            _held -= held
            if reader is not None:
                _reading.discard(reader)
