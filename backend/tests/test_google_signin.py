"""Google sign-in (server-side OIDC code flow) and the identity rules around it.

Google is never called: ``fake_signin.FakeGoogle`` serves the JWKS and the token
endpoint over httpx's MockTransport.
"""

import time
from urllib.parse import urlparse

import pytest
from sqlalchemy import text

from app.core import google_oidc
from app.core.config import settings
from app.database.connection import async_session_factory
from fake_signin import (  # noqa: F401  (fixtures)
    GOOGLE_CLIENT_ID, fb, fresh_redis, goog, make_local_user, new_client, parse_start, records_for, sign_rs256,
    signin_client, visitor_ip, user_row,
)

PW = "correct horse battery"
CALLBACK = "/api/v1/auth/google/callback"


async def start(c):
    r = await c.get("/api/v1/auth/google/start")
    assert r.status_code == 302
    state, nonce, query = parse_start(r.headers["location"])
    return state, nonce, query, r


async def google_login(c, goog, *, email="person@example.com", sub="g-123", verified=True, hd="example.com", **override):
    """`hd` is Google's hosted-domain claim. The default makes example.com an authoritative domain
    (a Workspace domain), so the tests about other rules can link by email; hd=None leaves the claim out."""
    state, nonce, _q, _r = await start(c)
    if hd is not None:
        override["hd"] = hd
    code = goog.grant(nonce=nonce, sub=sub, email=email, verified=verified, **override)
    return await c.get(CALLBACK, params={"code": code, "state": state})


async def me_email(c):
    body = (await c.get("/api/v1/auth/me")).json()
    return body["user"]["email"] if body["user"] else None


async def identities():
    async with async_session_factory() as db:
        return [dict(r) for r in (await db.execute(text("SELECT * FROM identities"))).mappings().all()]


# ── the flow ──────────────────────────────────────────────────────────────


async def test_google_is_off_by_default(signin_client):
    assert (await signin_client.get("/api/v1/auth/google/start")).status_code == 404
    assert (await signin_client.get(CALLBACK, params={"code": "x", "state": "y"})).status_code == 404
    assert (await signin_client.get("/api/v1/auth/config")).json() == {"turnstile_site_key": None}


async def test_config_advertises_google_when_configured(signin_client, goog):
    body = (await signin_client.get("/api/v1/auth/config")).json()
    assert body["signin"]["google"] is True and body["signin"]["mode"] == "local"
    assert body["signin"]["forgot_password"] is False and body["signin"]["microsoft"] is False


async def test_start_redirects_to_google_with_pkce_state_and_nonce(signin_client, goog):
    state, nonce, q, r = await start(signin_client)
    assert urlparse(r.headers["location"]).netloc == "accounts.google.com"
    assert q["client_id"] == GOOGLE_CLIENT_ID and q["response_type"] == "code"
    assert q["redirect_uri"] == "https://pal.example.test/api/v1/auth/google/callback"
    assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) >= 43
    assert len(state) >= 32 and len(nonce) >= 32 and "code_verifier" not in q
    assert "openid" in q["scope"] and "email" in q["scope"]
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/api/v1/auth/google" in cookie


async def test_new_google_user_is_created_without_a_password_and_signed_in(signin_client, goog):
    r = await google_login(signin_client, goog, email="Person@Example.com", name="Pat Person")
    assert r.status_code == 302 and r.headers["location"] == "/"
    assert settings.session_cookie_name in r.headers["set-cookie"]
    assert await me_email(signin_client) == "person@example.com"
    user = await user_row("person@example.com")
    assert user["password_hash"] is None and user["display_name"] == "Pat Person"
    assert [(i["provider"], i["subject"]) for i in await identities()] == [("google", "g-123")]
    # the code verifier really was sent, and the client secret stayed server-side
    assert goog.token_requests[0]["code_verifier"] and goog.token_requests[0]["client_secret"] == "test-google-secret"


async def test_second_sign_in_finds_the_same_user_even_if_the_email_changed(signin_client, goog):
    await google_login(signin_client, goog)
    signin_client.cookies.clear()
    r = await google_login(signin_client, goog, email="renamed@example.com")
    assert r.headers["location"] == "/"
    assert await me_email(signin_client) == "person@example.com"
    async with async_session_factory() as db:
        assert (await db.execute(text("SELECT count(*) FROM users"))).scalar_one() == 1


