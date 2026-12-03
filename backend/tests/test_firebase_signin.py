"""Firebase password sign-in: new accounts, the quiet move, forgot password, the
pre-hijacking stories, the limits and the fall-back switch.

Firebase is never called: ``fake_signin.FakeFirebase`` stands in for it over
httpx's MockTransport. Passwords in this file are throw-away test strings.
"""

import logging
import time
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text

from app.core import turnstile
from app.core.config import settings
from app.database.connection import async_session_factory
from fake_signin import (  # noqa: F401  (fixtures)
    PROJECT_ID, REAL_REQUIRE_HUMAN, FakeFirebase, fb, fresh_redis, make_local_user, new_client, records_for, sign_rs256,
    signin_client, visitor_ip, user_row,
)

PW = "correct horse battery"
NEW_PW = "a brand new passphrase"
CHECK = {"status": "check_email"}


async def register(c, email="newbie@example.com", name="Newbie", **extra):
    return await c.post("/api/v1/auth/register", json={"email": email, "display_name": name, **extra})


async def login(c, email, password):
    return await c.post("/api/v1/auth/login", json={"email": email, "password": password})


async def me_email(c):
    body = (await c.get("/api/v1/auth/me")).json()
    return body["user"]["email"] if body["user"] else None


async def proven_new_account(c, fb, email="newbie@example.com", password=PW):
    """Register, then do what the mailbox owner does: choose a password through the reset link."""
    assert (await register(c, email)).status_code == 202
    fb.reset_password(email, password)


# ── config and mode off ───────────────────────────────────────────────────


async def test_config_with_everything_off_is_exactly_the_old_answer(signin_client):
    r = await signin_client.get("/api/v1/auth/config")
    assert r.status_code == 200 and r.json() == {"turnstile_site_key": None}


async def test_config_advertises_firebase_mode_and_never_microsoft(signin_client, fb):
    body = (await signin_client.get("/api/v1/auth/config")).json()
    assert body["signin"] == {"mode": "firebase", "forgot_password": True, "google": False, "microsoft": False}


async def test_mode_off_switch_with_keys_set_behaves_as_before(signin_client, fb, monkeypatch):
    monkeypatch.setattr(settings, "firebase_auth_mode", "off")
    assert (await signin_client.get("/api/v1/auth/config")).json() == {"turnstile_site_key": None}
    assert (await register(signin_client)).status_code == 404
    assert (await signin_client.post("/api/v1/auth/forgot", json={"email": "a@example.com"})).status_code == 404
    r = await signin_client.post("/api/v1/auth/signup", json={"email": "old@example.com", "password": PW})
    assert r.status_code == 201
    assert fb.calls == []  # not a single Firebase call


async def test_mode_off_login_never_touches_firebase(signin_client, fb, monkeypatch):
    await make_local_user("old@example.com", PW)
    monkeypatch.setattr(settings, "firebase_auth_mode", "off")
    assert (await login(signin_client, "old@example.com", PW)).status_code == 200
    assert fb.calls == []


async def test_a_user_without_a_local_hash_cannot_use_the_password_path_in_either_mode(signin_client, fb, monkeypatch):
    from app.database.repositories import users as user_repo
    async with async_session_factory() as db:
        await user_repo.create_user(db, email="g@example.com", password_hash=None)
        await db.commit()
    # The placeholder the timing-safe dummy hash was made from: a real Argon2 verify of it PASSES.
    trap = "no-such-account-timing-safety-placeholder"
    for mode in ("off", "on"):
        monkeypatch.setattr(settings, "firebase_auth_mode", mode)
        assert (await login(signin_client, "g@example.com", trap)).status_code == 401
        assert (await login(signin_client, "g@example.com", "")).status_code in (401, 422)
        signin_client.cookies.clear()


async def test_a_cancelled_local_password_is_refused_even_with_the_right_password(signin_client):
    await make_local_user("old@example.com", PW)
    async with async_session_factory() as db:
        await db.execute(text("UPDATE users SET local_password_disabled = TRUE"))
        await db.commit()
    assert (await login(signin_client, "old@example.com", PW)).status_code == 401


# ── new accounts ──────────────────────────────────────────────────────────


async def test_register_creates_a_passwordless_account_a_record_and_one_mail(signin_client, fb):
    r = await register(signin_client, "Newbie@Example.com")
    assert r.status_code == 202 and r.json() == CHECK
    user = await user_row("newbie@example.com")
    assert user["password_hash"] is None and user["display_name"] == "Newbie"
    [rec] = await records_for("newbie@example.com")
    assert rec["origin"] == "signup" and rec["proven"] is False and rec["email"] == "newbie@example.com"
    assert fb.mails() == ["newbie@example.com"]
    assert len(fb.users) == 1
    # No session is opened by creating an account.
    assert await me_email(signin_client) is None


async def test_the_random_first_password_is_not_a_password_anyone_can_use(signin_client, fb):
    await register(signin_client)
    for guess in (PW, "password", "Newbie", ""):
        if guess:
            assert (await login(signin_client, "newbie@example.com", guess)).status_code == 401
    assert await me_email(signin_client) is None


async def test_after_the_reset_link_the_password_signs_in_and_is_proven(signin_client, fb):
    await proven_new_account(signin_client, fb)
    r = await login(signin_client, "newbie@example.com", PW)
    assert r.status_code == 200 and r.json()["email"] == "newbie@example.com"
    assert await me_email(signin_client) == "newbie@example.com"
    [rec] = await records_for("newbie@example.com")
    assert rec["proven"] is True
    assert (await login(signin_client, "newbie@example.com", "wrong password")).status_code == 401


async def test_we_never_store_log_or_echo_the_password(signin_client, fb, caplog):
    caplog.set_level(logging.DEBUG)
    await proven_new_account(signin_client, fb, password="s3cret-Passphrase-xyz")
    r = await login(signin_client, "newbie@example.com", "s3cret-Passphrase-xyz")
    assert "s3cret-Passphrase-xyz" not in r.text
    assert "s3cret-Passphrase-xyz" not in " ".join(r.getMessage() for r in caplog.records if not r.name.startswith("sqlalchemy"))
    assert "s3cret-Passphrase-xyz" not in str(r.headers)
    user = await user_row("newbie@example.com")
    assert user["password_hash"] is None
    async with async_session_factory() as db:
        dump = (await db.execute(text("SELECT row_to_json(p)::text FROM password_accounts p"))).scalars().all()
    assert "s3cret-Passphrase-xyz" not in "".join(dump)
    assert fb.users  # the only place the password lives is Firebase


async def test_register_answers_the_same_whether_or_not_the_email_exists(signin_client, fb):
    await make_local_user("old@example.com", PW)
    await register(signin_client, "taken@example.com")
    answers = []
    for email in ("taken@example.com", "old@example.com", "fresh@example.com"):
        r = await register(signin_client, email)
        answers.append((r.status_code, r.json(), sorted(r.headers.items())[:0]))
    assert answers[0] == answers[1] == answers[2] == (202, CHECK, [])


async def clear_cooldown():
    """Pretend the per-mailbox mail cooldown has run out."""
    from app.core.redis import get_redis
    r = get_redis()
    for key in await r.keys("authrl:mail_sent:*"):
        await r.delete(key)


async def test_registering_twice_makes_one_firebase_account_and_resends_the_mail_after_the_cooldown(signin_client, fb):
    await register(signin_client)
    await register(signin_client)                      # inside the cooldown: answered, nothing sent
    assert fb.mails() == ["newbie@example.com"]
    await clear_cooldown()
    await register(signin_client)
    sign_ups = [c for c in fb.calls if c[0] == "accounts:signUp"]
    assert len(sign_ups) == 1
    assert fb.mails() == ["newbie@example.com", "newbie@example.com"]
    assert len(await records_for("newbie@example.com")) == 1


