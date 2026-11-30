"""Extra Redis-backed limits for the sign-in routes, on top of the per-IP one in
app.api.deps.enforce_auth_rate_limit.

Two kinds, on purpose:

* ``hit`` is a quota keyed by a hash of an address or an address plus an email.
  Over the quota it answers 429. It is used for things that only hurt the sender
  (sign-in guesses, mail requests from one address). The counter moves whether or
  not the email has an account, so a 429 never says anything about whether it does.
* ``cooling`` / ``start_cooldown`` is for MAIL to one mailbox. A third party who
  only knows an email must not be able to use up a victim's right to ask for a
  reset mail, so there is never a 429 for it: while a mail was sent recently the
  request is answered like any other and quietly does nothing (the owner already
  holds a valid mail). ``mail_budget`` is a global hourly brake on sends, also silent.

The counters are updated by one Lua call so the expiry can never be lost between two commands.
"""

import hashlib

from fastapi import HTTPException

from app.core.redis import get_redis

# bucket -> (hits, window seconds)
LIMITS = {
    "register_ip": (10, 3600),
    "forgot_ip": (10, 3600),
    "login_ip_email": (8, 300),
    # Any address: one account cannot be guessed at from many addresses, and our own
    # limit trips before Firebase's per-account throttle does.
    "login_email": (10, 900),
    "google_start_ip": (5, 60),
}

# A mail to one (canonical) mailbox: one per this many seconds.
MAIL_COOLDOWN_SECONDS = 120
# Mails sent by sign-up and forgot-password together, per hour, whatever the mailbox.
MAIL_BUDGET = (500, 3600)

_COUNT = """
local c = redis.call('INCR', KEYS[1])
if c == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return {c, redis.call('TTL', KEYS[1])}
"""


def _digest(value: str) -> str:
    return hashlib.sha256(value.lower().encode()).hexdigest()[:32]


async def _count(key: str, window: int) -> tuple[int, int]:
    count, ttl = await get_redis().eval(_COUNT, 1, key, window)
    return int(count), int(ttl)


GENERIC_DETAIL = "Too many attempts — slow down and retry shortly."


async def hit(bucket: str, identity: str, detail: str = GENERIC_DETAIL) -> None:
    limit, window = LIMITS[bucket]
    count, ttl = await _count(f"authrl:{bucket}:{_digest(identity)}", window)
    if count > limit:
        raise HTTPException(
            status_code=429,
            detail=detail,
            headers={"Retry-After": str(max(1, ttl))},
        )


def canonical_mailbox(email: str) -> str:
    """One key for the addresses that reach the same mailbox, so +tags and dots
    cannot multiply a quota. Used for rate keys only, never to identify an account."""
    local, _, domain = email.strip().lower().partition("@")
    local = local.split("+", 1)[0]
    if domain == "googlemail.com":
        domain = "gmail.com"
    if domain == "gmail.com":
        local = local.replace(".", "")
    return f"{local}@{domain}"


async def cooling(email: str) -> bool:
    """True while a mail went to this mailbox in the last MAIL_COOLDOWN_SECONDS."""
    return bool(await get_redis().exists(f"authrl:mail_sent:{_digest(canonical_mailbox(email))}"))


async def start_cooldown(email: str) -> None:
    await get_redis().set(f"authrl:mail_sent:{_digest(canonical_mailbox(email))}", 1, ex=MAIL_COOLDOWN_SECONDS)


async def mail_budget_left() -> bool:
    """Spend one unit of the global hourly mail budget; False once it is used up."""
    limit, window = MAIL_BUDGET
    count, _ = await _count("authrl:mail_global", window)
    return count <= limit
