"""Who may sign in, and how: the rules behind app/api/v1/endpoints/auth.py.

Read docs/02-architecture/auth.md (section "Firebase and Google sign-in") first;
each rule below was found by a security review and is binding. In short:

* Firebase mode is optional. With it off, password sign-in is exactly the old
  local Argon2 check.
* A Firebase password identity counts only if OUR routes created it (a row in
  ``password_accounts``), only with the email recorded there, and only once its
  password was set by someone who opened that mailbox (or, for a quiet move, who
  knew the old local password). Anything else, such as an account somebody made
  by calling Firebase directly, is never trusted and never adopted.
* Google proves a mailbox, so it may join an existing account, but first the
  password path of that account is cancelled and its sessions end.
* A password identity is never joined to an account that has a Google identity.
* Every refused password sign-in costs the same time and says the same thing, whether
  or not the email has an account (see ``password_login``).

Nothing here logs an email, a password or a token. Audit lines carry the user id
and short reason codes.
"""

from __future__ import annotations

import asyncio
import random
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import BackgroundTasks, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auth_limits, firebase
from app.core.auth import end_user_sessions, session_generation, verify_password_timing_safe
from app.core.config import settings
from app.core.google_oidc import GoogleIdentity
from app.core.jwt_rs256 import TokenError
from app.core.logging import get_logger
from app.database.connection import async_session_factory
from app.database.repositories import signin as signin_repo
from app.database.repositories import users as user_repo

logger = get_logger(__name__)


# Every refused password sign-in (Firebase mode) takes at least this long, so the time says
# nothing about which kind of account the email is. Tests turn it down.
FAIL_FLOOR_SECONDS = 1.2
FAIL_JITTER_SECONDS = 0.15
# While a reset mail is pending and nobody has chosen a password yet, the old local password
# still works, but only this long after the account was set up for Firebase. After that a
# Firebase sign-in (that is, the reset) is required. It bounds how long an old, possibly
# squatter-chosen password outlives a reset request.
UNPROVEN_LOCAL_GRACE = timedelta(minutes=15)
SERVICE_UNAVAILABLE = "Sign-in is temporarily unavailable. Please try again shortly."
THROTTLED = "Too many sign-in attempts. Please wait a few minutes and try again, or use Forgot password."


