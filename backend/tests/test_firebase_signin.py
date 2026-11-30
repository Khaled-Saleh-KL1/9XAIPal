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
    PROJECT_ID, FakeFirebase, fb, fresh_redis, make_local_user, new_client, records_for, sign_rs256,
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


@pytest.fixture
def enforced(monkeypatch):
    monkeypatch.setattr(settings, "turnstile_secret_key", "1x0000000000000000000000000000000AA")
    mock = AsyncMock(return_value={"success": True, "hostname": "localhost", "action": "signup"})
    monkeypatch.setattr(turnstile, "_siteverify", mock)
    return mock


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
