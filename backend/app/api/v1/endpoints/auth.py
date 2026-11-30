"""Auth endpoints: signup (open), login, logout, and /me.

Session is a Redis-backed opaque token in an httponly cookie — see
app.core.auth. The SameSite mode is deployment-configurable: hosted SPA/API
pairs on different sites require `none` plus HTTPS, while the default `lax`
keeps same-site and local deployments protected. JSON POSTs require a CORS
preflight, and CORSMiddleware only allows explicit configured origins.
"""

import asyncio

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, get_current_user_optional, enforce_auth_rate_limit
from app.core.auth import (
    hash_password,
    verify_password_timing_safe,
    create_session,
    delete_session,
    get_session_user_id,
)
from app.core import auth_limits, capacity, google_oidc, turnstile
from app.core.client_ip import client_ip
from app.core.config import settings
from app.core.logging import get_logger
from app.database.repositories import users as user_repo
from app.schemas.auth import ForgotRequest, LoginRequest, RegisterRequest, SignupRequest, UserResponse
from app.services import signin

logger = get_logger(__name__)

router = APIRouter()


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=not settings.debug,
        samesite=settings.session_cookie_samesite,
        path="/",
    )


@router.get("/config")
async def public_config():
    """What the sign-in screens need to know before anyone is logged in. The
    Turnstile site key is public by design; it is withheld while enforcement is
    off so the widget only appears when the backend will really check it.

    A `signin` block is added only when Firebase password sign-in or Google is
    configured. Without it the answer is exactly what it always was, and the
    screens offer the old email + password form."""
    config = {"turnstile_site_key": (settings.turnstile_site_key or None) if turnstile.enabled() else None}
    if settings.firebase_enabled or settings.google_enabled:
        config["signin"] = {
            "mode": "firebase" if settings.firebase_enabled else "local",
            "forgot_password": settings.firebase_enabled,
            "google": settings.google_enabled,
            # Reserved: nothing implements it yet, so it is never offered.
            "microsoft": False,
        }
    return config


async def _issue_session(
    request: Request, response: Response, user_id, *, rotate: bool, generation: int | None = None
) -> None:
    if rotate:
        old = request.cookies.get(settings.session_cookie_name)
        if old:
            await delete_session(old)
    token = await create_session(user_id, generation)
    _set_session_cookie(response, token)


@router.post("/signup", response_model=UserResponse, status_code=201)
async def signup(
    request: Request,
    payload: SignupRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    _rl: None = Depends(enforce_auth_rate_limit),
):
    if settings.firebase_enabled:
        # Passwords are never stored by us in this mode: create-account is /register (a name and an email).
        raise HTTPException(status_code=400, detail="Create-account has changed. Please reload the page.")
    # Closed on a Cloudflare outage: see app.core.turnstile.
    await turnstile.require_human(request, payload.turnstile_token, action="signup", fail_open=False)
    existing = await user_repo.get_user_by_email(db, payload.email)
    if existing:
        # Signup is open to the internet now, so confirming a specific email
        # is already registered is a user enumeration leak an attacker can
        # farm — a generic message costs a real user nothing (the login page
        # says "invalid email or password" either way) but denies that
        # farming surface.
        raise HTTPException(status_code=409, detail="Could not create account — check your details or try logging in")

    try:
        user = await user_repo.create_user(
            db,
            email=payload.email.lower(),
            password_hash=hash_password(payload.password),
            display_name=payload.display_name,
        )
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        # The functional LOWER(email) index is the authoritative concurrent
        # check. Preserve unrelated integrity failures for normal diagnosis.
        if getattr(exc.orig, "sqlstate", None) == "23505":
            raise HTTPException(
                status_code=409,
                detail="Could not create account — check your details or try logging in",
            ) from exc
        raise

    # Always mint a fresh token — never reuse one from an incoming cookie
    # (session fixation).
    token = await create_session(user["id"])
    _set_session_cookie(response, token)
    return UserResponse(**user)


