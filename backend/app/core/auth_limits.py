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
  attempt was refused before any password was checked). The count NEVER refuses by itself: there is no
  per-account lock, because a counter any sender can raise must not refuse the owner's correct password.
  Past LOGIN_STRICT_AFTER the login route asks for a fresh fail-closed Turnstile token (Firebase mode
  requires Turnstile, see settings.firebase_enabled) and adds a capped, growing delay. Only per-source
  limits answer 429 (they hurt the sender alone).
* ``claim_mail`` / ``release_mail`` are for MAIL. The slot is claimed atomically BEFORE the send, keyed
  by the EXACT address (each +tag or dotted Gmail address is its own account with its own mail). Every
  HARD (silent) limit is keyed by something an attacker cannot share with a victim:
    - one mail per exact address per MAIL_COOLDOWN_SECONDS (a mail stays valid far longer, so the owner
      who is skipped inside that window already holds a usable one);
    - 3 per hour per exact address across ALL senders (a link lives about an hour, so a mail sent inside the
      window is still valid when it resets and the owner, who reads that mailbox, holds it), and 10 per day per
      (source address, exact address) pair, so a stranger cannot leave the owner without a valid mail for the day;
    - a high per-address daily backstop that no honest owner reaches;
    - the source address's own hourly mail budget and its source PREFIX budget (IPv4 /24, IPv6 /48, a
      higher ceiling), reserved up front and given back when no mail goes;
    - per (source prefix, canonical mailbox) (+tags, Gmail dots and googlemail folded) an hourly and daily cap, and per
      canonical mailbox across ALL senders a higher one (15 an hour, 40 a day). Both apply ONLY to a variant address that
      is not itself an established account (an unproven shell counts): the exact address of an established account and
      the plain address are exempt, so variants can never use up the owner's allowance.
  The GLOBAL mail count is ALERT-ONLY: over MAIL_GLOBAL_ALERT an error is logged (once per 5 minutes) and
  nothing is refused, because a global fail-closed cap would let one flood stop mail for every owner.
  ``claim_new_account`` / ``release_new_account`` keep the same alert-only count for sign-ups.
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
# Past LOGIN_STRICT_AFTER the login route asks for a fail-closed human check and slows down. It never locks.
LOGIN_FAIL_EMAIL_WINDOW = 900
LOGIN_STRICT_AFTER = 5
# Per source address: past the limit that address gets a 429 (it only hurts the sender). 60 is high enough that
# a shared office address with a few typos does not reach it, low enough to stop a guessing script.
LOGIN_FAIL_IP = (60, 900)
# Past the threshold every try waits this much longer per extra failure, at most LOGIN_SLOW_MAX_STEPS steps.
LOGIN_SLOW_STEP = 0.5
LOGIN_SLOW_MAX_STEPS = 5

# Mail to one EXACT address: one per MAIL_COOLDOWN_SECONDS from anybody; 3 per hour from anybody; 10 per day per (source address, address) pair; and a backstop per address that only a distributed flood reaches.
MAIL_COOLDOWN_SECONDS = 120
ADDRESS_HOURLY = (3, 3600)
PAIR_DAILY = (10, 86400)
MAILBOX_DAILY_BACKSTOP = (50, 86400)
# Mails per source address (an IPv6 /64 counts as one) and hour, reserved before the send and given back if none goes.
MAIL_IP_BUDGET = (10, 3600)
# Mails per source prefix (IPv4 /24, IPv6 /48) and hour: higher than one address, so a hosting range cannot multiply it.
MAIL_PREFIX_BUDGET = (30, 3600)
# Mail to a VARIANT of a mailbox (a +tag or dotted Gmail address) that has no account of its own, per (source prefix, canonical mailbox).
CANONICAL_HOURLY = (5, 3600)
CANONICAL_DAILY = (15, 86400)
# The same variants counted per canonical mailbox across ALL senders, at a higher ceiling (silent; only non-established variants count).
CANONICAL_ALL_HOURLY = (15, 3600)
CANONICAL_ALL_DAILY = (40, 86400)
# All mails together, and all new accounts together: over these an ERROR is logged, nothing is refused.
MAIL_GLOBAL_ALERT = (3000, 3600)
NEW_ACCOUNT_GLOBAL_ALERT = (600, 3600)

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


def source_prefix(ip: str) -> str:
    """The wider key for the per-prefix mail budget: IPv4 /24, IPv6 /48 (an IPv4-mapped address counts as its IPv4)."""
    try:
        addr = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return ip or ""
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        else:
            return str(ipaddress.ip_network(f"{addr}/48", strict=False))
    return str(ipaddress.ip_network(f"{addr}/24", strict=False))


def _mail_key(kind: str, address: str) -> str:
    return f"authrl:{kind}:{_digest(address)}"


# KEYS: 1 recent-mail claim, 2 alarm marker, 3 global count (alert only), 4.. hard counters.
# ARGV: 1 cooldown, 2 alert limit, 3 global window, then (limit, window) per hard counter.
# Answers 1 (claimed), 0 (skip), 2 (claimed, and the global alert limit is passed for the first time in a
# while, so the caller logs it).
_CLAIM = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
local m = #KEYS - 3
for j = 1, m do
  if tonumber(redis.call('GET', KEYS[3 + j]) or '0') >= tonumber(ARGV[2 + 2 * j]) then return 0 end
