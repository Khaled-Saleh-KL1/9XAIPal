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

Nothing here logs an email, a password or a token. Audit lines carry the user id
and short reason codes.
"""

from __future__ import annotations

import secrets
import time
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import firebase
from app.core.auth import end_user_sessions, verify_password_timing_safe
from app.core.config import settings
from app.core.google_oidc import GoogleIdentity
from app.core.jwt_rs256 import TokenError
from app.core.logging import get_logger
from app.database.connection import async_session_factory
from app.database.repositories import signin as signin_repo
from app.database.repositories import users as user_repo

logger = get_logger(__name__)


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


async def password_login(db: AsyncSession, email: str, password: str) -> Optional[dict]:
    """Return the user for a correct email + password, or None. Raises HTTPException 503
    when Firebase is needed and cannot be reached."""
    user = await user_repo.get_user_by_email(db, email)

    if not settings.firebase_enabled:
        return _local_login(user, password)

    if user is None or await signin_repo.has_identity(db, user["id"], "google"):
        # No such account, or one that belongs to Google: the password path is closed.
        _local_login(None, password)
        return None

    record = await signin_repo.get_active_record(db, user["id"])
    if record is not None:
        outcome = await _firebase_attempt(db, user, record, password)
        if outcome == "ok":
            return user
        if outcome == "outage" and record["proven"]:
            raise HTTPException(status_code=503, detail="Sign-in is temporarily unavailable. Please try again shortly.")
        if record["proven"]:
            _local_login(None, password)
            return None
        # A reset mail is pending and nothing was set yet: the old local password still works.
        result = _local_login(user, password)
        if result is None and outcome == "outage":
            raise HTTPException(status_code=503, detail="Sign-in is temporarily unavailable. Please try again shortly.")
        return result

    result = _local_login(user, password)
    if result is not None:
        await _try_move(db, user, password)
    return result


async def _firebase_attempt(db: AsyncSession, user: dict, record: dict, password: str) -> str:
    """Sign in through Firebase for a user who has one of OUR records. Returns
    "ok", "bad" (refused) or "outage". Every refusal is quiet: the caller answers
    the same 401 as for a wrong password."""
    uid, recorded = record["uid"], record["email"]
    if not same_email(user["email"], recorded):
        audit("password_record_email_mismatch", user["id"])
        return "bad"
    try:
        session = await firebase.sign_in(recorded, password)
    except firebase.FirebaseError as exc:
        if exc.is_outage:
            logger.warning("firebase sign-in unreachable (%s)", exc.code)
            return "outage"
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
        await end_user_sessions(user["id"])
    elif updated_ms > record["seen_ms"]:
        await signin_repo.set_seen(db, uid, updated_ms)
        await signin_repo.disable_local_password(db, user["id"])  # the local hash is now stale
        await db.commit()
        audit("password_changed_sessions_ended", user["id"])
        await end_user_sessions(user["id"])
    return "ok"


async def _try_move(db: AsyncSession, user: dict, password: str) -> None:
    """The quiet move: this person just proved the local password, so create their
    Firebase account with that same password. Never blocks the sign-in: any failure
    is logged without the email and tried again at the next sign-in."""
    try:
        email = ascii_email(user["email"])
        if email is None:
            return
        try:
            session = await firebase.sign_up(email, password)
        except firebase.FirebaseError as exc:
            if exc.code == "EMAIL_EXISTS":
                # Somebody made it directly in Firebase. Never adopt it: keep this person on the local check.
                logger.warning("firebase move skipped: an account outside our sign-up already holds this address (user=%s)", user["id"])
            else:
                logger.warning("firebase move failed (%s), will retry at the next sign-in (user=%s)", exc.code, user["id"])
            return
        baseline = _now_ms()
        try:
            updated_ms, lookup_email = await firebase.lookup(session.id_token)
            if not same_email(lookup_email, email):
                logger.warning("firebase move not recorded: address differs (user=%s)", user["id"])
                return
            if isinstance(updated_ms, int):
                baseline = updated_ms
        except firebase.FirebaseError:
            pass  # recorded with our own clock; the account itself is the one we just made
        stored = await signin_repo.insert_record(
            db, uid=session.uid, user_id=user["id"], email=email, origin="migration", baseline_ms=baseline, proven=True
        )
        if stored:
            await signin_repo.mark_migrated(db, user["id"])
            await db.commit()
            audit("password_migrated", user["id"])
        else:
            await db.rollback()
    except Exception as exc:  # noqa: BLE001 - the move must never block a sign-in
        await db.rollback()
        logger.warning("firebase move failed (%s), will retry at the next sign-in (user=%s)", type(exc).__name__, user["id"])


# ── create account / forgot password (background work, generic answers) ──────


async def request_password_setup(email: str, display_name: Optional[str], *, create: bool) -> None:
    """Make sure `email` ends up with a mail that lets its owner choose a password.
    Runs after the generic answer has been sent, so what it does can never be seen
    in the response. `create` (the sign-up route) may also make the account."""
    normalized = ascii_email(email)
    if normalized is None:
        return
    try:
        async with async_session_factory() as db:
            user = await user_repo.get_user_by_email(db, normalized)
            created_now = False
            if user is None:
                if not create:
                    return
                try:
                    user = await user_repo.create_user(db, email=normalized, password_hash=None, display_name=display_name)
                    await db.commit()
                    created_now = True
                except IntegrityError:
                    await db.rollback()
                    user = await user_repo.get_user_by_email(db, normalized)
                    if user is None:
                        return
            established = await _send_setup_mail(db, user)
            if created_now and not established:
                # Nothing could be set up (Firebase refused or is down, or the address is held by an account we did
                # not make): do not leave an empty shell holding the address. Whoever registers next starts clean.
                await signin_repo.delete_unused_user(db, user["id"])
                await db.commit()
    except Exception as exc:  # noqa: BLE001 - background: the answer has gone already
        logger.warning("password setup request failed (%s)", type(exc).__name__)


async def _send_setup_mail(db: AsyncSession, user: dict) -> bool:
    """Send the reset mail, making the Firebase account first when there is none. True when the account has
    (or now has) one of our records."""
    if await signin_repo.has_identity(db, user["id"], "google"):
        return False  # a password identity is never joined to an account that has Google
    recorded = ascii_email(user["email"])
    if recorded is None:
        return False
    record = await signin_repo.get_active_record(db, user["id"])
    made = False
    try:
        if record is not None:
            if same_email(record["email"], user["email"]):
                await firebase.send_password_reset(record["email"])
            return True
        try:
            session = await firebase.sign_up(recorded, _random_password())
        except firebase.FirebaseError as exc:
            if exc.code == "EMAIL_EXISTS":
                logger.warning("password setup skipped: an account outside our sign-up already holds this address (user=%s)", user["id"])
            else:
                logger.warning("password setup failed (%s) (user=%s)", exc.code, user["id"])
            return False
        baseline = _now_ms()
        updated_ms, lookup_email = await firebase.lookup(session.id_token)
        if not same_email(lookup_email, recorded):
            logger.warning("password setup not recorded: address differs (user=%s)", user["id"])
            return False
        if isinstance(updated_ms, int):
            baseline = updated_ms
        origin = "signup" if not user.get("password_hash") else "forgot"
        stored = await signin_repo.insert_record(
            db, uid=session.uid, user_id=user["id"], email=recorded, origin=origin, baseline_ms=baseline, proven=False
        )
        await db.commit()
        if not stored:
            return False
        made = True
        audit("password_setup_mail", user["id"], origin=origin)
        await firebase.send_password_reset(recorded)
        return True
    except firebase.FirebaseError as exc:
        logger.warning("password setup mail failed (%s) (user=%s)", exc.code, user["id"])
        return record is not None or made


# ── Google ───────────────────────────────────────────────────────────────────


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
        # Link. Existing local emails were never verified, so whoever chose that password may not own the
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
        ended = await end_user_sessions(existing["id"])
        audit("google_linked_password_cancelled", existing["id"], had_local_hash=had_hash, records_revoked=revoked, sessions_ended=ended)
        return existing
    raise SignInRefused("conflict")