@router.post("/login", response_model=UserResponse)
async def login(
    request: Request,
    payload: LoginRequest,
    response: Response,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    _rl: None = Depends(enforce_auth_rate_limit),
):
    # Open on a Cloudflare outage, because the per-IP limit above has already
    # run and the password is still verified below: see app.core.turnstile.
    # Firebase mode adds, per email (the count moves for unknown emails too, so nothing is revealed):
    # after LOGIN_STRICT_AFTER failures the human check fails CLOSED and each try is slowed a little.
    # There is no 429 on the email while a human check is configured: it would let anybody lock the owner out
    # of the right password. Without one, past LOGIN_LOCK_AFTER the account refuses password sign-in for a while.
    ip = client_ip(request)
    sender = auth_limits.source_key(ip)
    counted = False
    attempts = 0
    try:
        if settings.firebase_enabled:
            # Count this attempt for the account now (atomic), so the thresholds hold under concurrency.
            attempts = await auth_limits.begin_login_attempt(payload.email)
            counted = True
        failures = max(attempts - 1, 0)                 # the failures before this attempt
        strict = failures >= auth_limits.LOGIN_STRICT_AFTER
        await turnstile.require_human(request, payload.turnstile_token, action="login", fail_open=not strict)
        if settings.firebase_enabled:
            # These only ever hurt the sender: the counters are keyed by the sender's own address (never by
            # "unknown", which every user would share).
            if ip != "unknown":
                await auth_limits.hit("login_ip_email", f"{sender}|{payload.email}", signin.THROTTLED)
                await auth_limits.refuse_if_failing(ip, signin.THROTTLED)
            if not turnstile.enabled() and failures >= auth_limits.LOGIN_LOCK_AFTER:
                # No human check is configured, so distributed guessing at one account has nothing else to stop it:
                # refuse password sign-in for this account until the window runs out. The answer is the generic one
                # and points to Forgot password. A residual: a third party can keep the owner on that path.
                raise HTTPException(
                    status_code=429,
                    detail=signin.THROTTLED,
                    headers={"Retry-After": str(auth_limits.LOGIN_FAIL_EMAIL_WINDOW)},
                )
            if strict:
                await asyncio.sleep(
                    min(failures - auth_limits.LOGIN_STRICT_AFTER + 1, auth_limits.LOGIN_SLOW_MAX_STEPS)
                    * auth_limits.LOGIN_SLOW_STEP
                )
    except Exception:
        # Refused before any password was checked (a failed human check, a sender limit, the lock): not a guess.
        if counted:
            await auth_limits.refund_login_attempt(payload.email)
        raise
    # The password check lives in app.services.signin: with Firebase off it is the
    # local Argon2 verify (a real verify either way, so "no such account" and
    # "wrong password" take similar time); with it on, see the auth doc.
    try:
        user = await signin.password_login(db, payload.email, payload.password, background)
    except HTTPException:
        # An outage or Firebase's own throttle says nothing about the password: not a failed guess.
        if counted:
            await auth_limits.refund_login_attempt(payload.email)
        raise
    if not user:
        if settings.firebase_enabled:
            await auth_limits.record_login_failure(ip)
        raise HTTPException(status_code=401, detail="Invalid email or password")
    if settings.firebase_enabled and attempts:
        await auth_limits.clear("login_fail_email", payload.email)

    await _issue_session(
        request, response, user["id"], rotate=settings.firebase_enabled, generation=user.get("_session_gen")
    )
    return UserResponse(**user)


@router.post("/logout", status_code=204)
async def logout(request: Request, response: Response):
    """Idempotent: logging out with no session, or an already-expired one,
    still succeeds — there is nothing meaningfully different about that case
    from the caller's point of view."""
    token = request.cookies.get(settings.session_cookie_name)
    if token:
        user_id = await get_session_user_id(token)
        await delete_session(token)
        if user_id:
            # Free the capacity slot NOW rather than making whoever's next
            # in the queue wait out the idle window for no reason — this
            # user is deliberately leaving, not just gone quiet.
            await capacity.release(user_id)
    response.delete_cookie(key=settings.session_cookie_name, path="/")


@router.get("/me")
async def me(user: dict | None = Depends(get_current_user_optional)):
    """Whether anyone is logged in, who, and whether the site has let them
    in yet. The frontend polls this on load AND, while queued, every few
    seconds — it's the one endpoint that must always answer 200 for a
    logged-in user regardless of capacity (see get_current_user_optional),
    so a waiting user has something to poll that tells them when a slot
    opened up.
    """
    if not user:
        return {"user": None, "admitted": True, "queue_position": None}
    admitted, queue_position = await capacity.touch_and_check_admission(user["id"])
    return {
        "user": UserResponse(**user),
        "admitted": admitted,
        "queue_position": queue_position,
    }


# ── Create account and forgot password (Firebase mode) ───────────────────────

_CHECK_EMAIL = {"status": "check_email"}
_ASCII_ONLY = "Please use an email address made of plain English letters, digits and . _ + - characters."


def _require_firebase_mode() -> None:
    if not settings.firebase_enabled:
        raise HTTPException(status_code=404, detail="Not found")