class SignInRefused(Exception):
    """A sign-in that must not go on. `code` is a short reason for the log."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def audit(event: str, user_id=None, **fields) -> None:
    """One log line per security-relevant event. Never an email, password or token."""
    extra = " ".join(f"{k}={v}" for k, v in fields.items())
    logger.info("auth_audit event=%s user=%s %s", event, user_id, extra)


def ascii_email(email: str) -> Optional[str]:
    """The address lower-cased, or None unless it is plain ASCII (look-alike letters from other scripts are refused)."""
    if not isinstance(email, str):
        return None
    cleaned = email.strip()
    if not cleaned or not cleaned.isascii() or "@" not in cleaned or any(c.isspace() or ord(c) < 33 for c in cleaned):
        return None
    return cleaned.lower()


def same_email(a: str, b: str) -> bool:
    x, y = ascii_email(a), ascii_email(b)
    return x is not None and x == y


def _random_password() -> str:
    # Long, random, thrown away. The suffix satisfies a project password policy that asks for every character class.
    return secrets.token_urlsafe(32) + "aA1!"


def _now_ms() -> int:
    return int(time.time() * 1000)


# ── local password ───────────────────────────────────────────────────────────


def _local_login(user: Optional[dict], password: str) -> Optional[dict]:
    """The old way: verify against the local Argon2 hash. A real verify always runs
    (against a dummy hash when there is nothing to check) so timing says nothing.
    A user with no hash (Google-only, or a Firebase password account) or whose local
    password was cancelled never gets in this way: the dummy hash is a real hash of a
    fixed string, so "the verify passed" alone must never be enough."""
    usable = bool(user) and bool(user.get("password_hash")) and not user.get("local_password_disabled")
    ok = verify_password_timing_safe(password, user["password_hash"] if usable else None)
    return user if (usable and ok) else None


# ── password sign-in ─────────────────────────────────────────────────────────


async def password_login(
    db: AsyncSession, email: str, password: str, background: Optional[BackgroundTasks] = None
) -> Optional[dict]:
    """Return the user for a correct email + password, or None. Raises HTTPException 503
    when Firebase is needed and cannot be reached. (A Firebase throttle is a plain refusal, never a 429: see _firebase_attempt.)

    With Firebase off this is exactly the local Argon2 check. With it on, every REFUSED
    attempt (no such account, a Google-only account, a wrong password, a migrated account)
    makes one Firebase call, answers the same way and takes at least FAIL_FLOOR_SECONDS, so
    neither the time nor an outage tells an outsider which emails have accounts.

    The returned dict carries ``_session_gen``: the session generation read BEFORE the checks.
    The session must be created with it, so a cancellation (a Google link, a password change)
    that lands while this sign-in is half done also kills the session it was about to open."""
    if not settings.firebase_enabled:
        return _local_login(await user_repo.get_user_by_email(db, email), password)

    started = time.monotonic()
    result: Optional[dict] = None
    try:
        result = await _password_login(db, email, password, background)
        return result
    finally:
        if result is None:
            remaining = FAIL_FLOOR_SECONDS - (time.monotonic() - started)
            if remaining > 0:
                # Hand the database connection back first: a flood of refused sign-ins must not hold the pool.
                await db.rollback()
                await asyncio.sleep(remaining + random.uniform(0, FAIL_JITTER_SECONDS))


def _unavailable() -> HTTPException:
    return HTTPException(status_code=503, detail=SERVICE_UNAVAILABLE)


async def _decoy_attempt() -> None:
    """A sign-in against an address that has no account, so a refusal costs one Firebase call
    (and meets an outage) the same way a real account's does. Raises the 503 on an outage."""
    try:
        await firebase.sign_in(f"nobody-{secrets.token_hex(8)}@example.com", _random_password())
    except firebase.FirebaseError as exc:
        if exc.is_outage:
            raise _unavailable() from None


def _within_grace(record: dict) -> bool:
    created = record.get("created_at")
    if not isinstance(created, datetime):
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - created <= UNPROVEN_LOCAL_GRACE


async def _password_login(
    db: AsyncSession, email: str, password: str, background: Optional[BackgroundTasks]
) -> Optional[dict]:
    user = await user_repo.get_user_by_email(db, email)
    ctx = {"gen": await session_generation(user["id"]) if user else 0}

    def admitted(who: dict) -> dict:
        return {**who, "_session_gen": ctx["gen"]}

    if user is None or await signin_repo.has_identity(db, user["id"], "google"):
        # No such account, or one that belongs to Google: the password path is closed.
        _local_login(None, password)
        await _decoy_attempt()
        return None

    record = await signin_repo.get_active_record(db, user["id"])
    if record is None:
        if _local_login(user, password) is not None:
            _schedule_move(background, user, password)
            return admitted(user)
        await _decoy_attempt()
        return None

    if not record["proven"]:
        # A reset mail is pending and nobody has chosen a password yet. The old local password
        # still opens the door, but only briefly (UNPROVEN_LOCAL_GRACE); and it is checked first,
        # so the usual case never makes a Firebase call at all.
        if _within_grace(record) and _local_login(user, password) is not None:
            return admitted(user)
        _local_login(None, password)

    outcome = await _firebase_attempt(db, user, record, password, ctx)
    if outcome == "ok":
        return admitted(user)
    if outcome == "outage":
        raise _unavailable()
    return None


