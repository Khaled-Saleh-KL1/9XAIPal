"""Rate limits key on the real client address behind nginx, never a spoofed one."""

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from app.api import deps
from app.core.client_ip import client_ip
from app.core.security import RateLimitMiddleware


def _req(peer, **headers):
    return SimpleNamespace(
        client=SimpleNamespace(host=peer) if peer else None,
        headers={k.replace("_", "-").lower(): v for k, v in headers.items()},
    )


def test_direct_peer_is_used_when_not_a_trusted_proxy():
    assert client_ip(_req("203.0.113.9", x_real_ip="198.51.100.1")) == "203.0.113.9"


def test_forwarded_headers_ignored_from_untrusted_peer():
    r = _req("203.0.113.9", x_forwarded_for="1.2.3.4", x_real_ip="5.6.7.8")
    assert client_ip(r) == "203.0.113.9"


@pytest.mark.parametrize("peer", ["127.0.0.1", "::1", "172.18.0.1"])
def test_x_real_ip_used_from_trusted_proxy(peer):
    assert client_ip(_req(peer, x_real_ip="198.51.100.7")) == "198.51.100.7"


def test_xff_rightmost_entry_used_when_no_real_ip():
    r = _req("172.18.0.1", x_forwarded_for="6.6.6.6, 198.51.100.7")
    assert client_ip(r) == "198.51.100.7"  # nginx appends the real peer last


def test_garbage_header_falls_back_to_peer():
    assert client_ip(_req("172.18.0.1", x_real_ip="not-an-ip")) == "172.18.0.1"


def test_no_client_is_unknown():
    assert client_ip(_req(None)) == "unknown"


@pytest.mark.asyncio
async def test_middleware_gives_each_real_client_its_own_bucket():
    app = FastAPI()
    app.add_middleware(RateLimitMiddleware, limit_per_minute=2)

    @app.get("/api/ping")
    async def ping():
        return {"ok": True}

    # Every request reaches the app from the docker gateway, as in production.
    transport = httpx.ASGITransport(app=app, client=("172.18.0.1", 5000))
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        a = {"X-Real-IP": "198.51.100.1"}
        b = {"X-Real-IP": "198.51.100.2"}
        assert (await c.get("/api/ping", headers=a)).status_code == 200
        assert (await c.get("/api/ping", headers=a)).status_code == 200
        assert (await c.get("/api/ping", headers=a)).status_code == 429
        assert (await c.get("/api/ping", headers=b)).status_code == 200


@pytest.mark.asyncio
async def test_auth_limiter_is_per_real_client(monkeypatch):
    counts = {}

    class FakeRedis:
        async def incr(self, key):
            counts[key] = counts.get(key, 0) + 1
            return counts[key]

        async def expire(self, key, s):
            pass

        async def ttl(self, key):
            return 30

    import app.core.redis as redis_mod

    monkeypatch.setattr(redis_mod, "get_redis", lambda: FakeRedis())
    for _ in range(deps._AUTH_RATE_LIMIT):
        await deps.enforce_auth_rate_limit(_req("172.18.0.1", x_real_ip="198.51.100.1"))
    # A different real client is unaffected...
    await deps.enforce_auth_rate_limit(_req("172.18.0.1", x_real_ip="198.51.100.2"))
    # ...the first one is now limited.
    with pytest.raises(Exception) as exc:
        await deps.enforce_auth_rate_limit(_req("172.18.0.1", x_real_ip="198.51.100.1"))
    assert exc.value.status_code == 429


@pytest.mark.asyncio
async def test_auth_limiter_counts_an_ipv6_client_by_its_64_prefix(monkeypatch):
    counts = {}

    class FakeRedis:
        async def incr(self, key):
            counts[key] = counts.get(key, 0) + 1
            return counts[key]

        async def expire(self, key, s):
            pass

        async def ttl(self, key):
            return 30

    import app.core.redis as redis_mod

    monkeypatch.setattr(redis_mod, "get_redis", lambda: FakeRedis())
    for i in range(deps._AUTH_RATE_LIMIT):
        # a different address inside the same /64 each time still shares one bucket
        await deps.enforce_auth_rate_limit(_req("172.18.0.1", x_real_ip=f"2001:db8:1:2::{i + 1}"))
    with pytest.raises(Exception) as exc:
        await deps.enforce_auth_rate_limit(_req("172.18.0.1", x_real_ip="2001:db8:1:2:aaaa::9"))
    assert exc.value.status_code == 429
    # another /64 is unaffected
    await deps.enforce_auth_rate_limit(_req("172.18.0.1", x_real_ip="2001:db8:1:3::1"))


@pytest.mark.asyncio
async def test_auth_limiter_gives_a_key_that_lost_its_expiry_a_new_one(monkeypatch):
    expiries = {}

    class FakeRedis:
        async def incr(self, key):
            return 7   # the key already exists and is over nothing yet, but nobody ever set its expiry

        async def expire(self, key, s):
            expiries[key] = s

        async def ttl(self, key):
            return expiries.get(key, -1)

    import app.core.redis as redis_mod

    monkeypatch.setattr(redis_mod, "get_redis", lambda: FakeRedis())
    await deps.enforce_auth_rate_limit(_req("203.0.113.9"))
    assert list(expiries.values()) == [deps._AUTH_RATE_WINDOW_SECONDS]
