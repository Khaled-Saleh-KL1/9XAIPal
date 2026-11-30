"""Tests for the second review of the Firebase and Google sign-in work: recovery from half-made
accounts, mail cooldowns instead of quotas, the grace for an old password while a reset is pending,
equal answers and timing for refused sign-ins, throttling, session generations, the Google-link
races, the settings that must never stop startup, and the migration on a database with real rows.
Passwords here are throw-away test strings."""

import asyncio
import logging
import time

import pytest
from fastapi import BackgroundTasks
from sqlalchemy import text

from app.core import auth_limits, firebase
from app.core.auth import create_session, end_user_sessions, get_session_user_id
from app.core.config import Settings, settings
from app.database.connection import async_session_factory
from app.database.repositories import signin as signin_repo
from app.services import signin as signin_service
from fake_signin import (  # noqa: F401  (fixtures)
    FakeFirebase, fb, fresh_redis, goog, make_local_user, new_client, records_for, signin_client, user_row, visitor_ip,
)
from test_firebase_signin import NEW_PW, PW, clear_cooldown, forgot, login, me_email, proven_new_account, register
from test_google_signin import google_login, identities


# ── 1. a Firebase account we made always gets a record ───────────────────


async def test_register_records_the_account_even_if_the_lookup_fails_after_sign_up(signin_client, fb):
    fb.fail_next["lookup"] = "INTERNAL_ERROR"
    assert (await register(signin_client)).status_code == 202
    [rec] = await records_for("newbie@example.com")
    assert rec["proven"] is False and rec["origin"] == "signup"
    assert fb.mails() == ["newbie@example.com"]
    # and the owner can still finish: the reset is accepted because the record's baseline is older
    fb.reset_password("newbie@example.com", PW)
    assert (await login(signin_client, "newbie@example.com", PW)).status_code == 200


async def test_forgot_records_the_account_even_if_the_lookup_fails_after_sign_up(signin_client, fb):
    await make_local_user("legacy@example.com", PW)
    fb.fail_next["lookup"] = "INTERNAL_ERROR"
    await forgot(signin_client, "legacy@example.com")
    assert len(await records_for("legacy@example.com")) == 1
    await clear_cooldown()
    await forgot(signin_client, "legacy@example.com")           # a retry resends instead of hitting EMAIL_EXISTS
    assert fb.mails() == ["legacy@example.com", "legacy@example.com"]


async def test_a_database_failure_after_sign_up_is_logged_loudly_and_leaves_no_empty_shell(signin_client, fb, monkeypatch, caplog):
    async def boom(*a, **k):
        raise RuntimeError("db went away")
    monkeypatch.setattr(signin_repo, "insert_record", boom)
    caplog.set_level(logging.ERROR)
    assert (await register(signin_client)).status_code == 202
    assert any("NOT recorded" in r.getMessage() for r in caplog.records)
    assert "newbie@example.com" not in " ".join(r.getMessage() for r in caplog.records)
    assert await user_row("newbie@example.com") is None and fb.mails() == []


async def test_the_move_adopts_an_account_that_holds_the_password_just_proved(signin_client, fb, monkeypatch):
    await make_local_user("alice@example.com", PW)
    real = signin_repo.insert_record

    async def boom(*a, **k):
        raise RuntimeError("db went away")
    monkeypatch.setattr(signin_repo, "insert_record", boom)
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 200   # the account was made, the record was not
    assert fb.by_email("alice@example.com") is not None and await records_for("alice@example.com") == []
    monkeypatch.setattr(signin_repo, "insert_record", real)
    signin_client.cookies.clear()
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 200   # EMAIL_EXISTS, accepts the password: adopted
    [rec] = await records_for("alice@example.com")
    assert rec["origin"] == "migration" and rec["proven"] is True and rec["uid"] == fb.by_email("alice@example.com")["uid"]


async def test_the_move_never_adopts_an_account_with_another_password(signin_client, fb):
    await make_local_user("alice@example.com", PW)
    fb.add_user("alice@example.com", "attacker-chosen-pw")
    assert (await login(signin_client, "alice@example.com", PW)).status_code == 200
    assert await records_for("alice@example.com") == []