async def _firebase_attempt(db: AsyncSession, user: dict, record: dict, password: str, ctx: dict) -> str:
    """Sign in through Firebase for a user who has one of OUR records. Returns
    "ok", "bad" (refused) or "outage". Every refusal is quiet: the caller
    answers the same 401 as for a wrong password. `ctx["gen"]` is moved forward when this
    call itself ended the user's sessions, so the session about to open survives that."""
    uid, recorded = record["uid"], record["email"]
    if not same_email(user["email"], recorded):
        audit("password_record_email_mismatch", user["id"])
        await _decoy_attempt()  # a refusal makes one Firebase call like every other refusal (and meets an outage the same way)
        return "bad"
    try:
        session = await firebase.sign_in(recorded, password)
    except firebase.FirebaseError as exc:
        if exc.is_outage:
            logger.warning("firebase sign-in unreachable (%s)", exc.code)
            return "outage"
        if exc.code.startswith("TOO_MANY_ATTEMPTS"):
            # Firebase throttles a REAL account only, so showing it (a distinct 429) would tell an outsider which
            # emails have a password account. It answers the generic 401 like a wrong password; the 429s that
            # exist come only from our own limits, which count every email alike.
            logger.warning("firebase throttled sign-ins for an account (user=%s)", user["id"])
        return "bad"
    try:
        identity = await firebase.verify_id_token(session.id_token)
    except TokenError as exc:
        logger.warning("firebase id token refused (%s)", exc.code)
        return "bad"
    except firebase.FirebaseError:
        return "outage"
    if identity.uid != uid or session.uid != uid or identity.provider != "password" or not same_email(identity.email, recorded):
        audit("password_identity_doubt", user["id"], reason="token_mismatch")
        await end_user_sessions(user["id"])
        return "bad"
    try:
        updated_ms, lookup_email = await firebase.lookup(session.id_token)
    except firebase.FirebaseError as exc:
        return "outage" if exc.is_outage else "bad"
    if not same_email(lookup_email, recorded):
        # The address was switched after we recorded it. Nothing about this account is trusted any more.
        audit("password_identity_doubt", user["id"], reason="email_switched")
        await end_user_sessions(user["id"])
        return "bad"
    if not isinstance(updated_ms, int):
        return "bad"

    if not record["proven"]:
        if updated_ms <= record["baseline_ms"]:
            return "bad"  # still the throw-away password: nobody opened the mailbox
        await signin_repo.mark_proven(db, uid, updated_ms)
        await signin_repo.disable_local_password(db, user["id"])  # they proved the mailbox: the old password is retired
        await db.commit()
        audit("password_proven", user["id"], origin=record["origin"])
        ctx["gen"] = await end_user_sessions(user["id"])
    elif updated_ms > record["seen_ms"]:
        await signin_repo.set_seen(db, uid, updated_ms)
        await signin_repo.disable_local_password(db, user["id"])  # the local hash is now stale
        await db.commit()
        audit("password_changed_sessions_ended", user["id"])
        ctx["gen"] = await end_user_sessions(user["id"])
    return "ok"


def _schedule_move(background: Optional[BackgroundTasks], user: dict, password: str) -> None:
    """Run the quiet move after the response has gone, with its own database session. The
    verified password is held only in that task's memory."""
    if background is None:
        return
    background.add_task(_move_in_background, dict(user), password)


async def _move_in_background(user: dict, password: str) -> None:
    try:
        async with async_session_factory() as db:
            await _try_move(db, user, password)
    except Exception as exc:  # noqa: BLE001 - background: nothing to tell anyone
        logger.warning("firebase move failed (%s), will retry at the next sign-in (user=%s)", type(exc).__name__, user["id"])


def _orphan(user_id, why: str) -> None:
    # Loud on purpose: an account now exists in Firebase that we hold no record of. See "Repairing a stray
    # Firebase account" in docs/02-architecture/auth.md.
    logger.error("firebase account made but NOT recorded (%s) (user=%s)", why, user_id)