async def test_register_failure_in_firebase_is_invisible_and_a_retry_repairs_it(signin_client, fb):
    fb.fail_next["signUp"] = "OPERATION_NOT_ALLOWED"
    assert (await register(signin_client)).status_code == 202
    assert await records_for("newbie@example.com") == [] and fb.mails() == []
    await clear_cooldown()
    assert (await register(signin_client)).status_code == 202   # the hash-less account is retried, not stuck
    assert len(await records_for("newbie@example.com")) == 1 and fb.mails() == ["newbie@example.com"]


async def test_register_during_a_firebase_outage_still_answers(signin_client, fb):
    fb.unreachable = True
    assert (await register(signin_client)).status_code == 202


# ── quiet move of existing accounts ───────────────────────────────────────


async def test_quiet_move_happy_path(signin_client, fb):
    await make_local_user("alice@example.com", PW)
    r = await login(signin_client, "alice@example.com", PW)
    assert r.status_code == 200
    fire = fb.by_email("alice@example.com")
    assert fire is not None and fire["password"] == PW          # the same password, now at Firebase
    [rec] = await records_for("alice@example.com")
    assert rec["origin"] == "migration" and rec["proven"] is True and rec["uid"] == fire["uid"]
    user = await user_row("alice@example.com")
    assert user["firebase_migrated_at"] is not None
    assert user["password_hash"]                               # kept for rollback
    assert user["local_password_disabled"] is False
    # From now on it is verified through Firebase.
    before = len([c for c in fb.calls if c[0] == "accounts:signInWithPassword"])
    signin_client.cookies.clear()
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 200
    assert len([c for c in fb.calls if c[0] == "accounts:signInWithPassword"]) == before + 1
    signin_client.cookies.clear()
    assert (await login(signin_client, "alice@example.com", "nope nope nope")).status_code == 401


async def test_a_wrong_local_password_never_reaches_firebase(signin_client, fb):
    await make_local_user("alice@example.com", PW)
    assert (await login(signin_client, "alice@example.com", "wrong password")).status_code == 401
    # The only Firebase call is the decoy sign-in for a made-up address; neither the guess nor the real
    # password, nor the real address, is sent anywhere.
    assert [c[0] for c in fb.calls] == ["accounts:signInWithPassword"]
    body = fb.calls[0][1]
    assert "wrong password" not in body and PW not in body and "alice@example.com" not in body


async def test_quiet_move_does_not_adopt_an_account_made_directly_in_firebase(signin_client, fb, caplog):
    await make_local_user("alice@example.com", PW)
    fb.add_user("alice@example.com", "attacker-chosen-pw")      # pre-created by someone calling Firebase directly
    caplog.set_level(logging.INFO)
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 200   # still the old way
    assert await records_for("alice@example.com") == []
    assert (await user_row("alice@example.com"))["firebase_migrated_at"] is None
    ours = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("app."))
    assert "alice@example.com" not in ours
    assert "outside our sign-up" in ours
    # The attacker's password opens nothing.
    signin_client.cookies.clear()
    assert (await login(signin_client, "alice@example.com", "attacker-chosen-pw")).status_code == 401
    assert await me_email(signin_client) is None
    # And the real user keeps getting in, on every later try.
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 200


async def test_weak_password_in_firebase_does_not_block_and_is_retried(signin_client, fb):
    await make_local_user("alice@example.com", PW)
    fb.fail_next["signUp"] = "WEAK_PASSWORD : Password must contain an upper case character"
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 200
    assert await records_for("alice@example.com") == []
    signin_client.cookies.clear()
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 200
    assert len(await records_for("alice@example.com")) == 1     # the retry worked


async def test_firebase_outage_during_the_move_does_not_block_and_is_retried(signin_client, fb):
    await make_local_user("alice@example.com", PW)
    fb.unreachable = True
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 200
    assert await records_for("alice@example.com") == []
    fb.unreachable = False
    signin_client.cookies.clear()
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 200
    assert len(await records_for("alice@example.com")) == 1


async def test_a_failure_after_the_account_was_made_is_still_recorded(signin_client, fb):
    await make_local_user("alice@example.com", PW)
    fb.fail_next["lookup"] = "INTERNAL_ERROR"
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 200
    [rec] = await records_for("alice@example.com")
    assert rec["proven"] is True and rec["origin"] == "migration"
    signin_client.cookies.clear()
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 200


async def test_the_move_is_skipped_for_a_non_ascii_address(signin_client, fb):
    await make_local_user("аlice@example.com", PW)      # first letter is Cyrillic
    assert (await login(signin_client, "аlice@example.com", PW)).status_code == 200
    assert fb.calls == []


async def test_a_migrated_user_gets_a_503_not_a_silent_downgrade_during_an_outage(signin_client, fb):
    await make_local_user("alice@example.com", PW)
    await login(signin_client, "alice@example.com", PW)
    signin_client.cookies.clear()
    fb.unreachable = True
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 503
    assert (await login(signin_client, "alice@example.com", "wrong")).status_code == 503


# ── fall-back switch on -> off ────────────────────────────────────────────


async def test_fallback_lets_migrated_users_in_with_their_old_local_hash(signin_client, fb, monkeypatch):
    await make_local_user("alice@example.com", PW)
    await login(signin_client, "alice@example.com", PW)           # migrated
    signin_client.cookies.clear()
    monkeypatch.setattr(settings, "firebase_auth_mode", "off")
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 200


async def test_fallback_cannot_use_the_old_hash_of_someone_who_changed_their_password(signin_client, fb, monkeypatch):
    await make_local_user("alice@example.com", PW)
    await login(signin_client, "alice@example.com", PW)           # migrated
    fb.reset_password("alice@example.com", NEW_PW)                # they changed it in Firebase
    signin_client.cookies.clear()
    assert (await login(signin_client, "alice@example.com", NEW_PW)).status_code == 200   # change observed
    monkeypatch.setattr(settings, "firebase_auth_mode", "off")
    signin_client.cookies.clear()
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 401       # old hash retired
    assert (await login(signin_client, "alice@example.com", NEW_PW)).status_code == 401   # we never had the new one


async def test_a_password_change_seen_at_sign_in_ends_every_session(signin_client, fb, new_client):
    await proven_new_account(signin_client, fb)
    other = new_client()
    assert (await login(other, "newbie@example.com", PW)).status_code == 200
    assert await me_email(other) == "newbie@example.com"
    fb.reset_password("newbie@example.com", NEW_PW)
    assert (await login(signin_client, "newbie@example.com", NEW_PW)).status_code == 200
    assert await me_email(other) is None                          # the older session is gone
    assert await me_email(signin_client) == "newbie@example.com"  # the new one lives
    await other.aclose()


async def test_sign_in_rotates_the_session(signin_client, fb):
    await proven_new_account(signin_client, fb)
    await login(signin_client, "newbie@example.com", PW)
    first = signin_client.cookies.get(settings.session_cookie_name)
    await login(signin_client, "newbie@example.com", PW)
    second = signin_client.cookies.get(settings.session_cookie_name)
    assert first != second
    import app.core.redis as redis_module
    assert await redis_module.get_redis().get(f"session:{first}") is None


# ── forgot password ───────────────────────────────────────────────────────


async def forgot(c, email):
    return await c.post("/api/v1/auth/forgot", json={"email": email})


async def test_forgot_gives_one_answer_for_migrated_unmigrated_and_unknown(signin_client, fb):
    await make_local_user("migrated@example.com", PW)
    await login(signin_client, "migrated@example.com", PW)
    await make_local_user("legacy@example.com", PW)
    fb.sent.clear()
    answers = []
    for email in ("migrated@example.com", "legacy@example.com", "nobody@example.com"):
        r = await forgot(signin_client, email)
        answers.append((r.status_code, r.json(), r.headers.get("content-length")))
    assert len({tuple(map(str, a)) for a in answers}) == 1
    assert answers[0][:2] == (202, CHECK)
    assert sorted(fb.mails()) == ["legacy@example.com", "migrated@example.com"]   # nothing for the unknown one
    assert await user_row("nobody@example.com") is None                           # and no account was made