@router.post("/register", status_code=202)
async def register(
    request: Request,
    payload: RegisterRequest,
    background: BackgroundTasks,
    _rl: None = Depends(enforce_auth_rate_limit),
):
    """Create an account from a name and an email. The answer is the same whether
    or not the email already has an account, and the work (making the Firebase
    account, recording it, sending the "set your password" mail) happens after it."""
    _require_firebase_mode()
    # Closed on a Cloudflare outage: see app.core.turnstile.
    await turnstile.require_human(request, payload.turnstile_token, action="signup", fail_open=False)
    if signin.ascii_email(payload.email) is None:
        raise HTTPException(status_code=422, detail=_ASCII_ONLY)
    await auth_limits.hit("register_ip", auth_limits.source_key(client_ip(request)))
    # No per-email 429 here: see auth_limits (a per-mailbox claim and caps inside the background work).
    background.add_task(signin.request_password_setup, payload.email, payload.display_name, create=True, client_ip=client_ip(request))
    return _CHECK_EMAIL


@router.post("/forgot", status_code=202)
async def forgot_password(
    request: Request,
    payload: ForgotRequest,
    background: BackgroundTasks,
    _rl: None = Depends(enforce_auth_rate_limit),
):
    """Send the reset mail when the email has an account that can use it. Always the same answer."""
    _require_firebase_mode()
    await turnstile.require_human(request, payload.turnstile_token, action="forgot", fail_open=False)
    await auth_limits.hit("forgot_ip", auth_limits.source_key(client_ip(request)))
    if signin.ascii_email(payload.email) is not None:
        background.add_task(signin.request_password_setup, payload.email, None, create=False, client_ip=client_ip(request))
    return _CHECK_EMAIL


# ── Google ───────────────────────────────────────────────────────────────────

# Where the browser lands after the callback. Fixed on purpose: no parameter can change it.
_AFTER_SIGN_IN = "/"
_AFTER_FAILURE = "/#/signin?error=google"
_AFTER_CANCEL = "/#/signin?error=google_cancelled"
# An account already exists at this address and Google cannot vouch for the mailbox: sign in the way you did before.
_AFTER_USE_PASSWORD = "/#/signin?error=google_use_password"


def _require_google() -> None:
    if not settings.google_enabled:
        raise HTTPException(status_code=404, detail="Not found")


def _binder_cookie_args() -> dict:
    return dict(
        key=google_oidc.BINDER_COOKIE,
        httponly=True,
        secure=not settings.debug,
        samesite="lax",  # the callback is a top-level GET from Google, which Lax allows
        path="/api/v1/auth/google",
    )


@router.get("/google/start")
async def google_start(request: Request, _rl: None = Depends(enforce_auth_rate_limit)):
    """Send the browser to Google. No Turnstile here: it is a plain redirect that
    creates nothing, and the per-IP limit already applies. Turnstile stays on the
    routes that create accounts or send mail (register, forgot) and on login."""
    _require_google()
    await auth_limits.hit("google_start_ip", auth_limits.source_key(client_ip(request)))  # each start keeps a small record in Redis
    url, binder = await google_oidc.begin()
    response = RedirectResponse(url, status_code=302)
    response.set_cookie(value=binder, max_age=google_oidc.FLOW_TTL_SECONDS, **_binder_cookie_args())
    return response


@router.get("/google/callback")
async def google_callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
    db: AsyncSession = Depends(get_db),
    _rl: None = Depends(enforce_auth_rate_limit),
):
    _require_google()
    binder = request.cookies.get(google_oidc.BINDER_COOKIE)

    def finish(location: str) -> RedirectResponse:
        out = RedirectResponse(location, status_code=302)
        out.delete_cookie(key=google_oidc.BINDER_COOKIE, path="/api/v1/auth/google")
        return out

    try:
        if error:
            # The person said no at Google (or Google refused). Use up the flow, then go back to the sign-in screen.
            try:
                await google_oidc.discard_flow(state, binder)
            except google_oidc.GoogleSignInError:
                pass
            return finish(_AFTER_CANCEL if error == "access_denied" else _AFTER_FAILURE)
        identity = await google_oidc.complete(code, state, binder)
        user = await signin.google_sign_in(db, identity)
    except google_oidc.GoogleSignInError as exc:
        logger.info("google sign-in refused: %s", exc.code)
        return finish(_AFTER_FAILURE)
    except signin.SignInRefused as exc:
        logger.info("google sign-in refused: %s", exc.code)
        return finish(_AFTER_USE_PASSWORD if exc.code == "not_authoritative" else _AFTER_FAILURE)

    out = finish(_AFTER_SIGN_IN)
    old = request.cookies.get(settings.session_cookie_name)
    if old:
        await delete_session(old)
    token = await create_session(user["id"])
    _set_session_cookie(out, token)
    return out