async def test_the_redirect_target_cannot_be_chosen_by_the_caller(signin_client, goog):
    state, nonce, _q, _r = await start(signin_client)
    code = goog.grant(nonce=nonce)
    r = await signin_client.get(CALLBACK, params={
        "code": code, "state": state, "next": "https://evil.example", "redirect": "//evil.example", "redirect_uri": "https://evil.example"})
    assert r.headers["location"] == "/"
    state, nonce, _q, _r = await start(signin_client)
    r = await signin_client.get(CALLBACK, params={"code": "bad", "state": state, "next": "https://evil.example"})
    assert r.headers["location"].startswith("/#/signin?error=google") and "evil" not in r.headers["location"]


async def test_sign_in_rotates_away_the_old_session(signin_client, goog):
    await make_local_user("person@example.com", PW)
    await signin_client.post("/api/v1/auth/login", json={"email": "person@example.com", "password": PW})
    old = signin_client.cookies.get(settings.session_cookie_name)
    await google_login(signin_client, goog)
    assert signin_client.cookies.get(settings.session_cookie_name) != old
    import app.core.redis as redis_module
    assert await redis_module.get_redis().get(f"session:{old}") is None


# ── refusals ──────────────────────────────────────────────────────────────


async def test_unverified_google_email_is_refused(signin_client, goog):
    r = await google_login(signin_client, goog, verified=False)
    assert r.headers["location"].startswith("/#/signin?error=google")
    assert await user_row("person@example.com") is None and await me_email(signin_client) is None


async def test_a_state_works_once(signin_client, goog):
    state, nonce, _q, _r = await start(signin_client)
    code = goog.grant(nonce=nonce)
    first = await signin_client.get(CALLBACK, params={"code": code, "state": state})
    assert first.headers["location"] == "/"
    signin_client.cookies.clear()
    second = await signin_client.get(CALLBACK, params={"code": goog.grant(nonce=nonce), "state": state})
    assert second.headers["location"].startswith("/#/signin?error=google")
    assert await me_email(signin_client) is None


async def test_a_state_from_another_browser_is_refused(signin_client, goog, new_client):
    state, nonce, _q, _r = await start(signin_client)        # the victim's browser started it
    attacker = new_client()                                  # the attacker carries the callback in another one
    r = await attacker.get(CALLBACK, params={"code": goog.grant(nonce=nonce), "state": state})
    assert r.headers["location"].startswith("/#/signin?error=google")
    assert await me_email(attacker) is None
    await attacker.aclose()


async def test_unknown_state_and_missing_parts_are_refused(signin_client, goog):
    for params in ({"code": "c", "state": "nope"}, {"code": "c"}, {"state": "s"}, {}):
        r = await signin_client.get(CALLBACK, params=params)
        assert r.status_code == 302 and r.headers["location"].startswith("/#/signin?error=google")


async def test_user_cancelling_at_google_gets_a_friendly_landing(signin_client, goog):
    state, _nonce, _q, _r = await start(signin_client)
    r = await signin_client.get(CALLBACK, params={"error": "access_denied", "state": state})
    assert r.headers["location"] == "/#/signin?error=google_cancelled"


@pytest.mark.parametrize("what", ["nonce", "audience", "issuer", "expired", "future_iat", "no_sub"])
async def test_bad_google_id_tokens_are_refused(signin_client, goog, what):
    state, nonce, _q, _r = await start(signin_client)
    now = int(time.time())
    override = {
        "nonce": {},
        "audience": {"aud": "another-client"},
        "issuer": {"iss": "https://evil.example"},
        "expired": {"iat": now - 7200, "exp": now - 3600},
        "future_iat": {"iat": now + 3600},
        "no_sub": {"sub": ""},
    }[what]
    code = goog.grant(nonce="not-the-nonce" if what == "nonce" else nonce, **override)
    r = await signin_client.get(CALLBACK, params={"code": code, "state": state})
    assert r.headers["location"].startswith("/#/signin?error=google")
    assert await user_row("person@example.com") is None and await me_email(signin_client) is None


async def test_a_token_signed_by_another_key_is_refused(signin_client, goog):
    from cryptography.hazmat.primitives.asymmetric import rsa
    published = goog.jwks()
    goog.jwks = lambda: published                                            # Google publishes the old key
    goog.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)   # the token is signed by another
    r = await google_login(signin_client, goog)
    assert r.headers["location"].startswith("/#/signin?error=google")
    assert await me_email(signin_client) is None