async def test_forgot_for_an_unmigrated_user_makes_the_account_with_a_discarded_password(signin_client, fb):
    await make_local_user("legacy@example.com", PW)
    await forgot(signin_client, "legacy@example.com")
    [rec] = await records_for("legacy@example.com")
    assert rec["origin"] == "forgot" and rec["proven"] is False
    created = fb.by_email("legacy@example.com")
    assert created["password"] != PW and len(created["password"]) > 30


async def test_before_the_reset_is_used_the_old_local_password_still_works_and_no_move_happens(signin_client, fb):
    await make_local_user("legacy@example.com", PW)
    await forgot(signin_client, "legacy@example.com")
    assert (await login(signin_client, "legacy@example.com", PW)).status_code == 200
    [rec] = await records_for("legacy@example.com")
    assert rec["proven"] is False and rec["origin"] == "forgot"


async def test_after_the_reset_they_sign_in_through_firebase_and_the_local_hash_is_retired(signin_client, fb):
    await make_local_user("legacy@example.com", PW)
    await forgot(signin_client, "legacy@example.com")
    fb.reset_password("legacy@example.com", NEW_PW)
    assert (await login(signin_client, "legacy@example.com", NEW_PW)).status_code == 200
    signin_client.cookies.clear()
    assert (await login(signin_client, "legacy@example.com", PW)).status_code == 401   # the old password is gone
    assert (await user_row("legacy@example.com"))["local_password_disabled"] is True
    assert (await login(signin_client, "legacy@example.com", NEW_PW)).status_code == 200


async def test_forgot_during_an_outage_still_answers_generically(signin_client, fb):
    await make_local_user("legacy@example.com", PW)
    fb.unreachable = True
    r = await forgot(signin_client, "legacy@example.com")
    assert (r.status_code, r.json()) == (202, CHECK)


async def test_forgot_does_not_adopt_an_account_made_directly_in_firebase(signin_client, fb):
    await make_local_user("legacy@example.com", PW)
    fb.add_user("legacy@example.com", "attacker-chosen-pw")
    await forgot(signin_client, "legacy@example.com")
    assert await records_for("legacy@example.com") == [] and fb.mails() == []


# ── pre-hijacking stories ─────────────────────────────────────────────────


async def test_attacker_precreates_in_firebase_then_the_victim_registers(signin_client, fb):
    fb.add_user("victim@example.com", "attacker-chosen-pw")
    assert (await register(signin_client, "victim@example.com")).status_code == 202
    assert await user_row("victim@example.com") is None and fb.mails() == []
    # The attacker's password gets them nowhere, and nothing was recorded.
    assert (await login(signin_client, "victim@example.com", "attacker-chosen-pw")).status_code == 401


async def test_attacker_precreates_in_firebase_for_a_hashless_account_that_exists(signin_client, fb):
    await register(signin_client, "victim@example.com")          # our account, record unproven
    [rec] = await records_for("victim@example.com")
    # The attacker has no way to know the random password; guessing fails and the record stays unproven.
    assert (await login(signin_client, "victim@example.com", "attacker-chosen-pw")).status_code == 401
    assert (await records_for("victim@example.com"))[0]["proven"] is False


async def test_attacker_signs_up_with_the_victims_email_and_the_victim_then_chooses_a_password(signin_client, fb, new_client):
    attacker = signin_client
    await register(attacker, "victim@example.com", name="Totally Legit")
    assert (await login(attacker, "victim@example.com", PW)).status_code == 401
    # The reset mail only ever goes to the victim's mailbox; the victim uses it.
    fb.reset_password("victim@example.com", NEW_PW)
    victim = new_client()
    assert (await login(victim, "victim@example.com", NEW_PW)).status_code == 200
    assert (await login(attacker, "victim@example.com", PW)).status_code == 401
    await victim.aclose()


async def test_email_switched_after_proof_is_refused_and_ends_sessions(signin_client, fb, new_client):
    await proven_new_account(signin_client, fb)
    other = new_client()
    assert (await login(other, "newbie@example.com", PW)).status_code == 200
    fb.change_email("newbie@example.com", "someone.else@example.com")
    assert (await login(signin_client, "newbie@example.com", PW)).status_code == 401   # Firebase no longer knows the old address
    # even if Firebase still accepted the old address, the token/lookup address is not the recorded one:
    fb.change_email("someone.else@example.com", "newbie@example.com")
    uid = fb.by_email("newbie@example.com")["uid"]
    fb.mutate = lambda c: {**c, "email": "someone.else@example.com"}
    assert (await login(signin_client, "newbie@example.com", PW)).status_code == 401
    assert await me_email(other) is None                                   # doubt ended the sessions
    fb.mutate = None
    fb.users[uid]["email"] = "newbie@example.com"
    await other.aclose()


async def test_lookup_address_switched_after_proof_is_refused(signin_client, fb):
    await proven_new_account(signin_client, fb)
    real = fb.handle

    def switched(request):
        response = real(request)
        if request.url.path.endswith("accounts:lookup"):
            import json, httpx
            body = json.loads(response.content)
            body["users"][0]["email"] = "someone.else@example.com"
            return httpx.Response(200, json=body)
        return response

    from app.core import firebase
    import httpx
    firebase._transport = httpx.MockTransport(switched)
    assert (await login(signin_client, "newbie@example.com", PW)).status_code == 401


async def test_account_created_outside_our_routes_is_never_trusted(signin_client, fb):
    await make_local_user("alice@example.com", PW)
    fb.add_user("alice@example.com", "attacker-chosen-pw")
    fb.reset_password("alice@example.com", "attacker-chosen-pw")   # "proven" in Firebase's eyes, but we never recorded it
    assert (await login(signin_client, "alice@example.com", "attacker-chosen-pw")).status_code == 401
    assert await me_email(signin_client) is None


async def test_a_token_for_a_different_uid_is_refused(signin_client, fb):
    await proven_new_account(signin_client, fb)
    other_uid = fb.add_user("newbie@example.net", PW)
    fb.mutate = lambda c: {**c, "sub": other_uid}
    assert (await login(signin_client, "newbie@example.com", PW)).status_code == 401


async def test_look_alike_unicode_addresses_are_refused_everywhere(signin_client, fb):
    lookalike = "newbіe@example.com"          # the second i is Cyrillic
    r = await register(signin_client, lookalike)
    assert r.status_code == 422
    assert await user_row(lookalike) is None and fb.calls == []
    r = await forgot(signin_client, lookalike)
    assert (r.status_code, r.json()) == (202, CHECK) and fb.calls == []
    await proven_new_account(signin_client, fb)
    assert (await login(signin_client, lookalike, PW)).status_code == 401


async def test_a_token_carrying_a_look_alike_address_is_refused(signin_client, fb):
    await proven_new_account(signin_client, fb)
    fb.mutate = lambda c: {**c, "email": "newbіe@example.com"}
    assert (await login(signin_client, "newbie@example.com", PW)).status_code == 401


@pytest.mark.parametrize("what", ["audience", "issuer", "expired", "foreign_key", "no_auth_time", "stale_auth_time"])
async def test_bad_id_tokens_are_refused(signin_client, fb, what):
    await proven_new_account(signin_client, fb)
    now = int(time.time())
    if what == "foreign_key":
        from cryptography.hazmat.primitives.asymmetric import rsa
        published = fb.cert_pem()                  # what Google publishes stays the old key
        fb.cert_pem = lambda: published
        fb.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)   # tokens are signed by another one
    elif what == "audience":
        fb.mutate = lambda c: {**c, "aud": "someone-elses-project"}
    elif what == "issuer":
        fb.mutate = lambda c: {**c, "iss": "https://securetoken.google.com/someone-elses-project"}
    elif what == "expired":
        fb.mutate = lambda c: {**c, "iat": now - 7200, "exp": now - 3600}
    elif what == "no_auth_time":
        fb.mutate = lambda c: {k: v for k, v in c.items() if k != "auth_time"}
    elif what == "stale_auth_time":
        fb.mutate = lambda c: {**c, "auth_time": now - 86400}
    assert (await login(signin_client, "newbie@example.com", PW)).status_code == 401
    assert await me_email(signin_client) is None