async def test_the_move_runs_after_the_response_in_its_own_session(signin_client, fb):
    await make_local_user("alice@example.com", PW)
    background = BackgroundTasks()
    async with async_session_factory() as db:
        user = await signin_service.password_login(db, "alice@example.com", PW, background)
    assert user is not None and fb.calls == [] and await records_for("alice@example.com") == []   # nothing yet
    await background()
    assert len(await records_for("alice@example.com")) == 1


# ── 2 and 9. mail: cooldown, never a quota ───────────────────────────────


async def test_a_second_request_for_the_same_mailbox_is_skipped_not_refused(signin_client, fb, new_client):
    await make_local_user("victim@example.com", PW)
    attacker = new_client()
    for _ in range(5):
        assert (await forgot(attacker, "victim@example.com")).status_code == 202
    assert (await forgot(signin_client, "victim@example.com")).status_code == 202    # the owner is never locked out
    assert fb.mails() == ["victim@example.com"]                                         # and already holds a valid mail
    await attacker.aclose()


async def test_plus_tags_and_gmail_dots_are_each_their_own_address_but_cannot_be_farmed(signin_client, fb):
    assert auth_limits.canonical_mailbox("Vic.Tim+a@googlemail.com") == "victim@gmail.com"
    assert auth_limits.canonical_mailbox("a.b+x@corp.example") == "a.b@corp.example"
    await register(signin_client, "victim@gmail.com")
    await clear_cooldown()
    await register(signin_client, "vic.tim+1@gmail.com")       # the plain address is only a shell: it does not hold the mailbox
    assert sorted(fb.mails()) == ["vic.tim+1@gmail.com", "victim@gmail.com"]
    await make_local_user("held@gmail.com", PW)
    await register(signin_client, "he.ld+1@gmail.com")          # an established account holds the mailbox: nothing is made
    assert await user_row("he.ld+1@gmail.com") is None


async def test_the_global_hourly_mail_ceiling_only_raises_an_alert(signin_client, fb, monkeypatch):
    monkeypatch.setattr(auth_limits, "MAIL_GLOBAL_ALERT", (2, 3600))
    codes = [(await register(signin_client, f"p{i}@example.com")).status_code for i in range(4)]
    assert codes == [202] * 4 and len(fb.mails()) == 4


async def test_the_claim_is_taken_back_by_a_mail_that_did_not_go_out(signin_client, fb, fresh_redis):
    fb.fail_next["signUp"] = "OPERATION_NOT_ALLOWED"
    await register(signin_client)
    assert await fresh_redis.keys("authrl:mail_*") == []
    assert await auth_limits.claim_mail("newbie@example.com", "10.0.0.1") is True
    assert await auth_limits.claim_mail("newbie@example.com", "10.0.0.2") is False       # the short claim holds
    await auth_limits.release_mail("newbie@example.com", "10.0.0.1")
    assert await auth_limits.claim_mail("newbie@example.com", "10.0.0.2") is True


async def test_the_counters_always_have_an_expiry(signin_client, fresh_redis):
    await auth_limits.begin_login_attempt("someone@example.com")
    [key] = await fresh_redis.keys("authrl:login_fail_email:*")
    assert 0 < await fresh_redis.ttl(key) <= 900
    await auth_limits.claim_mail("someone@example.com", "10.0.0.1")
    keys = await fresh_redis.keys("authrl:mail_*")
    assert keys
    for k in keys:
        assert 0 < await fresh_redis.ttl(k) <= 86400
    await auth_limits.hit("forgot_ip", "10.0.0.1")
    [key] = await fresh_redis.keys("authrl:forgot_ip:*")
    assert 0 < await fresh_redis.ttl(key) <= 3600


# ── 3 and 12. a pending reset does not keep an old password alive for long ─


async def age_record(email, minutes):
    async with async_session_factory() as db:
        await db.execute(text(
            "UPDATE password_accounts SET created_at = NOW() - make_interval(mins => :m) "
            "WHERE user_id = (SELECT id FROM users WHERE LOWER(email)=LOWER(:e))"), {"m": minutes, "e": email})
        await db.commit()