async def test_an_hs256_or_none_token_is_refused(signin_client, goog):
    state, nonce, _q, _r = await start(signin_client)
    now = int(time.time())
    claims = {"iss": "https://accounts.google.com", "aud": GOOGLE_CLIENT_ID, "sub": "g", "iat": now, "exp": now + 600,
              "nonce": nonce, "email": "person@example.com", "email_verified": True}
    for alg in ("none", "HS256"):
        goog.codes["c-" + alg] = claims
        token = sign_rs256(goog.key, claims, goog.kid, alg=alg)
        orig = goog.handle

        def handle(request, token=token, orig=orig):
            if request.url.path == "/token":
                import httpx
                return httpx.Response(200, json={"id_token": token})
            return orig(request)

        google_oidc._transport = __import__("httpx").MockTransport(handle)
        s2, n2, _q2, _r2 = await start(signin_client)
        r = await signin_client.get(CALLBACK, params={"code": "c", "state": s2})
        assert r.headers["location"].startswith("/#/signin?error=google")
    assert await user_row("person@example.com") is None


# ── identity rules ────────────────────────────────────────────────────────


async def test_google_link_cancels_the_password_path_and_ends_sessions(signin_client, goog, new_client, caplog):
    import logging
    caplog.set_level(logging.INFO)
    await make_local_user("person@example.com", PW)
    other = new_client()
    assert (await other.post("/api/v1/auth/login", json={"email": "person@example.com", "password": PW})).status_code == 200
    assert await me_email(other) == "person@example.com"

    r = await google_login(signin_client, goog)
    assert r.headers["location"] == "/"
    # the same account (its data is kept), now linked to Google
    assert await me_email(signin_client) == "person@example.com"
    assert [(i["provider"]) for i in await identities()] == ["google"]
    user = await user_row("person@example.com")
    assert user["local_password_disabled"] is True and user["password_hash"]    # flagged off, hash kept
    # whoever knew the old password lost: their session is gone and the password no longer works
    assert await me_email(other) is None
    again = new_client()
    assert (await again.post("/api/v1/auth/login", json={"email": "person@example.com", "password": PW})).status_code == 401
    ours = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("app."))
    assert "google_linked_password_cancelled" in ours and "person@example.com" not in ours
    await other.aclose(); await again.aclose()


async def test_google_link_revokes_a_firebase_password_record_and_it_stays_dead(signin_client, goog, fb, new_client):
    await make_local_user("person@example.com", PW)
    await signin_client.post("/api/v1/auth/login", json={"email": "person@example.com", "password": PW})   # quiet move
    assert len(await records_for("person@example.com")) == 1
    other = new_client()
    await google_login(other, goog)
    [rec] = await records_for("person@example.com")
    assert rec["revoked"] is True
    # The Firebase password (still correct there) can no longer open anything.
    third = new_client()
    assert (await third.post("/api/v1/auth/login", json={"email": "person@example.com", "password": PW})).status_code == 401
    await other.aclose(); await third.aclose()


async def test_attacker_registered_the_victims_email_then_the_victim_uses_google(signin_client, goog, fb, new_client):
    attacker = signin_client
    await attacker.post("/api/v1/auth/register", json={"email": "person@example.com", "display_name": "Mallory"})
    assert len(await records_for("person@example.com")) == 1
    victim = new_client()
    await google_login(victim, goog)
    [rec] = await records_for("person@example.com")
    assert rec["revoked"] is True
    # Even if the attacker's mailbox trick later lets Firebase think a password was chosen, it is dead for us.
    fb.reset_password("person@example.com", "attackers-new-pw")
    assert (await attacker.post("/api/v1/auth/login", json={"email": "person@example.com", "password": "attackers-new-pw"})).status_code == 401
    await victim.aclose()


async def test_a_password_identity_is_never_joined_to_a_user_that_has_google(signin_client, goog, fb):
    await google_login(signin_client, goog)
    signin_client.cookies.clear()
    r = await signin_client.post("/api/v1/auth/register", json={"email": "person@example.com"})
    assert r.status_code == 202
    r = await signin_client.post("/api/v1/auth/forgot", json={"email": "person@example.com"})
    assert r.status_code == 202
    assert await records_for("person@example.com") == [] and fb.mails() == [] and fb.users == {}


async def test_a_record_that_somehow_exists_is_not_usable_by_a_google_user(signin_client, goog, fb):
    await google_login(signin_client, goog)
    user = await user_row("person@example.com")
    uid = fb.add_user("person@example.com", PW)
    async with async_session_factory() as db:
        await db.execute(text(
            "INSERT INTO password_accounts (uid,user_id,email,origin,baseline_ms,seen_ms,proven) VALUES (:u,:i,:e,'migration',0,0,TRUE)"),
            {"u": uid, "i": user["id"], "e": "person@example.com"})
        await db.commit()
    signin_client.cookies.clear()
    assert (await signin_client.post("/api/v1/auth/login", json={"email": "person@example.com", "password": PW})).status_code == 401