# ── limits and Turnstile ──────────────────────────────────────────────────


async def test_register_and_forgot_are_never_answered_with_a_per_email_429(signin_client, fb):
    # A third party who knows only an email must not be able to use up the owner's chance to ask.
    for _ in range(4):
        assert (await register(signin_client, "spam@example.com")).status_code == 202
    assert fb.mails() == ["spam@example.com"]          # one mail went out, the rest were quietly skipped
    for _ in range(4):
        assert (await forgot(signin_client, "other@example.com")).status_code == 202   # unknown email: same answer


async def test_login_is_limited_per_address_and_email(signin_client, fb):
    await proven_new_account(signin_client, fb)
    codes = [(await login(signin_client, "newbie@example.com", "wrong password")).status_code for _ in range(9)]
    assert codes[:8] == [401] * 8 and codes[8] == 429
    assert (await login(signin_client, "newbie@example.com", PW)).status_code == 429   # even the right one waits


async def test_the_per_address_limit_still_applies_in_firebase_mode(signin_client, fb):
    codes = [(await register(signin_client, f"p{i}@example.com")).status_code for i in range(11)]
    assert codes[:10] == [202] * 10 and codes[10] == 429


def enforce_turnstile(monkeypatch, action="signup"):
    monkeypatch.setattr(settings, "turnstile_secret_key", "1x0000000000000000000000000000000AA")
    monkeypatch.setattr(turnstile, "require_human", REAL_REQUIRE_HUMAN)
    mock = AsyncMock(return_value={"success": True, "hostname": "localhost", "action": action})
    monkeypatch.setattr(turnstile, "_siteverify", mock)
    return mock


@pytest.fixture
def enforced(monkeypatch):
    return enforce_turnstile(monkeypatch)


async def test_turnstile_is_still_required_on_every_firebase_route(signin_client, fb, enforced):
    assert (await register(signin_client)).status_code == 400
    assert (await signin_client.post("/api/v1/auth/forgot", json={"email": "a@example.com"})).status_code == 400
    assert (await login(signin_client, "a@example.com", PW)).status_code == 400
    assert fb.calls == []


async def test_register_and_forgot_fail_closed_when_cloudflare_is_down(signin_client, fb, enforced):
    import httpx
    enforced.side_effect = httpx.ConnectError("down")
    assert (await register(signin_client, turnstile_token="t")).status_code == 503
    assert (await signin_client.post("/api/v1/auth/forgot", json={"email": "a@example.com", "turnstile_token": "t"})).status_code == 503


async def test_turnstile_passes_with_the_right_action(signin_client, fb, enforced):
    enforced.return_value = {"success": True, "hostname": "localhost", "action": "signup"}
    assert (await register(signin_client, turnstile_token="t")).status_code == 202
    enforced.return_value = {"success": True, "hostname": "localhost", "action": "forgot"}
    r = await signin_client.post("/api/v1/auth/forgot", json={"email": "a@example.com", "turnstile_token": "t"})
    assert r.status_code == 202
    enforced.return_value = {"success": True, "hostname": "localhost", "action": "signup"}
    r = await signin_client.post("/api/v1/auth/forgot", json={"email": "a@example.com", "turnstile_token": "t"})
    assert r.status_code == 400   # a signup token cannot be replayed on forgot


async def test_the_old_signup_route_is_closed_in_firebase_mode(signin_client, fb):
    r = await signin_client.post("/api/v1/auth/signup", json={"email": "x@example.com", "password": PW})
    assert r.status_code == 400
    assert await user_row("x@example.com") is None and fb.calls == []


# ── hardening round: throttle oracle, refusal under outage ───────────────────


async def test_firebase_throttle_looks_the_same_for_a_real_and_an_unknown_email(signin_client, fb):
    await proven_new_account(signin_client, fb)
    answers = []
    for email in ("newbie@example.com", "ghost@example.com"):
        fb.fail_next["signInWithPassword"] = "TOO_MANY_ATTEMPTS_TRY_LATER"
        r = await login(signin_client, email, "wrong password")
        answers.append((r.status_code, r.text, sorted(k for k in r.headers if k not in ("date",))))
    # The decoy for the unknown email also consumes a fail_next entry only if it is hit first; the
    # point is that neither answer is a 429 and both are the generic 401.
    assert answers[0][0] == 401 and answers[1][0] == 401
    assert answers[0] == answers[1]


async def test_a_refusal_for_a_record_with_a_drifted_email_meets_an_outage_like_every_other_refusal(signin_client, fb):
    await proven_new_account(signin_client, fb)
    async with async_session_factory() as db:
        await db.execute(text("UPDATE users SET email='moved@example.com'"))
        await db.commit()
    fb.unreachable = True
    assert (await login(signin_client, "moved@example.com", PW)).status_code == 503
    assert (await login(signin_client, "ghost@example.com", PW)).status_code == 503


# ── hardening round: mail claim, per-mailbox caps, scoped budgets ────────────


def _ip(n: int) -> dict:
    return {"X-Real-IP": f"10.77.{n // 250}.{n % 250 + 1}"}


async def test_concurrent_requests_for_one_mailbox_send_exactly_one_mail(signin_client, fb):
    import asyncio
    await make_local_user("legacy@example.com", PW)
    answers = await asyncio.gather(*[
        signin_client.post("/api/v1/auth/forgot", json={"email": "legacy@example.com"}, headers=_ip(i)) for i in range(20)
    ])
    assert {(r.status_code, r.text) for r in answers} == {(202, '{"status":"check_email"}')}
    assert fb.mails() == ["legacy@example.com"]


async def test_a_failed_send_leaves_no_claim_so_the_owner_can_retry_at_once(signin_client, fb):
    await make_local_user("legacy@example.com", PW)
    fb.fail_next["sendOobCode"] = "OPERATION_NOT_ALLOWED"
    assert (await forgot(signin_client, "legacy@example.com")).status_code == 202
    assert fb.mails() == []
    from app.core.redis import get_redis
    assert await get_redis().keys("authrl:mail_sent:*") == []
    assert (await forgot(signin_client, "legacy@example.com")).status_code == 202   # no clear_cooldown needed
    assert fb.mails() == ["legacy@example.com"]


async def test_a_request_for_an_unknown_mailbox_leaves_nothing_behind(signin_client, fb):
    from app.core.redis import get_redis
    await forgot(signin_client, "ghost@example.com")
    assert await get_redis().keys("authrl:mail_*") == []


async def test_a_tagged_variant_does_not_block_the_real_mailbox(signin_client, fb):
    await make_local_user("v@example.com", PW)
    await make_local_user("v+1@example.com", PW)      # a different account with its own Firebase user
    await forgot(signin_client, "v+1@example.com")
    await forgot(signin_client, "v@example.com")
    assert sorted(fb.mails()) == ["v+1@example.com", "v@example.com"]


async def test_dotted_gmail_variants_do_not_block_each_other(signin_client, fb):
    await make_local_user("a.b@gmail.com", PW)
    await make_local_user("ab@gmail.com", PW)
    await forgot(signin_client, "a.b@gmail.com")
    await forgot(signin_client, "ab@gmail.com")
    assert sorted(fb.mails()) == ["a.b@gmail.com", "ab@gmail.com"]


