"""A ceiling on request bodies, applied before any route reads them.

FastAPI reads a JSON or form body whole, also on the sign-in routes, so without this one request can fill the server's
memory. The upload routes are left out: app/core/upload_guard.py gives them their own, larger ceiling."""
from starlette.responses import JSONResponse

TOO_LARGE = "This request is too large."


class BodyLimitMiddleware:
    def __init__(self, app, limit: int, exempt: tuple[str, ...] = ()):
        self.app, self.limit, self.exempt = app, limit, frozenset(exempt)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or (scope["method"] == "POST" and scope["path"] in self.exempt):
            return await self.app(scope, receive, send)
        refuse = JSONResponse({"detail": TOO_LARGE}, status_code=413)
        length = dict(scope["headers"]).get(b"content-length", b"0")
        if length.isdigit() and int(length) > self.limit:
            return await refuse(scope, receive, send)
        # Read it here (at most `limit` bytes are kept), then hand the same messages on.
        messages, total, more = [], 0, True
        while more:
            message = await receive()
            messages.append(message)
            if message["type"] != "http.request":
                break
            total += len(message.get("body", b""))
            if total > self.limit:
                return await refuse(scope, receive, send)
            more = message.get("more_body", False)

        async def replay():
            return messages.pop(0) if messages else await receive()

        return await self.app(scope, replay, send)