async def test_the_hashless_google_user_cannot_use_the_password_path(signin_client, goog):
    await google_login(signin_client, goog)
    signin_client.cookies.clear()
    for pw in ("no-such-account-timing-safety-placeholder", "x", PW):
        r = await signin_client.post("/api/v1/auth/login", json={"email": "person@example.com", "password": pw})
        assert r.status_code == 401
    assert await me_email(signin_client) is None


async def test_a_second_google_account_with_the_same_email_is_not_auto_linked(signin_client, goog):
    await google_login(signin_client, goog, sub="g-111")
    signin_client.cookies.clear()
    r = await google_login(signin_client, goog, sub="g-222")
    assert r.headers["location"].startswith("/#/signin?error=google")
    assert await me_email(signin_client) is None
    assert len(await identities()) == 1


async def test_google_works_alongside_firebase_mode(signin_client, goog, fb):
    cfg = (await signin_client.get("/api/v1/auth/config")).json()["signin"]
    assert cfg == {"mode": "firebase", "forgot_password": True, "google": True, "microsoft": False}
    await google_login(signin_client, goog)
    assert await me_email(signin_client) == "person@example.com"
    assert fb.calls == []      # no Google user is mirrored into Firebase


async def test_start_is_rate_limited_per_address(signin_client, goog):
    codes = [(await signin_client.get("/api/v1/auth/google/start")).status_code for _ in range(6)]
    assert codes[:5] == [302] * 5 and codes[5] == 429


# ── linking by email only when Google is authoritative for the domain ──────


async def _password_still_works(c, email):
    return (await c.post("/api/v1/auth/login", json={"email": email, "password": PW})).status_code


@pytest.mark.parametrize("email", ["victim@gmail.com", "victim@googlemail.com", "Victim@GMAIL.com"])
async def test_a_gmail_identity_may_link_by_email(signin_client, goog, email):
    await make_local_user(email, PW)
    r = await google_login(signin_client, goog, email=email, hd=None)
    assert r.headers["location"] == "/"
    assert [i["provider"] for i in await identities()] == ["google"]


async def test_a_hosted_domain_equal_to_the_email_domain_may_link(signin_client, goog):
    await make_local_user("victim@corp.example", PW)
    r = await google_login(signin_client, goog, email="victim@corp.example", hd="Corp.Example")
    assert r.headers["location"] == "/"
    assert [i["provider"] for i in await identities()] == ["google"]


@pytest.mark.parametrize("hd", [None, "other.example", "", 7])
async def test_a_non_authoritative_identity_is_refused_and_changes_nothing(signin_client, goog, new_client, fb, hd, caplog):
    import logging
    caplog.set_level(logging.INFO)
    await make_local_user("victim@corp.example", PW)
    owner = new_client()
    assert await _password_still_works(owner, "victim@corp.example") == 200      # also the quiet move: a record exists
    assert len(await records_for("victim@corp.example")) == 1
    attacker = new_client()
    r = await google_login(attacker, goog, email="victim@corp.example", hd=hd)
    assert r.headers["location"].startswith("/#/signin?error=google")
    assert await me_email(attacker) is None
    assert await identities() == []
    user = await user_row("victim@corp.example")
    assert user["local_password_disabled"] is False
    [rec] = await records_for("victim@corp.example")
    assert rec["revoked"] is False
    assert await me_email(owner) == "victim@corp.example"                        # their session was not ended
    again = new_client()
    assert await _password_still_works(again, "victim@corp.example") == 200      # and the password still works
    ours = " ".join(x.getMessage() for x in caplog.records if x.name.startswith("app."))
    assert "google_link_refused_not_authoritative" in ours and "victim@corp.example" not in ours
    await owner.aclose(); await attacker.aclose(); await again.aclose()


async def test_an_already_linked_subject_still_signs_in_on_a_non_authoritative_email(signin_client, goog):
    await google_login(signin_client, goog, email="person@corp.example", hd="corp.example")   # linked while authoritative
    signin_client.cookies.clear()
    r = await google_login(signin_client, goog, email="person@corp.example", hd=None)
    assert r.headers["location"] == "/" and await me_email(signin_client) == "person@corp.example"


async def test_a_brand_new_email_still_creates_an_account_without_a_hosted_domain(signin_client, goog):
    r = await google_login(signin_client, goog, email="fresh@corp.example", hd=None)
    assert r.headers["location"] == "/" and await me_email(signin_client) == "fresh@corp.example"


async def test_the_refusal_sends_the_browser_to_a_distinct_friendly_landing(signin_client, goog):
    await make_local_user("victim@corp.example", PW)
    r = await google_login(signin_client, goog, email="victim@corp.example", hd=None)
    assert r.headers["location"] == "/#/signin?error=google_use_password"