async def test_the_fourth_request_in_an_hour_is_skipped_silently_with_the_same_answer(signin_client, fb):
    await make_local_user("legacy@example.com", PW)
    bodies = []
    for _ in range(5):
        await clear_cooldown()                       # the 2-minute claim has run out each time; the hourly cap has not
        r = await forgot(signin_client, "legacy@example.com")
        bodies.append((r.status_code, r.text))
    assert len(set(bodies)) == 1 and bodies[0][0] == 202
    assert fb.mails() == ["legacy@example.com"] * 3


async def test_the_hourly_cap_is_shared_by_all_senders_for_one_address(signin_client, fb):
    """3 an hour per exact address whoever asks: the mails go to the address's own mailbox, so the owner holds them."""
    await make_local_user("victim@example.com", PW)
    for i in range(5):
        await clear_cooldown()                          # each sender waits out the short claim
        r = await signin_client.post("/api/v1/auth/forgot", json={"email": "victim@example.com"}, headers=_ip(i))
        assert r.status_code == 202
    assert fb.mails() == ["victim@example.com"] * 3     # three different senders reached 3; the fourth and fifth were silenced


async def test_the_daily_cap_is_ten_per_sender_and_address_not_shared_between_senders(signin_client, fb, monkeypatch):
    from app.api import deps
    from app.core import auth_limits
    monkeypatch.setattr(deps, "_AUTH_RATE_LIMIT", 100)                   # the shared 10-a-minute limit must not answer first
    monkeypatch.setitem(auth_limits.LIMITS, "forgot_ip", (100, 3600))    # nor the 10-an-hour limit on /forgot per sender
    monkeypatch.setattr(auth_limits, "ADDRESS_HOURLY", (100, 3600))      # only the per-pair daily cap may decide here
    monkeypatch.setattr(auth_limits, "MAIL_IP_BUDGET", (100, 3600))
    monkeypatch.setattr(auth_limits, "MAIL_PREFIX_BUDGET", (100, 3600))
    await make_local_user("victim@example.com", PW)
    for _ in range(12):
        await clear_cooldown()
        r = await signin_client.post("/api/v1/auth/forgot", json={"email": "victim@example.com"}, headers=_ip(1))
        assert r.status_code == 202
    assert len(fb.mails()) == 10                         # one sender is stopped at 10 a day
    await clear_cooldown()
    other = await signin_client.post("/api/v1/auth/forgot", json={"email": "victim@example.com"}, headers=_ip(2))
    assert other.status_code == 202 and len(fb.mails()) == 11   # a different sender still gets a mail for the same address


async def test_the_per_address_daily_backstop_only_stops_a_distributed_flood(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "MAILBOX_DAILY_BACKSTOP", (3, 86400))
    monkeypatch.setattr(auth_limits, "ADDRESS_HOURLY", (100, 3600))      # only the backstop may stop it
    await make_local_user("victim@example.com", PW)
    for i in range(6):
        await clear_cooldown()
        await signin_client.post("/api/v1/auth/forgot", json={"email": "victim@example.com"}, headers=_ip(i))
    assert len(fb.mails()) == 3


async def test_tagged_variants_of_one_mailbox_never_use_up_the_real_addresss_mail(signin_client, fb):
    await make_local_user("v@example.com", PW)
    for i in range(6):
        await make_local_user(f"v+{i}@example.com", PW)
    for i in range(6):
        await signin_client.post("/api/v1/auth/forgot", json={"email": f"v+{i}@example.com"}, headers=_ip(i))
    r = await signin_client.post("/api/v1/auth/forgot", json={"email": "v@example.com"}, headers=_ip(50))
    assert r.status_code == 202 and "v@example.com" in fb.mails() and len(fb.mails()) == 7


async def test_registering_a_variant_of_a_mailbox_with_an_established_account_makes_nothing(signin_client, fb):
    await make_local_user("owner@gmail.com", PW)
    for variant in ("owner+x@gmail.com", "o.wner@gmail.com", "owner@googlemail.com"):
        r = await register(signin_client, variant)
        assert r.status_code == 202 and r.json() == CHECK
        assert await user_row(variant) is None
    assert fb.mails() == []


async def test_an_unfinished_shell_does_not_keep_the_owner_from_signing_up(signin_client, fb):
    assert (await register(signin_client, "victim+a@gmail.com")).status_code == 202   # an attacker's shell
    assert await user_row("victim+a@gmail.com") is not None
    await clear_cooldown()
    r = await signin_client.post("/api/v1/auth/register", json={"email": "victim@gmail.com", "display_name": "V"}, headers=_ip(9))
    assert r.status_code == 202 and "victim@gmail.com" in fb.mails()
    assert await user_row("victim@gmail.com") is not None


async def test_new_variants_of_one_mailbox_are_capped_silently_but_the_plain_address_is_not(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "CANONICAL_HOURLY", (2, 3600))
    answers = [(await signin_client.post("/api/v1/auth/register", json={"email": f"farm+{i}@example.com", "display_name": "F"},
                                         headers=_ip(i))) for i in range(4)]
    assert {(r.status_code, r.text) for r in answers} == {(202, answers[0].text)}
    assert sorted(fb.mails()) == ["farm+0@example.com", "farm+1@example.com"]
    assert await user_row("farm+3@example.com") is None
    r = await signin_client.post("/api/v1/auth/register", json={"email": "farm@example.com", "display_name": "F"}, headers=_ip(9))
    assert r.status_code == 202 and "farm@example.com" in fb.mails()


async def test_the_canonical_daily_cap_applies_to_variants_too(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "CANONICAL_HOURLY", (100, 3600))
    monkeypatch.setattr(auth_limits, "CANONICAL_DAILY", (2, 86400))
    for i in range(4):
        await signin_client.post("/api/v1/auth/register", json={"email": f"h{'.' * (i % 2)}x+{i}@gmail.com", "display_name": "F"}, headers=_ip(20 + i))
    assert len(fb.mails()) == 2


async def test_the_exact_address_of_an_existing_account_is_exempt_from_the_canonical_cap(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "CANONICAL_HOURLY", (1, 3600))
    monkeypatch.setattr(auth_limits, "CANONICAL_DAILY", (1, 86400))
    for i in range(3):                                # variants with no account of their own use the allowance up
        await signin_client.post("/api/v1/auth/register", json={"email": f"farm+n{i}@example.com", "display_name": "F"}, headers=_ip(i))
    assert fb.mails() == ["farm+n0@example.com"]
    assert await auth_limits.claim_mail("farm+n9@example.com", "10.77.0.99", variant_cap=True) is False      # the cap is spent
    assert await auth_limits.claim_mail("farm+acct@example.com", "10.77.0.98") is True   # an existing account's exact address is exempt
    await auth_limits.release_mail("farm+acct@example.com", "10.77.0.98")
    from app.core.redis import get_redis
    assert await get_redis().get(f"authrl:mail_canon_hour:{auth_limits._digest('10.77.0.0/24|farm@example.com')}") == "1"   # and it never counted


async def test_variants_can_never_use_up_the_real_owners_allowance(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "CANONICAL_HOURLY", (1, 3600))
    await make_local_user("owner@example.com", PW)
    for i in range(5):
        await signin_client.post("/api/v1/auth/register", json={"email": f"owner+{i}@example.com", "display_name": "F"}, headers=_ip(i))
    assert fb.mails() == []                           # a variant of an established mailbox: nothing created, nothing sent
    await forgot(signin_client, "owner@example.com")
    assert fb.mails() == ["owner@example.com"]


async def test_a_variant_with_no_established_account_at_its_mailbox_registers_and_is_mailed_again(signin_client, fb):
    """+tag and dotted addresses can be real addresses: nothing is silent unless the plain mailbox is established."""
    assert (await register(signin_client, "shell+a@example.com")).status_code == 202
    assert fb.mails() == ["shell+a@example.com"]       # the first request makes the shell and sends its one mail
    await clear_cooldown()
    answers = [await register(signin_client, "shell+a@example.com")]          # a repeat for an unproven shell at that exact address
    await clear_cooldown()
    answers.append(await forgot(signin_client, "shell+a@example.com"))
    answers.append(await register(signin_client, "shell+b@example.com"))
    assert [(r.status_code, r.json()) for r in answers] == [(202, CHECK)] * 3
    assert fb.mails() == ["shell+a@example.com"] * 3 + ["shell+b@example.com"]