async def _try_move(db: AsyncSession, user: dict, password: str) -> None:
    """The quiet move: this person just proved the local password, so create their
    Firebase account with that same password. Never blocks the sign-in: any failure
    is logged without the email and tried again at the next sign-in.

    If the address already has a Firebase account that we have no record of, it is adopted
    ONLY when it accepts the very password this person just proved (so it is either our own
    earlier attempt that lost its record, or it holds nothing an outsider chose). Anything
    else is somebody else's account: never adopted, the person stays on the local check."""
    try:
        email = ascii_email(user["email"])
        if email is None:
            return
        if await signin_repo.get_active_record(db, user["id"]) is not None:
            return  # another sign-in just moved this person
        if await signin_repo.has_identity(db, user["id"], "google"):
            return
        adopted = False
        try:
            session = await firebase.sign_up(email, password)
        except firebase.FirebaseError as exc:
            if exc.code != "EMAIL_EXISTS":
                logger.warning("firebase move failed (%s), will retry at the next sign-in (user=%s)", exc.code, user["id"])
                return
            try:
                session = await firebase.sign_in(email, password)
                identity = await firebase.verify_id_token(session.id_token)
            except (firebase.FirebaseError, TokenError):
                logger.warning("firebase move skipped: an account outside our sign-up already holds this address (user=%s)", user["id"])
                return
            if identity.uid != session.uid or identity.provider != "password" or not same_email(identity.email, email):
                logger.warning("firebase move skipped: the existing account does not match (user=%s)", user["id"])
                return
            adopted = True
        baseline = _now_ms()
        try:
            updated_ms, lookup_email = await firebase.lookup(session.id_token)
            if not same_email(lookup_email, email):
                logger.warning("firebase move not recorded: address differs (user=%s)", user["id"])
                return
            if isinstance(updated_ms, int):
                baseline = updated_ms
        except firebase.FirebaseError:
            pass  # recorded with our own clock; the account itself is the one we just made or proved
        try:
            stored = await signin_repo.insert_record(
                db, uid=session.uid, user_id=user["id"], email=email, origin="migration", baseline_ms=baseline, proven=True
            )
            if stored:
                await signin_repo.mark_migrated(db, user["id"])
                await db.commit()
                audit("password_migrated", user["id"], adopted=adopted)
            else:
                await db.rollback()
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            if not adopted:
                # Not fatal: it holds the user's own password, so the next sign-in finds it (EMAIL_EXISTS,
                # accepts that password) and records it then.
                _orphan(user["id"], type(exc).__name__)
            else:
                logger.warning("firebase move not recorded (%s), will retry (user=%s)", type(exc).__name__, user["id"])
    except Exception as exc:  # noqa: BLE001 - the move must never block a sign-in
        await db.rollback()
        logger.warning("firebase move failed (%s), will retry at the next sign-in (user=%s)", type(exc).__name__, user["id"])


# ── create account / forgot password (background work, generic answers) ──────