async def test_the_old_password_works_only_briefly_after_a_reset_mail(signin_client, fb):
    await make_local_user("legacy@example.com", PW)
    await forgot(signin_client, "legacy@example.com")
    assert (await login(signin_client, "legacy@example.com", PW)).status_code == 200      # inside the grace
    await age_record("legacy@example.com", 20)
    signin_client.cookies.clear()
    assert (await login(signin_client, "legacy@example.com", PW)).status_code == 401      # a Firebase sign-in is required now
    await clear_cooldown()
    await forgot(signin_client, "legacy@example.com")                                      # asking again resends the mail
    assert fb.mails()[-1] == "legacy@example.com"
    fb.reset_password("legacy@example.com", NEW_PW)
    assert (await login(signin_client, "legacy@example.com", NEW_PW)).status_code == 200


async def test_inside_the_grace_the_usual_login_makes_no_firebase_call(signin_client, fb):
    await make_local_user("legacy@example.com", PW)
    await forgot(signin_client, "legacy@example.com")
    fb.calls.clear()
    assert (await login(signin_client, "legacy@example.com", PW)).status_code == 200
    assert fb.calls == []


# ── 4 and 7. refused sign-ins look and feel alike ────────────────────────


async def test_refused_sign_ins_take_the_same_time_whatever_the_account(signin_client, fb, monkeypatch):
    monkeypatch.setattr(signin_service, "FAIL_FLOOR_SECONDS", 0.4)
    await proven_new_account(signin_client, fb)                 # an account with a Firebase password
    await make_local_user("legacy@example.com", PW)
    timings = {}
    for label, email in (("none", "nobody@example.com"), ("firebase", "newbie@example.com"), ("legacy", "legacy@example.com")):
        t = time.monotonic()
        r = await login(signin_client, email, "wrong password")
        timings[label] = time.monotonic() - t
        assert r.status_code == 401 and r.json() == {"detail": "Invalid email or password"}
    assert min(timings.values()) >= 0.4
    assert max(timings.values()) - min(timings.values()) < 0.3


async def test_during_an_outage_every_refusal_is_the_same_503(signin_client, fb):
    await proven_new_account(signin_client, fb)
    await make_local_user("legacy@example.com", PW)
    fb.unreachable = True
    for email in ("nobody@example.com", "newbie@example.com", "legacy@example.com"):
        r = await login(signin_client, email, "wrong password")
        assert r.status_code == 503, email


async def test_a_google_only_user_is_refused_like_any_other_unknown_account(signin_client, fb, goog, new_client):
    other = new_client()
    await google_login(other, goog)
    r = await login(signin_client, "person@example.com", "wrong password")
    assert r.status_code == 401 and [c[0] for c in fb.calls] == ["accounts:signInWithPassword"]
    await other.aclose()


# ── 5 and 8. throttling ──────────────────────────────────────────────────


async def test_firebase_throttling_is_answered_like_a_bad_password(signin_client, fb):
    await proven_new_account(signin_client, fb)
    signin_client.cookies.clear()
    fb.fail_next["signInWithPassword"] = "TOO_MANY_ATTEMPTS_TRY_LATER"
    r = await login(signin_client, "newbie@example.com", PW)
    assert r.status_code == 401 and r.json()["detail"] == "Invalid email or password"


async def test_one_account_guessed_at_from_many_addresses_is_never_refused_by_a_per_email_429(signin_client, fb):
    await proven_new_account(signin_client, fb)
    codes = []
    for i in range(12):
        r = await signin_client.post("/api/v1/auth/login", json={"email": "newbie@example.com", "password": "nope nope"},
                                     headers={"X-Real-IP": f"10.77.0.{i + 1}"})
        codes.append(r.status_code)
    assert codes == [401] * 12
    r = await signin_client.post("/api/v1/auth/login", json={"email": "newbie@example.com", "password": PW},
                                 headers={"X-Real-IP": "10.77.9.9"})
    assert r.status_code == 200