async def test_the_exact_variant_is_still_held_to_the_normal_per_address_limits(signin_client, fb):
    assert (await register(signin_client, "shell+a@example.com")).status_code == 202
    for _ in range(6):
        await clear_cooldown()
        await forgot(signin_client, "shell+a@example.com")
    assert fb.mails() == ["shell+a@example.com"] * 3   # 3 an hour from one sender, as for any address


async def test_an_unproven_variant_shell_is_silent_once_its_plain_mailbox_has_an_established_account(signin_client, fb):
    assert (await register(signin_client, "late+a@example.com")).status_code == 202   # a shell made while the mailbox was free
    await make_local_user("late@example.com", PW)                                    # then the owner's real account appears
    before = len(fb.mails())
    await clear_cooldown()
    answers = [await register(signin_client, "late+a@example.com"), await forgot(signin_client, "late+a@example.com")]
    assert [(r.status_code, r.json()) for r in answers] == [(202, CHECK)] * 2
    assert len(fb.mails()) == before


async def test_a_plain_shell_is_still_mailed_again_after_the_cooldown(signin_client, fb):
    await register(signin_client, "plain@example.com")
    await clear_cooldown()
    await forgot(signin_client, "plain@example.com")
    assert fb.mails() == ["plain@example.com"] * 2


async def test_a_variant_account_with_a_proven_password_still_gets_its_reset_mail(signin_client, fb):
    await proven_new_account(signin_client, fb, "tagged+me@example.com")
    assert (await login(signin_client, "tagged+me@example.com", PW)).status_code == 200     # the first sign-in proves the password
    await clear_cooldown()
    await forgot(signin_client, "tagged+me@example.com")
    assert fb.mails() == ["tagged+me@example.com"] * 2


async def test_a_failed_sign_up_gives_the_creation_counts_back(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    from app.core.redis import get_redis
    monkeypatch.setattr(auth_limits, "CANONICAL_HOURLY", (1, 3600))
    fb.fail_next["signUp"] = "OPERATION_NOT_ALLOWED"
    await register(signin_client, "farm+0@example.com")
    assert await user_row("farm+0@example.com") is None
    assert await get_redis().keys("authrl:mail_*") == []
    await clear_cooldown()
    await register(signin_client, "farm+0@example.com")
    assert fb.mails() == ["farm+0@example.com"]


async def test_the_source_prefix_has_its_own_higher_budget(fresh_redis, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "MAIL_IP_BUDGET", (100, 3600))
    monkeypatch.setattr(auth_limits, "MAIL_PREFIX_BUDGET", (3, 3600))
    got = [await auth_limits.claim_mail(f"p{i}@example.com", f"203.0.113.{i + 1}") for i in range(5)]
    assert got == [True, True, True, False, False]       # many addresses in one /24 share the prefix budget
    assert await auth_limits.claim_mail("q@example.com", "203.0.114.1") is True    # another /24 is untouched
    await auth_limits.release_mail("p0@example.com", "203.0.113.1")
    assert await auth_limits.claim_mail("late@example.com", "203.0.113.77") is True   # a released unit is usable again


def test_source_prefix_is_a_24_for_ipv4_and_a_48_for_ipv6():
    from app.core.auth_limits import source_prefix
    assert source_prefix("203.0.113.5") == source_prefix("203.0.113.250") == "203.0.113.0/24"
    assert source_prefix("203.0.114.5") != source_prefix("203.0.113.5")
    assert source_prefix("2001:db8:1:2::1") == source_prefix("2001:db8:1:ffff:1::9") == "2001:db8:1::/48"
    assert source_prefix("2001:db8:2::1") != source_prefix("2001:db8:1::1")
    assert source_prefix("::ffff:203.0.113.5") == "203.0.113.0/24"
    assert source_prefix("unknown") == "unknown"


async def test_the_prefix_budget_is_not_used_for_an_unknown_address(fresh_redis, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "MAIL_PREFIX_BUDGET", (1, 3600))
    assert await auth_limits.claim_mail("a@example.com", "") is True
    assert await auth_limits.claim_mail("b@example.com", "") is True


async def test_the_mail_budget_is_per_address_so_one_abuser_cannot_use_it_up_for_everyone(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "MAIL_IP_BUDGET", (2, 3600))
    for name in "abcd":
        await make_local_user(f"{name}@example.com", PW)
    for name in "abc":
        assert (await signin_client.post("/api/v1/auth/forgot", json={"email": f"{name}@example.com"}, headers=_ip(1))).status_code == 202
    assert sorted(fb.mails()) == ["a@example.com", "b@example.com"]      # the third from the same address was skipped
    r = await signin_client.post("/api/v1/auth/forgot", json={"email": "d@example.com"}, headers=_ip(2))
    assert r.status_code == 202 and "d@example.com" in fb.mails()         # somebody else still gets their mail


async def test_a_failed_send_does_not_spend_the_address_budget(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "MAIL_IP_BUDGET", (1, 3600))
    await make_local_user("a@example.com", PW)
    await make_local_user("b@example.com", PW)
    fb.fail_next["sendOobCode"] = "OPERATION_NOT_ALLOWED"
    await signin_client.post("/api/v1/auth/forgot", json={"email": "a@example.com"}, headers=_ip(1))
    await signin_client.post("/api/v1/auth/forgot", json={"email": "b@example.com"}, headers=_ip(1))
    assert fb.mails() == ["b@example.com"]


async def test_the_global_mail_ceiling_is_alert_only_and_never_refuses_anybody(signin_client, fb, monkeypatch, caplog):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "MAIL_GLOBAL_ALERT", (2, 3600))
    for name in "abcd":
        await make_local_user(f"{name}@example.com", PW)
    for i, name in enumerate("abcd"):
        r = await signin_client.post("/api/v1/auth/forgot", json={"email": f"{name}@example.com"}, headers=_ip(i))
        assert r.status_code == 202
    assert len(fb.mails()) == 4                               # every owner got a mail
    assert sum(1 for r in caplog.records if r.levelno >= logging.ERROR and "alert ceiling" in r.getMessage()) == 1   # one line per 5 minutes


async def test_a_skipped_mail_gives_back_the_global_and_source_counts(signin_client, fb):
    from app.core.redis import get_redis
    await make_local_user("legacy@example.com", PW)
    fb.fail_next["sendOobCode"] = "OPERATION_NOT_ALLOWED"
    await forgot(signin_client, "legacy@example.com")
    assert await get_redis().keys("authrl:mail_*") == []


async def test_the_new_account_global_count_is_alert_only(signin_client, fb, monkeypatch, caplog):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "NEW_ACCOUNT_GLOBAL_ALERT", (2, 3600))
    for i in range(4):
        r = await signin_client.post("/api/v1/auth/register", json={"email": f"s{i}@example.com", "display_name": "S"}, headers=_ip(i))
        assert r.status_code == 202
    assert len(fb.mails()) == 4 and await user_row("s3@example.com") is not None
    assert sum(1 for r in caplog.records if r.levelno >= logging.ERROR and "sign-up" in r.getMessage() and "alert" in r.getMessage()) == 1


async def test_the_source_budget_is_reserved_atomically_so_a_burst_cannot_overshoot_it(fresh_redis, monkeypatch):
    import asyncio
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "MAIL_IP_BUDGET", (3, 3600))
    results = await asyncio.gather(*[auth_limits.claim_mail(f"u{i}@example.com", "10.1.1.1") for i in range(12)])
    assert sum(results) == 3
    await auth_limits.release_mail("u0@example.com", "10.1.1.1") if results[0] else None
    assert await auth_limits.claim_mail("late@example.com", "10.1.1.1") is True      # a released unit is usable again