async def request_password_setup(email: str, display_name: Optional[str], *, create: bool, client_ip: str = "") -> None:
    """Make sure `email` ends up with a mail that lets its owner choose a password.
    Runs after the generic answer has been sent, so what it does can never be seen
    in the response. `create` (the sign-up route) may also make the account.

    The slot for this EXACT address is claimed atomically before anything else (a +tag or a dotted
    Gmail address is another account with its own mail, so it never uses this address's slot). See
    auth_limits (one mail per address per couple of minutes, a
    hourly cap per address across senders and a daily cap per (source address, address) pair, the source address's own budget, a high
    per-address backstop, the source prefix's budget, and for a variant address with no account of its
    own a per-(source prefix, canonical mailbox) cap and a higher all-senders cap per canonical mailbox; the global count only raises an alert). All are silent skips, never an error: somebody who
    only knows an email must not be able to use up the owner's chance to ask. When no mail went out (a
    send failed, there was nothing to send) the claim is released, so the owner can retry at once.

    `create` also refuses to make a NEW address that is a variant of a mailbox already held by an
    established account (a +tag or a dotted Gmail address of it), answers the same and sends nothing; a
    shell that nobody set a password for does not count, so nobody can pre-empt the owner's own sign-up.
    A variant address can be someone's real address, so silence applies ONLY when the mailbox has an established
    account (this also covers `/forgot` and a repeat `/register` for a never-proven variant shell). Otherwise the exact
    variant is registered and mailed under the normal per-address limits."""
    normalized = ascii_email(email)
    if normalized is None:
        return
    variant = normalized != auth_limits.canonical_mailbox(normalized)
    claimed = False
    sent = False
    reserved_account = False
    created_now = False
    variant_cap = False
    try:
        async with async_session_factory() as db:
            user = await user_repo.get_user_by_email(db, normalized)
            if user is None:
                if not create:
                    return
                if variant and await signin_repo.established_variant_exists(db, normalized, auth_limits.canonical_mailbox):
                    return                 # only a variant is silenced: the plain address is its own mailbox's owner
                variant_cap = variant      # a variant with no account of its own shares its mailbox's silent caps
            elif variant and await signin_repo.is_unproven_shell(db, user["id"]):
                if await signin_repo.established_variant_exists(db, normalized, auth_limits.canonical_mailbox):
                    return                 # a variant shell whose real mailbox has an established account: nothing is sent
                variant_cap = True         # a never-proven shell is not an established account: it shares the silent caps too
            if not await auth_limits.claim_mail(normalized, client_ip, variant_cap=variant_cap):
                return
            claimed = True
            if user is None:
                reserved_account = await auth_limits.claim_new_account(normalized)
                try:
                    user = await user_repo.create_user(db, email=normalized, password_hash=None, display_name=display_name)
                    await db.commit()
                    created_now = True
                except IntegrityError:
                    await db.rollback()
                    user = await user_repo.get_user_by_email(db, normalized)
                    if user is None:
                        return
            established, sent = await _send_setup_mail(db, user)
            if created_now and not established:
                # Nothing could be set up (Firebase refused or is down, or the address is held by an account we did
                # not make): do not leave an empty shell holding the address. Whoever registers next starts clean.
                await signin_repo.delete_unused_user(db, user["id"])
                await db.commit()
                created_now = False   # no account stays: the sign-up count is given back below
    except Exception as exc:  # noqa: BLE001 - background: the answer has gone already
        logger.warning("password setup request failed (%s)", type(exc).__name__)
    finally:
        try:
            if claimed and not sent:
                await auth_limits.release_mail(normalized, client_ip, variant_cap=variant_cap)
            if reserved_account and not created_now:
                await auth_limits.release_new_account(normalized)
        except Exception as exc:  # noqa: BLE001 - the claims expire by themselves
            logger.warning("mail claim not released (%s)", type(exc).__name__)


async def _send_setup_mail(db: AsyncSession, user: dict) -> tuple[bool, bool]:
    """Send the reset mail, making the Firebase account first when there is none.
    Returns (established, sent): whether the account has (or now has) one of our records,
    and whether a mail really went out."""
    if await signin_repo.has_identity(db, user["id"], "google"):
        return False, False  # a password identity is never joined to an account that has Google
    recorded = ascii_email(user["email"])
    if recorded is None:
        return False, False
    record = await signin_repo.get_active_record(db, user["id"])
    made = False
    try:
        if record is not None:
            if not same_email(record["email"], user["email"]):
                return True, False
            await firebase.send_password_reset(record["email"])
            return True, True
        try:
            session = await firebase.sign_up(recorded, _random_password())
        except firebase.FirebaseError as exc:
            if exc.code == "EMAIL_EXISTS":
                logger.warning("password setup skipped: an account outside our sign-up already holds this address (user=%s)", user["id"])
            else:
                logger.warning("password setup failed (%s) (user=%s)", exc.code, user["id"])
            return False, False
        # The account exists from here on, so it must never be left without a record: whatever goes
        # wrong next, the record is written (with our own clock when Firebase's cannot be read). That is
        # safe for a record that is not proven yet, because proving needs a successful sign-in with a
        # password nobody knows, or one chosen through the mail.
        baseline = _now_ms()
        try:
            updated_ms, lookup_email = await firebase.lookup(session.id_token)
        except firebase.FirebaseError:
            updated_ms, lookup_email = None, recorded
        if not same_email(lookup_email, recorded):
            logger.warning("password setup not recorded: address differs (user=%s)", user["id"])
            return False, False
        if isinstance(updated_ms, int):
            baseline = updated_ms
        origin = "signup" if not user.get("password_hash") else "forgot"
        try:
            stored = await signin_repo.insert_record(
                db, uid=session.uid, user_id=user["id"], email=recorded, origin=origin, baseline_ms=baseline, proven=False
            )
            await db.commit()
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            _orphan(user["id"], type(exc).__name__)
            return False, False
        if not stored:
            return False, False
        made = True
        audit("password_setup_mail", user["id"], origin=origin)
        await firebase.send_password_reset(recorded)
        return True, True
    except firebase.FirebaseError as exc:
        logger.warning("password setup mail failed (%s) (user=%s)", exc.code, user["id"])
        return record is not None or made, False