# ── 6 and 11. sessions end by generation ─────────────────────────────────


async def test_ending_sessions_is_one_counter_move_and_needs_no_scan(signin_client, fresh_redis, monkeypatch):
    user = await make_local_user("alice@example.com", PW)
    token = await create_session(user["id"])
    other = await create_session(user["id"])
    third = await make_local_user("bob@example.com", PW)
    bob = await create_session(third["id"])

    async def no_scan(*a, **k):
        raise AssertionError("scanned the keyspace")
        yield
    monkeypatch.setattr(fresh_redis, "scan_iter", no_scan, raising=False)
    await end_user_sessions(user["id"])
    assert await get_session_user_id(token) is None and await get_session_user_id(other) is None
    assert await get_session_user_id(bob) == third["id"]
    assert await get_session_user_id(await create_session(user["id"])) == user["id"]   # new sessions are fine


async def test_a_session_made_before_the_counter_existed_stays_valid_until_ended(signin_client, fresh_redis):
    import json
    user = await make_local_user("alice@example.com", PW)
    await fresh_redis.set("session:legacytoken", json.dumps({"user_id": str(user["id"]), "created_at": "x"}), ex=600)
    assert await get_session_user_id("legacytoken") == user["id"]
    await end_user_sessions(user["id"])
    assert await get_session_user_id("legacytoken") is None


async def test_a_google_link_that_lands_during_a_password_login_kills_that_login_too(signin_client, fb, goog, new_client, monkeypatch):
    """The attacker's password check passes, then the victim's Google link commits and ends sessions, then the
    attacker's session would be created: it must come out dead."""
    await make_local_user("person@example.com", PW)
    real = signin_repo.get_active_record
    linked = new_client()

    async def link_in_the_middle(db, user_id):
        out = await real(db, user_id)
        if not getattr(link_in_the_middle, "done", False):
            link_in_the_middle.done = True
            await google_login(linked, goog)
        return out
    monkeypatch.setattr(signin_repo, "get_active_record", link_in_the_middle)
    r = await login(signin_client, "person@example.com", PW)
    assert r.status_code == 200                      # it passed the checks before the link
    assert await me_email(signin_client) is None     # but the session it got is already dead
    await linked.aclose()


# ── 10. Google link and password record cannot both be written ───────────


async def test_a_password_record_waits_for_a_google_link_and_is_then_refused(signin_client, fb, fresh_redis):
    user = await make_local_user("person@example.com", PW)
    async with async_session_factory() as linking:
        await signin_repo.lock_user(linking, user["id"])
        async def writer():
            async with async_session_factory() as db:
                stored = await signin_repo.insert_record(db, uid="fb-x", user_id=user["id"], email="person@example.com",
                                                         origin="forgot", baseline_ms=1, proven=False)
                await db.commit()
                return stored
        task = asyncio.create_task(writer())
        await asyncio.sleep(0.4)
        assert not task.done()                        # blocked behind the lock
        await signin_repo.add_identity(linking, user["id"], "google", "g-1")
        await linking.commit()
    assert await asyncio.wait_for(task, 5) is False   # sees the committed identity and refuses
    assert await records_for("person@example.com") == []


# ── 13. nothing one-time in access logs ──────────────────────────────────


def test_the_callback_query_is_scrubbed_from_access_logs():
    from app.core.log_scrub import scrub_target
    assert scrub_target("/api/v1/auth/google/callback?code=abc&state=def") == "/api/v1/auth/google/callback?[removed]"
    assert scrub_target("/api/v1/auth/me?x=1") == "/api/v1/auth/me?x=1"


async def test_google_flows_are_short_lived(signin_client, goog, fresh_redis):
    from app.core import google_oidc
    assert google_oidc.FLOW_TTL_SECONDS <= 300
    await signin_client.get("/api/v1/auth/google/start")
    [key] = await fresh_redis.keys("oauthflow:*")
    assert 0 < await fresh_redis.ttl(key) <= 300


# ── 14 and 15. settings that must not stop startup, and Google's address ──


