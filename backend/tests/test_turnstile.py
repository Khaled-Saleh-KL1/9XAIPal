"""Cloudflare Turnstile on signup and login.

Cloudflare itself is never called: ``turnstile._siteverify`` (the one function
that talks to it) is replaced, except in the tests that exercise it directly
over httpx's MockTransport. The secret used here is Cloudflare's documented
"always passes" test secret, not a real one.
"""

import logging
from unittest.mock import AsyncMock

import httpx
import pytest

from app.main import app
from app.core import turnstile
from app.core.config import settings

# https://developers.cloudflare.com/turnstile/troubleshooting/testing/
DUMMY_SECRET_ALWAYS_PASSES = "1x0000000000000000000000000000000AA"

GOOD = {"success": True, "hostname": "9xaipal.kl1.site", "action": "login"}
SIGNUP_BODY = {"email": "t@example.com", "password": "correct horse battery"}
LOGIN_BODY = {"email": "t@example.com", "password": "correct horse battery"}


@pytest.fixture(autouse=True)
async def _fresh_redis_client():
    import app.core.redis as redis_module
    redis_module._client = None
    r = redis_module.get_redis()
    await r.flushdb()
    yield
    await r.flushdb()
    await r.aclose()
    redis_module._client = None


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def enforced(monkeypatch):
    """Turnstile switched on, Cloudflare replaced by a mock that passes."""
    monkeypatch.setattr(settings, "turnstile_secret_key", DUMMY_SECRET_ALWAYS_PASSES)
    mock = AsyncMock(return_value=dict(GOOD))
    monkeypatch.setattr(turnstile, "_siteverify", mock)
    return mock


async def _make_user(client, monkeypatch):
    """Create the account login tests sign in to (with enforcement off)."""
    monkeypatch.setattr(settings, "turnstile_secret_key", "")
    resp = await client.post("/api/v1/auth/signup", json=SIGNUP_BODY)
    assert resp.status_code == 201
    await client.post("/api/v1/auth/logout")
    client.cookies.clear()


# ── flag off ──────────────────────────────────────────────────────────────


async def test_flag_off_skips_the_check_and_warns_once(client, monkeypatch, caplog):
    monkeypatch.setattr(settings, "turnstile_secret_key", "")
    monkeypatch.setattr(turnstile, "_warned_disabled", False)
    mock = AsyncMock()
    monkeypatch.setattr(turnstile, "_siteverify", mock)
    with caplog.at_level(logging.WARNING):
        r1 = await client.post("/api/v1/auth/signup", json=SIGNUP_BODY)
        r2 = await client.post("/api/v1/auth/login", json=LOGIN_BODY)
    assert r1.status_code == 201
    assert r2.status_code == 200
    mock.assert_not_called()
    warnings = [r for r in caplog.records if "turnstile" in r.getMessage().lower()]
    assert len(warnings) == 1


async def test_public_config_has_no_site_key_when_flag_off(client, monkeypatch):
    monkeypatch.setattr(settings, "turnstile_secret_key", "")
    monkeypatch.setattr(settings, "turnstile_site_key", "0xSITE")
    resp = await client.get("/api/v1/auth/config")
    assert resp.status_code == 200
    assert resp.json() == {"turnstile_site_key": None}


async def test_public_config_serves_site_key_when_enforced(client, monkeypatch):
    monkeypatch.setattr(settings, "turnstile_secret_key", DUMMY_SECRET_ALWAYS_PASSES)
    monkeypatch.setattr(settings, "turnstile_site_key", "0xSITE")
    resp = await client.get("/api/v1/auth/config")
    assert resp.json() == {"turnstile_site_key": "0xSITE"}
    assert DUMMY_SECRET_ALWAYS_PASSES not in resp.text


# ── flag on: signup ───────────────────────────────────────────────────────


async def test_signup_valid_token_passes_and_is_verified_once(client, enforced):
    enforced.return_value = {**GOOD, "action": "signup"}
    resp = await client.post(
        "/api/v1/auth/signup",
        json={**SIGNUP_BODY, "turnstile_token": "tok-123"},
        headers={"X-Real-IP": "203.0.113.9"},
    )
    assert resp.status_code == 201
    enforced.assert_awaited_once()
    sent = enforced.await_args.args[0]
    assert sent["secret"] == DUMMY_SECRET_ALWAYS_PASSES
    assert sent["response"] == "tok-123"
    assert sent["remoteip"] == "203.0.113.9"


