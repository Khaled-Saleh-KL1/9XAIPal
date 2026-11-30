"""Extra Redis-backed limits for the sign-in routes, on top of the per-IP one in
app.api.deps.enforce_auth_rate_limit. These are keyed by a hash of the email
(or address plus email), so one mailbox cannot be mail-bombed through sign-up
or forgot-password and one account cannot be hammered from a handful of
addresses. The counter moves whether or not the email has an account, so a 429
never says anything about whether it does."""

import hashlib

from fastapi import HTTPException

from app.core.redis import get_redis

# bucket -> (hits, window seconds)
LIMITS = {
    "register_email": (3, 3600),
    "forgot_email": (3, 3600),
    "register_ip": (10, 3600),
    "forgot_ip": (10, 3600),
    "login_ip_email": (8, 300),
}


async def hit(bucket: str, identity: str) -> None:
    limit, window = LIMITS[bucket]
    digest = hashlib.sha256(identity.lower().encode()).hexdigest()[:32]
    key = f"authrl:{bucket}:{digest}"
    r = get_redis()
    count = await r.incr(key)
    if count == 1:
        await r.expire(key, window)
    if count > limit:
        ttl = await r.ttl(key)
        raise HTTPException(
            status_code=429,
            detail="Too many attempts — slow down and retry shortly.",
            headers={"Retry-After": str(max(1, ttl))},
        )
