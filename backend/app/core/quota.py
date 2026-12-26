"""Daily ceilings on work that costs the box or a paid provider, and one-at-a-time marks for heavy re-runs.

Each kind is counted per user and in total: sign-up is open, so a per-user count alone would grow with the number of
accounts. The numbers (app.core.config, ``<kind>_daily_per_user`` / ``<kind>_daily_total``) are far above what the
readers of this box do in a day; 0 turns one off."""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from app.core.config import settings
from app.core.redis import get_redis

DETAIL = {
    "ai": "The daily limit for AI answers is reached. It resets at midnight UTC.",
    "search": "The daily limit for web searches is reached. It resets at midnight UTC.",
}

# Check both counters first, so a refused call is counted in neither.
_SPEND = """
for i = 1, #KEYS do
  local limit = tonumber(ARGV[i + 1])
  if limit > 0 and tonumber(redis.call('GET', KEYS[i]) or '0') >= limit then return 0 end
end
for i = 1, #KEYS do
  if redis.call('INCR', KEYS[i]) == 1 then redis.call('EXPIRE', KEYS[i], ARGV[1]) end
end
return 1
"""


def keys_and_limits(kind: str, user_id) -> tuple[list[str], list[int]]:
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    return ([f"quota:{kind}:{day}:{user_id}", f"quota:{kind}:{day}:all"],
            [getattr(settings, f"{kind}_daily_per_user"), getattr(settings, f"{kind}_daily_total")])


def seconds_to_midnight() -> int:
    now = datetime.now(timezone.utc)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((tomorrow - now).total_seconds()))


async def take(kind: str, user_id) -> bool:
    keys, limits = keys_and_limits(kind, user_id)
    return bool(await get_redis().eval(_SPEND, len(keys), *keys, 2 * 86400, *limits))


async def spend(kind: str, user_id) -> None:
    """Count one call of ``kind`` for this user, or answer 429."""
    if not await take(kind, user_id):
        raise HTTPException(429, DETAIL[kind], headers={"Retry-After": str(seconds_to_midnight())})


async def first_request(action: str, subject, seconds: int) -> bool:
    """True when nobody asked for this action on this subject in the last ``seconds``."""
    return bool(await get_redis().set(f"rerun:{action}:{subject}", 1, nx=True, ex=seconds))


async def forget_request(action: str, subject) -> None:
    await get_redis().delete(f"rerun:{action}:{subject}")
