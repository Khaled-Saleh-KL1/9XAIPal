"""Daily ceilings on work that costs the box or a paid provider, and one-at-a-time marks for heavy re-runs.

Each kind is counted per user and in total: sign-up is open, so a per-user count alone would grow with the number of
accounts. The numbers (app.core.config, ``<kind>_daily_per_user`` / ``<kind>_daily_total``) are far above what the
readers of this box do in a day; 0 turns one off. A third of each total is kept for accounts older than
``quota_new_account_days``, so freshly made accounts cannot use it all up."""
from datetime import datetime, timedelta, timezone

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text

from app.core.config import settings
from app.core.redis import get_redis
from app.database.connection import async_session_factory

DETAIL = {
    "ai": "The daily limit for AI answers is reached. It resets at midnight UTC.",
    "search": "The daily limit for web searches is reached. It resets at midnight UTC.",
}

# Check both counters first, so a refused call is counted in neither.
_SPEND = """
local cost = tonumber(ARGV[2])
for i = 1, #KEYS do
  local limit = tonumber(ARGV[i + 2])
  if limit > 0 and tonumber(redis.call('GET', KEYS[i]) or '0') + cost > limit then return 0 end
end
for i = 1, #KEYS do
  if redis.call('INCRBY', KEYS[i], cost) == cost then redis.call('EXPIRE', KEYS[i], ARGV[1]) end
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


def cost_of(pages: int | None) -> int:
    """What a run over a whole document counts as: model calls grow with its length. Capped, so the longest book can
    still be run a few times a day."""
    return min(100, 1 + (pages or 0) // 10)


async def _established(user_id) -> bool:
    try:
        user = UUID(str(user_id))
    except ValueError:
        return False
    async with async_session_factory() as db:
        return bool(await db.scalar(
            text("SELECT created_at < now() - make_interval(days => :days) FROM users WHERE id = :id"),
            {"days": settings.quota_new_account_days, "id": user}))


async def take(kind: str, user_id, cost: int = 1) -> bool:
    keys, (per_user, total) = keys_and_limits(kind, user_id)

    async def count(ceiling: int) -> bool:
        return bool(await get_redis().eval(_SPEND, len(keys), *keys, 2 * 86400, cost, per_user, ceiling))

    if await count(total - total // 3):
        return True
    # Only now is the account looked up: the reserved third is near.
    return await _established(user_id) and await count(total)


async def exhausted(kind: str, user_id) -> bool:
    """Whether the next call would be refused, without counting anything: for work that costs before it is counted."""
    keys, (per_user, total) = keys_and_limits(kind, user_id)
    mine, everyone = [int(n or 0) for n in await get_redis().mget(keys)]
    if per_user and mine >= per_user:
        return True
    if not total or everyone < total - total // 3:
        return False
    return everyone >= total or not await _established(user_id)


async def spend(kind: str, user_id, cost: int = 1) -> None:
    """Count one call of ``kind`` for this user, or answer 429."""
    if not await take(kind, user_id, cost):
        raise HTTPException(429, DETAIL[kind], headers={"Retry-After": str(seconds_to_midnight())})


async def first_request(action: str, subject, seconds: int) -> bool:
    """True when nobody asked for this action on this subject in the last ``seconds``."""
    return bool(await get_redis().set(f"rerun:{action}:{subject}", 1, nx=True, ex=seconds))


async def forget_request(action: str, subject) -> None:
    await get_redis().delete(f"rerun:{action}:{subject}")
