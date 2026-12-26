"""A ceiling on request bodies, applied before any route reads them.

FastAPI reads a JSON or form body whole, also on the sign-in routes, so without this one request can fill the server's
memory. The upload routes are left out: app/core/upload_guard.py gives them their own, larger ceiling. Questions may
carry pictures, so the ask routes take more, from a signed-in reader only."""
import asyncio
import re

from starlette.requests import Request
from starlette.responses import JSONResponse

TOO_LARGE = "This request is too large."
ASK_ROUTE = re.compile(r"/api/v1/(papers|documents)/[^/]+/ask(/stream)?")
ASK_LIMIT = 45 * 1024 * 1024           # four 8 MB pictures as base64, and the question
_large = asyncio.Semaphore(3)          # large bodies being read at once; the rest wait their turn


async def _signed_in(scope) -> bool:
    from app.api.deps import _resolve_session_user
    from app.database.connection import async_session_factory

    async with async_session_factory() as db:
        return bool(await _resolve_session_user(Request(scope), db))


class BodyLimitMiddleware:
    def __init__(self, app, limit: int, exempt: tuple[str, ...] = (), seconds: float = 60):
        self.app, self.limit, self.exempt, self.seconds = app, limit, frozenset(exempt), seconds

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or (scope["method"] == "POST" and scope["path"] in self.exempt):
            return await self.app(scope, receive, send)

        async def refuse(status, detail):
            await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)

        length = dict(scope["headers"]).get(b"content-length", b"0")
        length = int(length) if length.isdigit() else 0
        limit, seconds = self.limit, self.seconds
        ask = scope["method"] == "POST" and ASK_ROUTE.fullmatch(scope["path"])
        if ask and (length > limit or not length):
            if not await _signed_in(scope):
                if length > limit:
                    return await refuse(401, "Session expired — please log in again")
            else:
                limit, seconds = ASK_LIMIT, max(seconds, 300)
        if length > limit:
            return await refuse(413, TOO_LARGE)
        # Read it here (at most `limit` bytes are kept), then hand the same messages on.
        messages, total = [], 0

        async def read() -> bool:
            nonlocal total
            while True:
                message = await receive()
                messages.append(message)
                if message["type"] != "http.request":
                    return True
                total += len(message.get("body", b""))
                if total > limit:
                    return False
                if not message.get("more_body", False):
                    return True

        try:
            if limit > self.limit:
                async with _large:
                    fits = await asyncio.wait_for(read(), seconds)
            else:
                fits = await asyncio.wait_for(read(), seconds)
        except TimeoutError:
            return await refuse(408, "The request took too long to arrive.")
        if not fits:
            return await refuse(413, TOO_LARGE)

        async def replay():
            return messages.pop(0) if messages else await receive()

        return await self.app(scope, replay, send)
