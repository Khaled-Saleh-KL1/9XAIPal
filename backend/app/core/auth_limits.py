"""Extra Redis-backed limits for the sign-in routes, on top of the per-IP one in
app.api.deps.enforce_auth_rate_limit.

Three kinds, on purpose:

* ``hit`` is a quota keyed by a hash of an address or an address plus an email.
  Over the quota it answers 429. It is used only for things that hurt nobody but the
  sender (a per-address or per-address-plus-email quota). There is NO per-email 429 for
  sign-in: it would let anybody lock a victim out of the right password.
* ``peek`` / ``record_failure`` / ``clear`` count FAILED sign-ins per email, without ever
  refusing: the login route reads the count and slows down or asks for a stricter human
  check, but a correct password with that check always gets in.
* ``claim_mail`` / ``release_mail`` are for MAIL to one mailbox. A third party who only
  knows an email must not be able to use up a victim's right to ask for a reset mail, so
  there is never a 429 for it. The slot is claimed atomically BEFORE the send (a Redis
  SET NX), keyed by the EXACT address, because each +tag or dotted Gmail address is its own
  account with its own mail. A silent per-mailbox cap (hour and day) and a generous ceiling
  per canonical mailbox (so +tag farms cannot multiply the cap) are checked in the same
  Lua call. ``mail_allowed`` / ``mail_sent`` keep a per-source-address budget that is spent
  only after a send succeeded, plus a global figure that only raises an alarm.

The counters are updated by one Lua call so the expiry can never be lost between two commands.
"""

import hashlib

from fastapi import HTTPException

from app.core.logging import get_logger
from app.core.redis import get_redis

logger = get_logger(__name__)

# bucket -> (hits, window seconds)
LIMITS = {
    "register_ip": (10, 3600),
    "forgot_ip": (10, 3600),
    "login_ip_email": (8, 300),
    "google_start_ip": (5, 60),
}

# FAILED sign-ins (counted only when refused, never refusing by themselves).
# Per email, from any address: past LOGIN_STRICT_AFTER failures in the window the login route asks for a
# fail-closed human check and slows down. Per address: past the limit that address gets a 429 (it only hurts the sender).
LOGIN_FAIL_EMAIL_WINDOW = 900
LOGIN_STRICT_AFTER = 5
LOGIN_FAIL_IP = (30, 900)
# Past the threshold every try waits this much longer per extra failure, at most LOGIN_SLOW_MAX_STEPS steps.
LOGIN_SLOW_STEP = 0.5
LOGIN_SLOW_MAX_STEPS = 5

# A mail to one EXACT address: one per this many seconds, 3 per hour and 10 per day (silent skips, never an error).
MAIL_COOLDOWN_SECONDS = 120
MAILBOX_HOURLY = (3, 3600)
MAILBOX_DAILY = (10, 86400)
# All the addresses that reach one mailbox (+tags, Gmail dots): a high ceiling only a farm can reach.
CANONICAL_HOURLY = (30, 3600)
# Mails per source address and hour, spent only after a send succeeded (silent skip over it).
MAIL_IP_BUDGET = (10, 3600)
# All mails together: crossing it only logs an error (an alarm), it never refuses anything.
MAIL_GLOBAL_ALERT = (2000, 3600)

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


def _mail_key(kind: str, address: str) -> str:
    return f"authrl:{kind}:{_digest(address)}"


_CLAIM = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
if tonumber(redis.call('GET', KEYS[2]) or '0') >= tonumber(ARGV[2]) then return 0 end
if tonumber(redis.call('GET', KEYS[3]) or '0') >= tonumber(ARGV[4]) then return 0 end
if tonumber(redis.call('GET', KEYS[4]) or '0') >= tonumber(ARGV[6]) then return 0 end
redis.call('SET', KEYS[1], 1, 'EX', ARGV[1])
for i = 2, 4 do
  if redis.call('INCR', KEYS[i]) == 1 then redis.call('EXPIRE', KEYS[i], ARGV[2 * i - 1]) end