@pytest.mark.parametrize("raw,expected", [("OFF", "off"), (" Off ", "off"), ("0", "off"), ("false", "off"), ("no", "off"),
                                          ("", "on"), ("on", "on"), ("ON", "on"), ("banana", "on")])
def test_firebase_auth_mode_is_normalised_and_never_raises(raw, expected):
    assert Settings(firebase_auth_mode=raw).firebase_auth_mode == expected


def test_google_needs_a_public_url_and_never_guesses_one():
    base = dict(google_oauth_client_id="id", google_oauth_client_secret="secret")
    assert Settings(**base, public_url="").google_enabled is False
    assert Settings(**base, public_url="").public_origin == ""
    on = Settings(**base, public_url="https://pal.example.test/")
    assert on.google_enabled is True and on.public_origin == "https://pal.example.test"


async def test_google_is_off_without_a_public_url(signin_client, goog, monkeypatch):
    monkeypatch.setattr(settings, "public_url", "")
    assert "signin" not in (await signin_client.get("/api/v1/auth/config")).json()
    assert (await signin_client.get("/api/v1/auth/google/start")).status_code == 404


# ── migration on the current production schema, with real rows ───────────


async def test_startup_migration_on_the_old_schema_with_real_rows_twice():
    from app.database.migrations import apply_migrations
    async with async_session_factory() as db:
        await db.execute(text("DROP TABLE IF EXISTS identities, password_accounts CASCADE"))
        await db.execute(text("ALTER TABLE users DROP COLUMN IF EXISTS local_password_disabled"))
        await db.execute(text("ALTER TABLE users DROP COLUMN IF EXISTS firebase_migrated_at"))
        await db.execute(text("ALTER TABLE users ALTER COLUMN password_hash SET NOT NULL"))
        await db.execute(text("INSERT INTO users (email, password_hash, display_name) VALUES "
                              "('old1@example.com', 'hash-one', 'One'), ('old2@example.com', 'hash-two', NULL)"))
        await db.commit()
    await apply_migrations()
    await apply_migrations()
    async with async_session_factory() as db:
        rows = (await db.execute(text("SELECT email, password_hash, local_password_disabled, firebase_migrated_at "
                                      "FROM users ORDER BY email"))).mappings().all()
        assert [(r["email"], r["password_hash"], r["local_password_disabled"], r["firebase_migrated_at"]) for r in rows] == [
            ("old1@example.com", "hash-one", False, None), ("old2@example.com", "hash-two", False, None)]
        nullable = (await db.execute(text("SELECT is_nullable FROM information_schema.columns "
                                          "WHERE table_name='users' AND column_name='password_hash'"))).scalar()
        assert nullable == "YES"
        for table in ("identities", "password_accounts"):
            assert (await db.execute(text("SELECT to_regclass(:t)"), {"t": table})).scalar() == table
        await db.execute(text("INSERT INTO users (email, password_hash) VALUES ('google-only@example.com', NULL)"))
        await db.commit()


async def test_every_sign_in_429_says_the_same_thing(signin_client, fb, monkeypatch):
    monkeypatch.setattr(auth_limits, "LOGIN_FAIL_IP", (3, 900))
    await proven_new_account(signin_client, fb)
    for i in range(3):    # one sender fails three times for each account
        for email in ("newbie@example.com", "ghost@example.com"):
            await signin_client.post("/api/v1/auth/login", json={"email": email, "password": "nope nope"}, headers={"X-Real-IP": "10.88.0.1"})
    from_sender = await signin_client.post("/api/v1/auth/login", json={"email": "ghost@example.com", "password": "x"}, headers={"X-Real-IP": "10.88.0.1"})
    from_account = await signin_client.post("/api/v1/auth/login", json={"email": "newbie@example.com", "password": PW}, headers={"X-Real-IP": "10.88.0.2"})
    assert from_sender.status_code == 429 and "retry-after" in from_sender.headers
    assert from_sender.json()["detail"] == signin_service.THROTTLED
    assert from_account.status_code == 200          # the account itself is never refused: only the sender is
