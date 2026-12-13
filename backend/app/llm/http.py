"""Connection reuse for async model requests made by the API."""

import asyncio
from contextlib import asynccontextmanager
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import AsyncIterator

import httpx


_clients: dict[asyncio.AbstractEventLoop, httpx.AsyncClient] = {}


@asynccontextmanager
async def model_http_pool() -> AsyncIterator[None]:
    loop = asyncio.get_running_loop()
    # Provider credentials are sent in request headers. Ignore Set-Cookie so
    # a shared connection can serve different keys without sharing a session.
    cookies = CookieJar(policy=DefaultCookiePolicy(allowed_domains=()))
    limits = httpx.Limits(max_connections=None, max_keepalive_connections=20, keepalive_expiry=30)
    async with httpx.AsyncClient(cookies=cookies, limits=limits) as client:
        _clients[loop] = client
        try:
            yield
        finally:
            del _clients[loop]


@asynccontextmanager
async def model_http_client() -> AsyncIterator[httpx.AsyncClient]:
    client = _clients.get(asyncio.get_running_loop())
    if client is not None:
        yield client
    else:
        # Standalone scripts and tests may run outside the API lifespan.
        async with httpx.AsyncClient() as client:
            yield client