end
return 1
"""

_RELEASE = """
redis.call('DEL', KEYS[1])
for i = 2, 4 do
  if tonumber(redis.call('GET', KEYS[i]) or '0') > 1 then redis.call('DECR', KEYS[i]) else redis.call('DEL', KEYS[i]) end
end
return 1
"""


def _mail_keys(address: str) -> list[str]:
    return [
        _mail_key("mail_sent", address),
        _mail_key("mail_hour", address),
        _mail_key("mail_day", address),
        _mail_key("mail_canon", canonical_mailbox(address)),
    ]


async def claim_mail(address: str) -> bool:
    """Take the one mail slot for this EXACT address, atomically, before any work or send. False
    (skip silently) while a mail went out recently or the address is over its hourly or daily cap,
    or its canonical mailbox over the ceiling. A True answer must be followed by release_mail
    unless the mail really went out."""
    address = address.strip().lower()
    result = await get_redis().eval(
        _CLAIM, 4, *_mail_keys(address),
        MAIL_COOLDOWN_SECONDS, MAILBOX_HOURLY[0], MAILBOX_HOURLY[1], MAILBOX_DAILY[0], MAILBOX_DAILY[1],
        CANONICAL_HOURLY[0], CANONICAL_HOURLY[1],
    )
    return int(result) == 1


async def release_mail(address: str) -> None:
    """Give the slot back (and the counts it took) because no mail went out, so the owner can retry at once."""
    await get_redis().eval(_RELEASE, 4, *_mail_keys(address.strip().lower()))


async def mail_allowed(source_ip: str) -> bool:
    """Whether this source address may still cause a mail this hour. Reads only: the unit is spent by mail_sent."""
    if not source_ip:
        return True
    raw = await get_redis().get(_mail_key("mail_ip", source_ip))
    return int(raw or 0) < MAIL_IP_BUDGET[0]


async def mail_sent(source_ip: str) -> None:
    """Spend one unit of the source address's budget and of the global figure, after a send succeeded."""
    if source_ip:
        await _count(_mail_key("mail_ip", source_ip), MAIL_IP_BUDGET[1])
    limit, window = MAIL_GLOBAL_ALERT
    count, _ = await _count("authrl:mail_global", window)
    if count > limit and (count - limit) % 50 == 1:
        logger.error("mail volume is above the expected ceiling (%s mails in the last hour): check for abuse", count)


# ── failed sign-ins (never a reason to refuse correct credentials) ────────────


async def peek(bucket: str, identity: str) -> int:
    """How many failures are recorded for this identity in the bucket's window."""
    return int(await get_redis().get(f"authrl:{bucket}:{_digest(identity)}") or 0)


async def record_failure(bucket: str, identity: str, window: int) -> None:
    await _count(f"authrl:{bucket}:{_digest(identity)}", window)


async def clear(bucket: str, identity: str) -> None:
    await get_redis().delete(f"authrl:{bucket}:{_digest(identity)}")


async def refuse_if_failing(source_ip: str, detail: str = GENERIC_DETAIL) -> None:
    """429 for a source address that has had LOGIN_FAIL_IP failed sign-ins in the window: it only hurts that sender."""
    limit, window = LOGIN_FAIL_IP
    key = f"authrl:login_fail_ip:{_digest(source_ip)}"
    if int(await get_redis().get(key) or 0) >= limit:
        ttl = int(await get_redis().ttl(key))
        raise HTTPException(status_code=429, detail=detail, headers={"Retry-After": str(max(1, ttl))})


async def record_login_failure(source_ip: str, email: str) -> None:
    """Count one REFUSED sign-in (a wrong password, an unknown email, a closed account alike) for the email and the sender."""
    await record_failure("login_fail_email", email, LOGIN_FAIL_EMAIL_WINDOW)
    await record_failure("login_fail_ip", source_ip, LOGIN_FAIL_IP[1])