async def test_signup_missing_token_is_400_and_never_creates_the_account(client, enforced):
    resp = await client.post("/api/v1/auth/signup", json=SIGNUP_BODY)
    assert resp.status_code == 400
    assert "human check" in resp.json()["detail"].lower()
    enforced.assert_not_called()
    # nothing was created: the same email can still sign up with a real token
    enforced.return_value = {**GOOD, "action": "signup"}
    ok = await client.post("/api/v1/auth/signup", json={**SIGNUP_BODY, "turnstile_token": "t"})
    assert ok.status_code == 201


async def test_signup_invalid_token_is_400(client, enforced):
    enforced.return_value = {"success": False, "error-codes": ["invalid-input-response"]}
    resp = await client.post("/api/v1/auth/signup", json={**SIGNUP_BODY, "turnstile_token": "bad"})
    assert resp.status_code == 400
    assert "human check" in resp.json()["detail"].lower()


async def test_signup_spent_token_is_400(client, enforced):
    enforced.return_value = {"success": False, "error-codes": ["timeout-or-duplicate"]}
    resp = await client.post("/api/v1/auth/signup", json={**SIGNUP_BODY, "turnstile_token": "old"})
    assert resp.status_code == 400


async def test_signup_wrong_hostname_rejected(client, enforced):
    enforced.return_value = {"success": True, "hostname": "evil.example", "action": "signup"}
    resp = await client.post("/api/v1/auth/signup", json={**SIGNUP_BODY, "turnstile_token": "t"})
    assert resp.status_code == 400


async def test_signup_localhost_hostname_is_allowed(client, enforced):
    enforced.return_value = {"success": True, "hostname": "localhost", "action": "signup"}
    resp = await client.post("/api/v1/auth/signup", json={**SIGNUP_BODY, "turnstile_token": "t"})
    assert resp.status_code == 201


async def test_signup_token_minted_for_login_is_rejected(client, enforced):
    enforced.return_value = {"success": True, "hostname": "9xaipal.kl1.site", "action": "login"}
    resp = await client.post("/api/v1/auth/signup", json={**SIGNUP_BODY, "turnstile_token": "t"})
    assert resp.status_code == 400


async def test_signup_fails_closed_when_cloudflare_is_unreachable(client, enforced):
    enforced.side_effect = httpx.ConnectTimeout("down")
    resp = await client.post("/api/v1/auth/signup", json={**SIGNUP_BODY, "turnstile_token": "t"})
    assert resp.status_code == 503
    assert "try again" in resp.json()["detail"].lower()


async def test_signup_fails_closed_on_cloudflare_internal_error(client, enforced):
    enforced.return_value = {"success": False, "error-codes": ["internal-error"]}
    resp = await client.post("/api/v1/auth/signup", json={**SIGNUP_BODY, "turnstile_token": "t"})
    assert resp.status_code == 503


# ── flag on: login ────────────────────────────────────────────────────────


async def test_login_valid_token_passes(client, enforced, monkeypatch):
    await _make_user(client, monkeypatch)
    monkeypatch.setattr(settings, "turnstile_secret_key", DUMMY_SECRET_ALWAYS_PASSES)
    resp = await client.post("/api/v1/auth/login", json={**LOGIN_BODY, "turnstile_token": "t"})
    assert resp.status_code == 200
    assert settings.session_cookie_name in resp.cookies


async def test_login_missing_token_is_400(client, enforced, monkeypatch):
    await _make_user(client, monkeypatch)
    monkeypatch.setattr(settings, "turnstile_secret_key", DUMMY_SECRET_ALWAYS_PASSES)
    resp = await client.post("/api/v1/auth/login", json=LOGIN_BODY)
    assert resp.status_code == 400
    assert "human check" in resp.json()["detail"].lower()


async def test_login_invalid_token_is_400(client, enforced, monkeypatch):
    await _make_user(client, monkeypatch)
    monkeypatch.setattr(settings, "turnstile_secret_key", DUMMY_SECRET_ALWAYS_PASSES)
    enforced.return_value = {"success": False, "error-codes": ["invalid-input-response"]}
    resp = await client.post("/api/v1/auth/login", json={**LOGIN_BODY, "turnstile_token": "bad"})
    assert resp.status_code == 400


