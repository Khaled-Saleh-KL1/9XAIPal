"""Extra Redis-backed limits for the sign-in routes, on top of the per-IP one in
app.api.deps.enforce_auth_rate_limit.

The rule behind all of it: somebody who only knows an email address must never be able to spend a
limit that the owner of that address needs. Every limit is therefore either paid for by the sender
(keyed by the sender's own address, grouped by /64 for IPv6, see ``source_key``) or is so high that
only a distributed flood reaches it.

* ``hit`` is a quota keyed by a hash of a source address, or a source address plus an email.
  Over the quota it answers 429. It hurts nobody but the sender.
* Failed password sign-ins are counted per account (``begin_login_attempt`` counts the attempt up
  front and atomically, ``clear`` resets it on success, ``refund_login_attempt`` takes it back when the
  attempt was refused before any password was checked). The count never refuses by itself while a human
  check can be asked for: the login route asks for a fail-closed Turnstile token past LOGIN_STRICT_AFTER,
  and only when Turnstile is NOT configured does it refuse sign-in for that account past LOGIN_LOCK_AFTER,
  for the rest of the window (the owner uses Forgot password; a documented residual).
* ``claim_mail`` / ``release_mail`` are for MAIL. The slot is claimed atomically BEFORE the send, keyed
  by the EXACT address (each +tag or dotted Gmail address is its own account with its own mail):
    - one mail per exact address per MAIL_COOLDOWN_SECONDS (a mail stays valid far longer, so the owner
      who is skipped inside that window already holds a usable one);
    - 3 per hour and 10 per day per (source address, exact address) pair: what a sender spends is the
      sender's own, never the owner's;
    - a high per-address daily backstop that no honest owner reaches;
    - the source address's own hourly mail budget (reserved up front, given back when no mail goes);
    - a global hourly hard ceiling, high enough that normal use and one attacker never reach it, that
      fails CLOSED (silent skip plus an error log) so a distributed flood still stops.
  ``claim_new_account`` / ``release_new_account`` give the same two global and per-mailbox brakes to the
  sign-up route's creation of new accounts.
  Nothing here ever answers an error for mail: a skipped request gets the same generic answer.

Every counter is moved by one Lua call so its expiry can never be lost between two commands and
concurrent requests cannot overshoot a limit.
"""

import hashlib
import ipaddress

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

# FAILED password sign-ins, counted per account (the count moves for unknown emails too, so nothing is revealed).
# Past LOGIN_STRICT_AFTER the login route asks for a fail-closed human check and slows down. With no human check
# configured, past LOGIN_LOCK_AFTER it refuses password sign-in for that account until the window runs out.
LOGIN_FAIL_EMAIL_WINDOW = 900
LOGIN_STRICT_AFTER = 5
LOGIN_LOCK_AFTER = 30
# Per source address: past the limit that address gets a 429 (it only hurts the sender). 60 is high enough that
# a shared office address with a few typos does not reach it, low enough to stop a guessing script.
LOGIN_FAIL_IP = (60, 900)
# Past the threshold every try waits this much longer per extra failure, at most LOGIN_SLOW_MAX_STEPS steps.
LOGIN_SLOW_STEP = 0.5
LOGIN_SLOW_MAX_STEPS = 5

# Mail to one EXACT address: one per MAIL_COOLDOWN_SECONDS from anybody; per (source address, address) pair 3 per
# hour and 10 per day; and a backstop per address that only a distributed flood reaches.
MAIL_COOLDOWN_SECONDS = 120
PAIR_HOURLY = (3, 3600)
PAIR_DAILY = (10, 86400)
MAILBOX_DAILY_BACKSTOP = (50, 86400)
# Mails per source address (an IPv6 /64 counts as one) and hour, reserved before the send and given back if none goes.
MAIL_IP_BUDGET = (10, 3600)
# All mails together: over this the claim fails closed and an error is logged.
MAIL_GLOBAL_HARD = (3000, 3600)
# New accounts made by the sign-up route: all together per hour, and per canonical mailbox (+tags and Gmail dots)
# for addresses that are a variant of it (the plain address is never held back by it).
NEW_ACCOUNT_GLOBAL_HARD = (600, 3600)
VARIANT_CREATE_PER_MAILBOX = (5, 3600)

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