end
redis.call('SET', KEYS[1], 1, 'EX', ARGV[1])
local g = redis.call('INCR', KEYS[3])
if g == 1 then redis.call('EXPIRE', KEYS[3], ARGV[3]) end
for j = 1, m do
  if redis.call('INCR', KEYS[3 + j]) == 1 then redis.call('EXPIRE', KEYS[3 + j], ARGV[3 + 2 * j]) end
end
if g > tonumber(ARGV[2]) and redis.call('SET', KEYS[2], 1, 'NX', 'EX', 300) then return 2 end
return 1
"""

_RELEASE = """
redis.call('DEL', KEYS[1])
for i = 2, #KEYS do
  if tonumber(redis.call('GET', KEYS[i]) or '0') > 1 then redis.call('DECR', KEYS[i]) else redis.call('DEL', KEYS[i]) end
end
return 1
"""


def _mail_counters(address: str, source_ip: str, variant_cap: bool) -> list[tuple[str, tuple[int, int]]]:
    """The hard counters one mail takes, as (key, (limit, window)). A source address that is unknown (every
    visitor would share it) is not counted on the prefix."""
    source = source_key(source_ip) or "-"
    counters = [
        (_mail_key("mail_addr_hour", address), ADDRESS_HOURLY),
        (_mail_key("mail_pair_day", f"{source}|{address}"), PAIR_DAILY),
        (_mail_key("mail_addr_day", address), MAILBOX_DAILY_BACKSTOP),
        (_mail_key("mail_ip", source), MAIL_IP_BUDGET),
    ]
    if source_ip and source_ip != "unknown":
        counters.append((_mail_key("mail_prefix", source_prefix(source_ip)), MAIL_PREFIX_BUDGET))
    if variant_cap:
        canonical = canonical_mailbox(address)
        # keyed per (source prefix, canonical mailbox): one sender can never spend an allowance another sender (or the owner) shares
        scope = f"{source_prefix(source_ip) if source_ip and source_ip != 'unknown' else '-'}|{canonical}"
        counters.append((_mail_key("mail_canon_hour", scope), CANONICAL_HOURLY))
        counters.append((_mail_key("mail_canon_day", scope), CANONICAL_DAILY))
        # across every sender: a spread-out farm cannot send unbounded mail to one mailbox
        counters.append((_mail_key("mail_canon_all_hour", canonical), CANONICAL_ALL_HOURLY))
        counters.append((_mail_key("mail_canon_all_day", canonical), CANONICAL_ALL_DAILY))
    return counters


async def claim_mail(address: str, source_ip: str = "", *, variant_cap: bool = False) -> bool:
    """Take the one mail slot for this EXACT address, atomically, before any work or send. False
    (skip silently) while a mail went out recently, when this source address (or its prefix) already asked
    for this address too often or used up its mail budget, when the address is over its high backstop, or,
    with ``variant_cap`` (a variant address that has no account of its own), when its canonical mailbox
    is over the variant cap for this source prefix. The global count only raises an alert. A True answer must be followed by
    release_mail (same arguments) unless the mail really went out."""
    address = address.strip().lower()
    counters = _mail_counters(address, source_ip, variant_cap)
    argv = [MAIL_COOLDOWN_SECONDS, MAIL_GLOBAL_ALERT[0], MAIL_GLOBAL_ALERT[1]] + [v for _, lim in counters for v in lim]
    keys = [_mail_key("mail_sent", address), "authrl:mail_global_alarm", "authrl:mail_global"] + [k for k, _ in counters]
    result = int(await get_redis().eval(_CLAIM, len(keys), *keys, *argv))
    if result == 2:
        logger.error(
            "mail volume passed the alert ceiling (%s mails in an hour); nothing is refused, check for abuse and the mail provider's quota",
            MAIL_GLOBAL_ALERT[0],
        )
    return result in (1, 2)


async def release_mail(address: str, source_ip: str = "", *, variant_cap: bool = False) -> None:
    """Give the slot back (and every count it took) because no mail went out, so the owner can retry at once."""
    address = address.strip().lower()
    keys = [_mail_key("mail_sent", address), "authrl:mail_global"] + [k for k, _ in _mail_counters(address, source_ip, variant_cap)]
    await get_redis().eval(_RELEASE, len(keys), *keys)


# ── new accounts made by the sign-up route (alert-only count) ─────────────────

_GIVE_BACK = """
for i = 1, #KEYS do
  if tonumber(redis.call('GET', KEYS[i]) or '0') > 1 then redis.call('DECR', KEYS[i]) else redis.call('DEL', KEYS[i]) end
end
return 1
"""

_ALERT_COUNT = """
local c = redis.call('INCR', KEYS[1])
if c == 1 then redis.call('EXPIRE', KEYS[1], ARGV[2]) end
if c > tonumber(ARGV[1]) and redis.call('SET', KEYS[2], 1, 'NX', 'EX', 300) then return 2 end
return 1
"""


async def claim_new_account(address: str) -> bool:
    """Count one new account made by the sign-up route. Always True: the global count only raises an alert
    (the per-mailbox cap on variants lives in claim_mail). Give the count back with release_new_account
    when no account was made."""
    limit, window = NEW_ACCOUNT_GLOBAL_ALERT
    result = int(await get_redis().eval(_ALERT_COUNT, 2, "authrl:new_account_global", "authrl:new_account_alarm", limit, window))
    if result == 2:
        logger.error("sign-up volume passed the alert ceiling (%s new accounts in an hour); nothing is refused, check for abuse", limit)
    return True


async def release_new_account(address: str) -> None:
    await get_redis().eval(_GIVE_BACK, 1, "authrl:new_account_global")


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