async def test_login_fails_open_when_cloudflare_is_unreachable(client, enforced, monkeypatch, caplog):
    await _make_user(client, monkeypatch)
    monkeypatch.setattr(settings, "turnstile_secret_key", DUMMY_SECRET_ALWAYS_PASSES)
    enforced.side_effect = httpx.ConnectError("down")
    with caplog.at_level(logging.WARNING):
        resp = await client.post("/api/v1/auth/login", json={**LOGIN_BODY, "turnstile_token": "t"})
    assert resp.status_code == 200
    assert any("unreachable" in r.getMessage().lower() for r in caplog.records)


async def test_login_open_still_checks_the_password(client, enforced, monkeypatch):
    await _make_user(client, monkeypatch)
    monkeypatch.setattr(settings, "turnstile_secret_key", DUMMY_SECRET_ALWAYS_PASSES)
    enforced.side_effect = httpx.ConnectError("down")
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": LOGIN_BODY["email"], "password": "wrong password", "turnstile_token": "t"},
    )
    assert resp.status_code == 401


async def test_login_open_is_still_rate_limited(client, enforced, monkeypatch):
    """The fail-open path must never be an unlimited password-guessing path."""
    await _make_user(client, monkeypatch)
    monkeypatch.setattr(settings, "turnstile_secret_key", DUMMY_SECRET_ALWAYS_PASSES)
    enforced.side_effect = httpx.ConnectError("down")
    codes = []
    for _ in range(14):
        r = await client.post(
            "/api/v1/auth/login",
            json={"email": LOGIN_BODY["email"], "password": "nope nope", "turnstile_token": "t"},
        )
        codes.append(r.status_code)
    assert 429 in codes


async def test_bad_secret_does_not_lock_login_out(client, enforced, monkeypatch):
    """A wrong or revoked secret is our misconfiguration, not the user's fault."""
    await _make_user(client, monkeypatch)
    monkeypatch.setattr(settings, "turnstile_secret_key", DUMMY_SECRET_ALWAYS_PASSES)
    enforced.return_value = {"success": False, "error-codes": ["invalid-input-secret"]}
    resp = await client.post("/api/v1/auth/login", json={**LOGIN_BODY, "turnstile_token": "t"})
    assert resp.status_code == 200


# ── sessions and logout are untouched ─────────────────────────────────────


async def test_existing_session_and_me_and_logout_need_no_token(client, enforced, monkeypatch):
    await _make_user(client, monkeypatch)
    monkeypatch.setattr(settings, "turnstile_secret_key", "")
    login = await client.post("/api/v1/auth/login", json=LOGIN_BODY)
    assert login.status_code == 200
    monkeypatch.setattr(settings, "turnstile_secret_key", DUMMY_SECRET_ALWAYS_PASSES)
    me = await client.get("/api/v1/auth/me")
    assert me.json()["user"]["email"] == LOGIN_BODY["email"]
    assert (await client.post("/api/v1/auth/logout")).status_code == 204
    enforced.assert_not_called()


# ── the Cloudflare call itself ────────────────────────────────────────────


def _mock_cloudflare(monkeypatch, handler):
    monkeypatch.setattr(turnstile, "_transport", httpx.MockTransport(handler))


async def test_siteverify_posts_form_to_the_documented_url(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = request.content.decode()
        return httpx.Response(200, json={"success": True})

    _mock_cloudflare(monkeypatch, handler)
    out = await turnstile._siteverify({"secret": "s", "response": "r"})
    assert out == {"success": True}
    assert seen["url"] == "https://challenges.cloudflare.com/turnstile/v0/siteverify"
    assert "response=r" in seen["body"]


async def test_siteverify_5xx_counts_as_unreachable(monkeypatch):
    _mock_cloudflare(monkeypatch, lambda request: httpx.Response(502, text="bad gateway"))
    with pytest.raises(httpx.HTTPError):
        await turnstile._siteverify({"secret": "s", "response": "r"})


async def test_the_token_and_secret_are_never_logged(client, enforced, caplog):
    enforced.return_value = {"success": False, "error-codes": ["invalid-input-response"]}
    with caplog.at_level(logging.DEBUG):
        await client.post("/api/v1/auth/signup", json={**SIGNUP_BODY, "turnstile_token": "SECRET-TOKEN-VALUE"})
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "SECRET-TOKEN-VALUE" not in text
    assert DUMMY_SECRET_ALWAYS_PASSES not in text