def source_key(ip: str) -> str:
    """The key an address is counted under: an IPv6 address stands for its whole /64 (one customer
    holds that much), an IPv4-mapped IPv6 address for its IPv4 address, anything else is kept as is."""
    try:
        addr = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return ip or ""
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)


def _mail_key(kind: str, address: str) -> str:
    return f"authrl:{kind}:{_digest(address)}"


# KEYS: 1 recent-mail claim, 2 pair hour, 3 pair day, 4 address day, 5 source budget, 6 global, 7 alarm marker.
# ARGV: cooldown, then (limit, window) for keys 2 to 6. Answers 1 (claimed), 0 (skip), 2 (global ceiling, first
# time in a while, so the caller logs it), 3 (global ceiling again).
_CLAIM = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
for i = 2, 5 do
  if tonumber(redis.call('GET', KEYS[i]) or '0') >= tonumber(ARGV[2 * i - 2]) then return 0 end
end
if tonumber(redis.call('GET', KEYS[6]) or '0') >= tonumber(ARGV[10]) then
  if redis.call('SET', KEYS[7], 1, 'NX', 'EX', 300) then return 2 end
  return 3
end
redis.call('SET', KEYS[1], 1, 'EX', ARGV[1])
for i = 2, 6 do
  if redis.call('INCR', KEYS[i]) == 1 then redis.call('EXPIRE', KEYS[i], ARGV[2 * i - 1]) end
end
return 1
"""

_RELEASE = """
redis.call('DEL', KEYS[1])
for i = 2, 6 do
  if tonumber(redis.call('GET', KEYS[i]) or '0') > 1 then redis.call('DECR', KEYS[i]) else redis.call('DEL', KEYS[i]) end
end
return 1
"""


def _mail_keys(address: str, source_ip: str) -> list[str]:
    source = source_key(source_ip) or "-"
    return [
        _mail_key("mail_sent", address),
        _mail_key("mail_pair_hour", f"{source}|{address}"),
        _mail_key("mail_pair_day", f"{source}|{address}"),
        _mail_key("mail_addr_day", address),
        _mail_key("mail_ip", source),
        "authrl:mail_global",
        "authrl:mail_global_alarm",
    ]


async def claim_mail(address: str, source_ip: str = "") -> bool:
    """Take the one mail slot for this EXACT address, atomically, before any work or send. False
    (skip silently) while a mail went out recently, when this source address already asked for this
    address too often or used up its own mail budget, when the address is over its high backstop, or
    when the global ceiling is reached. A True answer must be followed by release_mail unless the mail
    really went out."""
    address = address.strip().lower()
    limits = (PAIR_HOURLY, PAIR_DAILY, MAILBOX_DAILY_BACKSTOP, MAIL_IP_BUDGET, MAIL_GLOBAL_HARD)
    argv = [MAIL_COOLDOWN_SECONDS] + [v for pair in limits for v in pair]
    result = int(await get_redis().eval(_CLAIM, 7, *_mail_keys(address, source_ip), *argv))
    if result == 2:
        logger.error(
            "mail volume reached the hard ceiling (%s mails in an hour): new mails are skipped until it drops; check for abuse",
            MAIL_GLOBAL_HARD[0],
        )
    return result == 1


async def release_mail(address: str, source_ip: str = "") -> None:
    """Give the slot back (and every count it took) because no mail went out, so the owner can retry at once."""
    await get_redis().eval(_RELEASE, 6, *_mail_keys(address.strip().lower(), source_ip)[:6])


# ── new accounts made by the sign-up route ────────────────────────────────────

_RESERVE = """
for i = 1, #KEYS do
  if tonumber(redis.call('GET', KEYS[i]) or '0') >= tonumber(ARGV[2 * i - 1]) then return 0 end
