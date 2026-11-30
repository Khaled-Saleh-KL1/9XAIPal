"""Auth endpoints: signup (open), login, logout, and /me.

Session is a Redis-backed opaque token in an httponly cookie — see
app.core.auth. The SameSite mode is deployment-configurable: hosted SPA/API
pairs on different sites require `none` plus HTTPS, while the default `lax`
keeps same-site and local deployments protected. JSON POSTs require a CORS
preflight, and CORSMiddleware only allows explicit configured origins.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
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
from app.core import capacity, turnstile
from app.core.config import settings
from app.database.repositories import users as user_repo
from app.schemas.auth import SignupRequest, LoginRequest, UserResponse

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
    off so the widget only appears when the backend will really check it."""
    return {"turnstile_site_key": (settings.turnstile_site_key or None) if turnstile.enabled() else None}


@router.post("/signup", response_model=UserResponse, status_code=201)
async def signup(
    request: Request,
    payload: SignupRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    _rl: None = Depends(enforce_auth_rate_limit),
):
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
    db: AsyncSession = Depends(get_db),
    _rl: None = Depends(enforce_auth_rate_limit),
):
    # Open on a Cloudflare outage, because the per-IP limit above has already
    # run and the password is still verified below: see app.core.turnstile.
    await turnstile.require_human(request, payload.turnstile_token, action="login", fail_open=True)
    user = await user_repo.get_user_by_email(db, payload.email)
    # Verify against the real hash when the user exists, or a dummy hash when
    # they don't — always doing a real Argon2 verify either way, so "no such
    # account" and "wrong password" take similar time and neither discloses
    # whether the email is registered.
    ok = verify_password_timing_safe(payload.password, user["password_hash"] if user else None)
    if not user or not ok:
        raise HTTPException(status_code=401, detail="Invalid email or password")

    token = await create_session(user["id"])
    _set_session_cookie(response, token)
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