# ── Google ───────────────────────────────────────────────────────────────────


_GMAIL_DOMAINS = frozenset({"gmail.com", "googlemail.com"})


def google_is_authoritative(identity: GoogleIdentity) -> bool:
    """Whether Google can vouch that this person controls the mailbox's domain: a Gmail address
    (Google runs that mail), or a Workspace account whose hosted domain (`hd`) is the address's own
    domain. Any other verified address (an outside address registered with a Google account, a lapsed or
    transferred domain) proves nothing about who owns an existing account at that address."""
    domain = identity.email.rsplit("@", 1)[-1].strip().lower()
    if not domain:
        return False
    return domain in _GMAIL_DOMAINS or (bool(identity.hd) and identity.hd.lower() == domain)


async def google_sign_in(db: AsyncSession, identity: GoogleIdentity) -> dict:
    """The user for a verified Google identity, creating or linking as the rules say."""
    if not identity.email_verified:
        raise SignInRefused("email_unverified")

    known = await signin_repo.get_identity(db, "google", identity.subject)
    if known is not None:
        user = await user_repo.get_user_by_id(db, known["user_id"])
        if user is None:
            raise SignInRefused("identity_orphaned")
        return user

    for attempt in (1, 2):
        existing = await user_repo.get_user_by_email(db, identity.email)
        if existing is None:
            try:
                user = await user_repo.create_user(
                    db, email=identity.email.lower(), password_hash=None, display_name=identity.name or None
                )
                await signin_repo.add_identity(db, user["id"], "google", identity.subject)
                await db.commit()
                return user
            except IntegrityError:
                await db.rollback()
                if attempt == 2:
                    raise SignInRefused("conflict") from None
                known = await signin_repo.get_identity(db, "google", identity.subject)
                if known is not None:
                    user = await user_repo.get_user_by_id(db, known["user_id"])
                    if user is not None:
                        return user
                continue
        if await signin_repo.has_identity(db, existing["id"], "google"):
            raise SignInRefused("other_google_account")
        if not google_is_authoritative(identity):
            # Nothing changes: the password path, its records and the sessions stay as they were, so the
            # real owner keeps working and an outsider with a Google account at this address gets nowhere.
            audit("google_link_refused_not_authoritative", existing["id"])
            raise SignInRefused("not_authoritative")
        # Link. The user row is locked first, so a concurrent create-account or forgot-password cannot record
        # a password account for it between the checks below and the commit.
        locked = await signin_repo.lock_user(db, existing["id"])
        if locked is None:
            await db.rollback()
            continue
        if await signin_repo.has_identity(db, existing["id"], "google"):
            await db.rollback()
            raise SignInRefused("other_google_account")
        # Existing local emails were never verified, so whoever chose that password may not own the
        # mailbox: the password path is cancelled in the same transaction as the link, then sessions end.
        had_hash = bool(existing.get("password_hash"))
        await signin_repo.disable_local_password(db, existing["id"])
        revoked = await signin_repo.revoke_records(db, existing["id"])
        try:
            await signin_repo.add_identity(db, existing["id"], "google", identity.subject)
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise SignInRefused("conflict") from None
        await end_user_sessions(existing["id"])
        audit("google_linked_password_cancelled", existing["id"], had_local_hash=had_hash, records_revoked=revoked)
        return existing
    raise SignInRefused("conflict")