def test_ipv6_sources_are_grouped_by_their_64():
    from app.core.auth_limits import source_key
    assert source_key("2001:db8:1:2:aaaa::1") == source_key("2001:db8:1:2:bbbb:cccc::9") == "2001:db8:1:2::/64"
    assert source_key("2001:db8:1:3::1") != source_key("2001:db8:1:2::1")
    assert source_key("::ffff:203.0.113.5") == "203.0.113.5" and source_key("203.0.113.5") == "203.0.113.5"
    assert source_key("unknown") == "unknown"


async def test_every_per_address_limit_counts_an_ipv6_64_as_one_sender(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setitem(auth_limits.LIMITS, "forgot_ip", (2, 3600))
    codes = []
    for i in range(4):
        r = await signin_client.post("/api/v1/auth/forgot", json={"email": "a@example.com"}, headers={"X-Real-IP": f"2001:db8:5:6:{i:x}::1"})
        codes.append(r.status_code)
    assert codes == [202, 202, 429, 429]
    other = await signin_client.post("/api/v1/auth/forgot", json={"email": "a@example.com"}, headers={"X-Real-IP": "2001:db8:5:7::1"})
    assert other.status_code == 202


async def test_the_mail_budget_follows_the_64_too(fresh_redis, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "MAIL_IP_BUDGET", (1, 3600))
    assert await auth_limits.claim_mail("a@example.com", "2001:db8:9:9::1") is True
    assert await auth_limits.claim_mail("b@example.com", "2001:db8:9:9:ffff::2") is False


# ── hardening round: a per-email counter never refuses correct credentials ──


async def login_from(c, n, email, password, **extra):
    return await c.post("/api/v1/auth/login", json={"email": email, "password": password, **extra}, headers=_ip(n))


async def test_wrong_guesses_for_one_email_never_lock_out_the_right_password(signin_client, fb):
    await proven_new_account(signin_client, fb)
    codes = [(await login_from(signin_client, i, "newbie@example.com", "wrong password")).status_code for i in range(20)]
    assert codes == [401] * 20                       # from 20 addresses: never a 429
    r = await login_from(signin_client, 99, "newbie@example.com", PW)
    assert r.status_code == 200 and r.json()["email"] == "newbie@example.com"


async def test_a_success_clears_the_failure_count(signin_client, fb):
    from app.core import auth_limits
    await proven_new_account(signin_client, fb)
    for i in range(3):
        await login_from(signin_client, i, "newbie@example.com", "wrong password")
    assert await auth_limits.peek("login_fail_email", "newbie@example.com") == 3
    assert (await login_from(signin_client, 50, "newbie@example.com", PW)).status_code == 200
    assert await auth_limits.peek("login_fail_email", "newbie@example.com") == 0


async def test_a_successful_login_is_never_counted_as_a_failure(signin_client, fb):
    from app.core import auth_limits
    await proven_new_account(signin_client, fb)
    assert (await login_from(signin_client, 1, "newbie@example.com", PW)).status_code == 200
    assert await auth_limits.peek("login_fail_email", "newbie@example.com") == 0


async def test_past_the_threshold_a_fresh_human_check_is_required_but_a_solved_one_gets_in(signin_client, fb, monkeypatch):
    await proven_new_account(signin_client, fb)
    enforced = enforce_turnstile(monkeypatch, "login")
    for i in range(20):
        r = await login_from(signin_client, i, "newbie@example.com", "wrong password", turnstile_token="t")
        assert r.status_code == 401
    r = await login_from(signin_client, 99, "newbie@example.com", PW)
    assert r.status_code == 400                      # no token: the human check, not a 429
    r = await login_from(signin_client, 99, "newbie@example.com", PW, turnstile_token="t")
    assert r.status_code == 200


async def test_past_the_threshold_the_human_check_fails_closed_below_it_fails_open(signin_client, fb, monkeypatch):
    import httpx
    from app.core import auth_limits
    await proven_new_account(signin_client, fb)
    enforced = enforce_turnstile(monkeypatch, "login")
    enforced.side_effect = httpx.ConnectError("down")
    assert (await login_from(signin_client, 1, "newbie@example.com", PW, turnstile_token="t")).status_code == 200  # open: honest user in
    enforced.side_effect = None
    for i in range(auth_limits.LOGIN_STRICT_AFTER):
        await login_from(signin_client, 10 + i, "newbie@example.com", "wrong password", turnstile_token="t")
    enforced.side_effect = httpx.ConnectError("down")
    r = await login_from(signin_client, 40, "newbie@example.com", PW, turnstile_token="t")
    assert r.status_code == 503


async def test_unknown_and_known_emails_are_treated_identically_past_the_threshold(signin_client, fb, monkeypatch):
    import httpx
    from app.core import auth_limits
    await proven_new_account(signin_client, fb)
    enforced = enforce_turnstile(monkeypatch, "login")
    for email in ("newbie@example.com", "ghost@example.com"):
        for i in range(auth_limits.LOGIN_STRICT_AFTER):
            r = await login_from(signin_client, hash(email) % 5000 + i, email, "wrong password", turnstile_token="t")
            assert r.status_code == 401
    enforced.side_effect = httpx.ConnectError("down")
    answers = []
    for n, email in enumerate(("newbie@example.com", "ghost@example.com")):
        r = await login_from(signin_client, 7000 + n, email, "wrong password", turnstile_token="t")
        answers.append((r.status_code, r.text))
    assert answers[0] == answers[1] and answers[0][0] == 503


async def test_past_the_threshold_each_try_is_slowed_but_never_refused(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "LOGIN_SLOW_STEP", 0.2)
    await proven_new_account(signin_client, fb)
    for i in range(auth_limits.LOGIN_STRICT_AFTER):
        await login_from(signin_client, i, "newbie@example.com", "wrong password")
    started = time.monotonic()
    r = await login_from(signin_client, 90, "newbie@example.com", PW)
    assert r.status_code == 200 and time.monotonic() - started >= 0.2


async def test_one_address_that_keeps_failing_is_limited_on_its_own(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "LOGIN_FAIL_IP", (3, 900))
    codes = [(await login_from(signin_client, 1, f"user{i}@example.com", "nope nope nope")).status_code for i in range(5)]
    assert codes == [401, 401, 401, 429, 429]
    assert (await login_from(signin_client, 2, "user0@example.com", "nope nope nope")).status_code == 401   # other addresses are untouched


async def test_an_unknown_source_address_is_never_counted_or_refused(signin_client, fb, monkeypatch):
    """When the proxy setup breaks, every user shares "unknown": the per-address limits must not lock them all out."""
    from app.api.v1.endpoints import auth as auth_endpoint
    from app.core import auth_limits
    monkeypatch.setattr(auth_endpoint, "client_ip", lambda request: "unknown")
    monkeypatch.setattr(auth_limits, "LOGIN_FAIL_IP", (2, 900))
    monkeypatch.setitem(auth_limits.LIMITS, "login_ip_email", (2, 300))
    await proven_new_account(signin_client, fb)
    codes = [(await login(signin_client, "newbie@example.com", "wrong password")).status_code for _ in range(5)]
    assert codes == [401] * 5
    assert (await login(signin_client, "newbie@example.com", PW)).status_code == 200


async def test_the_failure_count_is_taken_up_front_so_a_burst_cannot_slip_under_the_threshold(signin_client, fb):
    import asyncio
    from app.core import auth_limits
    await proven_new_account(signin_client, fb)
    answers = await asyncio.gather(*[login_from(signin_client, i, "newbie@example.com", "wrong password") for i in range(10)])
    assert [r.status_code for r in answers] == [401] * 10
    assert await auth_limits.peek("login_fail_email", "newbie@example.com") == 10


async def test_firebase_mode_stays_off_without_turnstile_and_password_sign_in_is_the_old_local_check(signin_client, fb, monkeypatch):
    # Ruling: Firebase mode REQUIRES Turnstile. There is no "no human check, so lock the account" branch.
    from app.core import auth_limits
    monkeypatch.setattr(settings, "turnstile_secret_key", "")
    assert settings.firebase_configured and not settings.firebase_enabled
    assert "signin" not in (await signin_client.get("/api/v1/auth/config")).json()
    assert (await register(signin_client)).status_code == 404
    await make_local_user("legacy@example.com", PW)
    for i in range(40):
        assert (await login_from(signin_client, i, "legacy@example.com", "wrong password")).status_code == 401
    assert (await login_from(signin_client, 99, "legacy@example.com", PW)).status_code == 200   # never a 429 on the account
    assert fb.calls == []
    assert await auth_limits.peek("login_fail_email", "legacy@example.com") == 0


def test_there_is_no_per_account_lock_constant_any_more():
    from app.core import auth_limits
    assert not hasattr(auth_limits, "LOGIN_LOCK_AFTER")


def test_startup_warns_once_when_firebase_is_set_but_turnstile_is_not(monkeypatch, caplog):
    from app.core import lifecycle
    monkeypatch.setattr(settings, "firebase_api_key", "k")
    monkeypatch.setattr(settings, "firebase_project_id", "p")
    monkeypatch.setattr(settings, "firebase_auth_mode", "on")
    monkeypatch.setattr(settings, "turnstile_secret_key", "")
    with caplog.at_level(logging.WARNING):
        lifecycle.warn_about_signin_settings()
    hits = [r for r in caplog.records if "Firebase sign-in is OFF" in r.getMessage() and "TURNSTILE" in r.getMessage()]
    assert len(hits) == 1
    caplog.clear()
    monkeypatch.setattr(settings, "turnstile_secret_key", "x")
    with caplog.at_level(logging.WARNING):
        lifecycle.warn_about_signin_settings()
    assert not [r for r in caplog.records if "Firebase sign-in is OFF" in r.getMessage()]


async def test_with_a_human_check_configured_the_account_is_never_locked_out_of_the_right_password(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    await proven_new_account(signin_client, fb)
    enforce_turnstile(monkeypatch, "login")
    for i in range(40):
        assert (await login_from(signin_client, i, "newbie@example.com", "wrong password", turnstile_token="t")).status_code == 401
    assert (await login_from(signin_client, 999, "newbie@example.com", PW, turnstile_token="t")).status_code == 200
    assert await auth_limits.peek("login_fail_email", "newbie@example.com") == 0


async def test_a_refusal_before_the_password_is_checked_does_not_count_as_a_guess(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    await proven_new_account(signin_client, fb)
    enforce_turnstile(monkeypatch, "login")
    for i in range(5):
        assert (await login_from(signin_client, i, "newbie@example.com", "wrong password")).status_code == 400   # no token
    assert await auth_limits.peek("login_fail_email", "newbie@example.com") == 0


async def test_the_canonical_cap_is_per_source_prefix_so_one_sender_cannot_spend_anothers_allowance(fresh_redis, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "CANONICAL_HOURLY", (2, 3600))
    monkeypatch.setattr(auth_limits, "CANONICAL_DAILY", (10, 86400))
    mine = [await auth_limits.claim_mail(f"farm+{i}@example.com", f"198.51.100.{i + 1}", variant_cap=True) for i in range(4)]
    assert mine == [True, True, False, False]          # one /24 spends its own two
    other = await auth_limits.claim_mail("farm+9@example.com", "203.0.113.5", variant_cap=True)
    assert other is True                               # a different prefix still has its allowance for the same mailbox


async def test_an_unproven_variant_shell_counts_against_the_variant_cap_on_forgot_and_repeat_register(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "CANONICAL_HOURLY", (2, 3600))
    assert (await register(signin_client, "cap+a@example.com")).status_code == 202        # makes the shell, mail 1
    for call in (forgot, register):                                                         # mail 2, then the cap is spent
        await clear_cooldown()
        assert (await call(signin_client, "cap+a@example.com")).status_code == 202
    await clear_cooldown()
    answers = [await forgot(signin_client, "cap+a@example.com"), await register(signin_client, "cap+a@example.com")]
    assert [(r.status_code, r.json()) for r in answers] == [(202, CHECK)] * 2
    assert fb.mails() == ["cap+a@example.com"] * 2        # silent: no third mail


async def test_the_canonical_wide_cap_stops_a_spread_out_sender_but_not_the_plain_or_an_established_address(fresh_redis, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "CANONICAL_HOURLY", (100, 3600))
    monkeypatch.setattr(auth_limits, "CANONICAL_DAILY", (100, 86400))
    monkeypatch.setattr(auth_limits, "CANONICAL_ALL_HOURLY", (3, 3600))
    monkeypatch.setattr(auth_limits, "CANONICAL_ALL_DAILY", (100, 86400))
    got = [await auth_limits.claim_mail(f"spread+{i}@example.com", f"198.51.{i}.1", variant_cap=True) for i in range(5)]
    assert got == [True, True, True, False, False]         # every sender in a different prefix, one shared mailbox ceiling
    assert await auth_limits.claim_mail("spread@example.com", "192.0.2.1") is True          # the plain address is not subject to it
    assert await auth_limits.claim_mail("spread+acct@example.com", "192.0.2.2") is True     # nor an established variant (no variant_cap)


async def test_the_canonical_wide_daily_cap_and_its_defaults(fresh_redis, monkeypatch):
    from app.core import auth_limits
    assert auth_limits.CANONICAL_ALL_HOURLY == (15, 3600) and auth_limits.CANONICAL_ALL_DAILY == (40, 86400)
    monkeypatch.setattr(auth_limits, "CANONICAL_HOURLY", (100, 3600))
    monkeypatch.setattr(auth_limits, "CANONICAL_DAILY", (100, 86400))
    monkeypatch.setattr(auth_limits, "CANONICAL_ALL_DAILY", (2, 86400))
    got = [await auth_limits.claim_mail(f"d+{i}@example.com", f"198.51.{i}.1", variant_cap=True) for i in range(4)]
    assert got == [True, True, False, False]


async def test_a_refused_variant_mail_gives_the_canonical_wide_count_back(fresh_redis, monkeypatch):
    from app.core import auth_limits
    from app.core.redis import get_redis
    assert await auth_limits.claim_mail("r+1@example.com", "198.51.100.1", variant_cap=True) is True
    await auth_limits.release_mail("r+1@example.com", "198.51.100.1", variant_cap=True)
    assert await get_redis().keys("authrl:mail_canon_all*") == []


async def test_an_established_variant_account_is_never_held_by_either_variant_layer(signin_client, fb, monkeypatch):
    from app.core import auth_limits
    monkeypatch.setattr(auth_limits, "CANONICAL_HOURLY", (0, 3600))
    monkeypatch.setattr(auth_limits, "CANONICAL_ALL_HOURLY", (0, 3600))
    await make_local_user("est+me@example.com", PW)
    await forgot(signin_client, "est+me@example.com")
    assert fb.mails() == ["est+me@example.com"]


async def test_the_plain_address_is_mailed_when_only_a_variant_of_it_is_established(signin_client, fb):
    await make_local_user("solo+tag@example.com", PW)           # an established tagged address, nothing at the plain one
    r = await register(signin_client, "solo@example.com")
    assert r.status_code == 202 and r.json() == CHECK
    assert await user_row("solo@example.com") is not None
    assert fb.mails() == ["solo@example.com"]


async def test_a_plain_gmail_address_is_mailed_when_only_a_dotted_variant_is_established(signin_client, fb):
    await make_local_user("o.wner@gmail.com", PW)
    r = await register(signin_client, "owner@gmail.com")
    assert r.status_code == 202 and r.json() == CHECK
    assert await user_row("owner@gmail.com") is not None
    assert fb.mails() == ["owner@gmail.com"]