end
for i = 1, #KEYS do
  if redis.call('INCR', KEYS[i]) == 1 then redis.call('EXPIRE', KEYS[i], ARGV[2 * i]) end
end
return 1
"""

_GIVE_BACK = """
for i = 1, #KEYS do
  if tonumber(redis.call('GET', KEYS[i]) or '0') > 1 then redis.call('DECR', KEYS[i]) else redis.call('DEL', KEYS[i]) end
end
return 1
"""


def _new_account_keys(address: str) -> tuple[list[str], list[tuple[int, int]]]:
    keys, limits = ["authrl:new_account_global"], [NEW_ACCOUNT_GLOBAL_HARD]
    canonical = canonical_mailbox(address)
    if address.strip().lower() != canonical:   # only a variant counts against its mailbox: the plain address never does
        keys.append(_mail_key("new_variant", canonical))
        limits.append(VARIANT_CREATE_PER_MAILBOX)
    return keys, limits


async def claim_new_account(address: str) -> bool:
    """Reserve the right to make one new account for this address (atomic). Give it back with
    release_new_account when no account was made."""
    keys, limits = _new_account_keys(address)
    ok = int(await get_redis().eval(_RESERVE, len(keys), *keys, *[v for pair in limits for v in pair]))
    if not ok:
        logger.warning("new account skipped: a sign-up ceiling is reached")
    return ok == 1


async def release_new_account(address: str) -> None:
    keys, _ = _new_account_keys(address)
    await get_redis().eval(_GIVE_BACK, len(keys), *keys)


# ── failed sign-ins (never a reason to refuse correct credentials while a human check is possible) ──


async def peek(bucket: str, identity: str) -> int:
    """How many failures are recorded for this identity in the bucket's window."""
    return int(await get_redis().get(f"authrl:{bucket}:{_digest(identity)}") or 0)


async def record_failure(bucket: str, identity: str, window: int) -> None:
    await _count(f"authrl:{bucket}:{_digest(identity)}", window)


async def clear(bucket: str, identity: str) -> None:
    await get_redis().delete(f"authrl:{bucket}:{_digest(identity)}")


async def begin_login_attempt(email: str) -> int:
    """Count one password attempt for this account up front (atomic, so the threshold holds under concurrency)
    and answer the count including this attempt. A success calls clear; an attempt refused before any password
    was checked calls refund_login_attempt."""
    count, _ = await _count(f"authrl:login_fail_email:{_digest(email)}", LOGIN_FAIL_EMAIL_WINDOW)
    return count


async def refund_login_attempt(email: str) -> None:
    await get_redis().eval(_GIVE_BACK, 1, f"authrl:login_fail_email:{_digest(email)}")


async def refuse_if_failing(source_ip: str, detail: str = GENERIC_DETAIL) -> None:
    """429 for a source address that has had LOGIN_FAIL_IP failed sign-ins in the window: it only hurts that sender.
    An unknown address (every user would share it) is never counted or refused."""
    if not source_ip or source_ip == "unknown":
        return
    limit, window = LOGIN_FAIL_IP
    key = f"authrl:login_fail_ip:{_digest(source_key(source_ip))}"
    if int(await get_redis().get(key) or 0) >= limit:
        ttl = int(await get_redis().ttl(key))
        raise HTTPException(status_code=429, detail=detail, headers={"Retry-After": str(max(1, ttl))})


async def record_login_failure(source_ip: str) -> None:
    """Count one REFUSED sign-in (a wrong password, an unknown email, a closed account alike) for the sender."""
    if not source_ip or source_ip == "unknown":
        return
    await record_failure("login_fail_ip", source_key(source_ip), LOGIN_FAIL_IP[1])
