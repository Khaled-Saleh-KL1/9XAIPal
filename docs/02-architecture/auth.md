# Auth: sessions, signup, and per-user data isolation

## v3 public content and confirmation ownership

The public landing page and generated `/about.html`, sitemap and AI reference file
contain biography/program/product facts. They do not contain user documents and do
not require a session. Generated robots rules are crawl preferences, not access control;
the ownership checks documented below still protect library data.

`POST /api/v1/papers/{id}/arabic-writing-style` is owner-authenticated and locks that
owner's document and latest job before confirming/requeueing. A missing or another
user's document returns 404. See [the API contract](../03-reference/api.md#post-paperspaper_idarabic-writing-style).

> **What this is:** how a request becomes "logged in as user X", how signup works, how the site
> caps concurrent usage, and how every other table in the app scopes itself to one user.
>
> **How to read it:** §1 signup/login/logout → §2 the session → §3 per-user data isolation →
> §4 capacity: the waiting room → §5 sharp edges → §6 Firebase and Google sign-in (optional).
>
> **Owns:** session mechanics, password handling, the concurrent-user capacity cap, the
> ownership-scoping pattern used by every other resource.
> **Does not own:** the `users` table's columns ([database-schema.md](../03-reference/database-schema.md)),
> the `MAX_ACTIVE_USERS` / `ACTIVE_WINDOW_SECONDS` / `SESSION_*` env vars
> ([configuration.md](../03-reference/configuration.md)),
> exact request/response shapes ([api.md](../03-reference/api.md)).
>
> **Status:** current · **Last verified:** 2026-09-01 against
> [`core/auth.py`](../../backend/app/core/auth.py),
> [`core/capacity.py`](../../backend/app/core/capacity.py),
> [`api/deps.py`](../../backend/app/api/deps.py), and
> [`endpoints/auth.py`](../../backend/app/api/v1/endpoints/auth.py) (`feat/open-signup-capacity-limits`)
> **Verify with:** `cd backend && pytest tests/test_auth_http.py tests/test_ownership.py tests/test_capacity.py -v`

---

## Invariants

1. Every route except `/health` and `/auth/*` itself requires a valid session: enforced by the
   `get_current_user` dependency, not by convention.
2. A request for a resource the caller doesn't own **404s**, never 403: a 403 would confirm the
   resource exists, just not to you. `get_current_user` only establishes *who is asking*; ownership
   is a separate check at the point each resource is loaded.
3. The session is a random opaque token, never a JWT or anything the client can decode or forge.
   Redis holds the only mapping from token → user.
4. Password comparisons and "does this email exist" never differ in observable timing.

---

## 1. Signup, login, logout

```text
POST /auth/signup                          POST /auth/login
  │                                           │
  ▼                                           ▼
email already registered?              get_user_by_email(email)
  │yes → 409 "unable to create              │
  │      account with these details"        ▼
  │no                                verify_password_timing_safe(
  ▼                                     password,
create_user(email, hash_password(pw))    user.password_hash if user else None
  │                                     )        ── real Argon2 verify either way,
  ▼                                               against a precomputed dummy hash
touch_and_check_admission(user.id)               when the email doesn't exist
  │                                           │
  ▼                                     user found AND password ok?
create_session(user.id)  ◄─────────────────────┤no → 401 "Invalid email or password"
  │                                           │yes
  ▼                                           ▼
Set-Cookie: 9xaipal_session=<token>;    touch_and_check_admission(user.id)
  httponly; samesite=lax;                     │
  secure=not DEBUG                            ▼
                                         create_session(user.id) ──► Set-Cookie (as left)
```

### (rendered)

```mermaid
%%{init: {'themeVariables': {'fontFamily': 'ui-monospace, SFMono-Regular, Menlo, monospace', 'lineColor': '#8b949e'}}}%%
flowchart TD
    SU[POST /auth/signup] --> DUP{{email already registered?}}
    DUP -->|yes| E409[/"409 — generic wording,<br/>doesn't confirm the email exists"/]
    DUP -->|no| CU[create_user<br/>hash_password: Argon2id]
    CU --> ADM

    LI[POST /auth/login] --> LOOK[get_user_by_email]
    LOOK --> VER[verify_password_timing_safe<br/>real hash, or dummy hash if no such user]
    VER --> OK{{found AND matches?}}
    OK -->|no| E401[/401 — same message either way/]
    OK -->|yes| ADM[touch_and_check_admission]
    ADM --> CS[create_session]

    CS --> COOKIE["Set-Cookie: 9xaipal_session=&lt;token&gt;<br/>httponly · samesite=lax · secure=not DEBUG"]

    classDef owned stroke:#3b82f6,stroke-width:2px
    classDef bad stroke:#ef4444,stroke-width:2px
    class CU,CS,LOOK,VER,ADM owned
    class E409,E401 bad
```

Signup is open to anyone — there's no gate on account *creation* beyond the email not already
being registered. The 409 for a duplicate email is deliberately generic ("unable to create an
account with these details") rather than "email already registered": with signup public, the old
specific wording would let anyone farm which emails have accounts on the site just by trying to
sign up with them. `create_session` runs unconditionally on both signup and login —
`touch_and_check_admission` (§4) never blocks getting a session, only whether the account counts
as one of the `MAX_ACTIVE_USERS` concurrently-active slots; a fresh signup can land straight in
the waiting room if the site's already at capacity.

Passwords are hashed with Argon2id (`argon2-cffi`'s `PasswordHasher`, default parameters).
`login`'s "no such account" and "wrong password" paths are deliberately indistinguishable: a
precomputed dummy hash (`_DUMMY_HASH`, hashed once at import time) stands in for a real one when
the email isn't found, so both paths pay the same real Argon2 verify cost and take similar wall
time. Skipping the verify for an unknown email would make lookups measurably faster than wrong
passwords, a timing side-channel that discloses which emails are registered.

`logout` (`POST /auth/logout`) is idempotent: no session, or an already-expired one, still
succeeds; it also calls `capacity.release(user_id)` so the freed slot is available to the waiting
queue immediately, not after the 5-minute idle window (§4). `GET /auth/me` needs no auth at all:
the frontend calls it once on load, and then polls it while queued, to find out whether anyone is
logged in and whether they're currently admitted
(`{"user": <UserResponse> | null, "admitted": bool, "queue_position": int | null}`).

---

## 2. The session

Redis-backed opaque token, not a signed cookie (JWT-style). [`core/auth.py`](../../backend/app/core/auth.py):

```python
token = secrets.token_urlsafe(32)                      # 256 bits, unguessable
redis.set(f"session:{token}", json({"user_id": ..., "created_at": ...}), ex=SESSION_TTL_SECONDS)
```

⚠ **Why opaque-and-server-side instead of a signed cookie.** A signed cookie needs no storage and
no lookup, but it can't be revoked short of rotating the signing secret, which logs out every
user at once. Redis is already a hard dependency (Celery's broker), so an opaque token costs zero
new infrastructure and buys real server-side revocation: `delete_session` removes exactly one
key, exactly one user, immediately.

**Sliding TTL.** `get_session_user_id` refreshes the key's expiry (`EXPIRE`) on every lookup, so
an active user is never logged out mid-session: only `SESSION_TTL_SECONDS` (default 30 days) of
*inactivity* expires it.

**Cookie flags:** `httponly` (no JS access, defeats a whole class of XSS-driven token theft),
`samesite=lax`, `secure=not settings.debug`. The `secure=not debug` inversion matters for local
testing: a plain-HTTP test client (or `httpx.ASGITransport` in pytest) can't see a `Secure`
cookie, so tests need `DEBUG=true` the same way a non-TLS dev server does, not a workaround, the
correct behavior for a non-TLS target.

`SameSite=Lax` is sufficient here without a separate CSRF token: `/auth/*` and every mutating
route are JSON POSTs with a non-simple `Content-Type`, so a cross-origin request needs a CORS
preflight first, and `CORSMiddleware` never allows a wildcard origin alongside
`allow_credentials=True`. If `CORS_ORIGINS` is ever loosened to something broader, this reasoning
needs revisiting.

`lax` is the default, not the only option: `SESSION_COOKIE_SAMESITE` (`lax` | `strict` | `none`)
exists for a hosted SPA on a different *site* from the API, where `Lax` would never send the cookie
on a fetch at all ([docs/issues/013](../issues/013-cross-origin-frontend-mode-cannot-stay-authenticated.md)).
`none` needs `Secure`, which `DEBUG=false` already supplies. The production deployment is
same-origin (nginx serves the SPA and proxies `/api` on one host) and stays on `lax`. On the client
side every API call goes through one `fetch` wrapper that sends `credentials: 'include'`, and the
PDF viewer passes `withCredentials` to pdf.js, so a cross-origin API is reachable at all —
`<img>` tags need nothing extra, a no-cors image request carries cookies subject only to SameSite.

`get_current_user` ([`api/deps.py`](../../backend/app/api/deps.py)) is the FastAPI dependency
every protected route carries. It's a thin wrapper: `_resolve_session_user` does the pure session
lookup (reads the cookie → `get_session_user_id` → loads the user row → 401s if any step fails,
`"Not logged in"` with no cookie, `"Session expired — please log in again"` for a missing/expired
session or a user that no longer exists), then `get_current_user` separately calls
`capacity.touch_and_check_admission` and raises `NotAdmitted` (423, see §4) if the caller isn't
currently one of the admitted slots. `get_current_user_optional`, used only by `GET /auth/me`,
calls `_resolve_session_user` **directly** — it does not go through `get_current_user` — so `/me`
can keep answering 200 with a queue position for a logged-in-but-not-yet-admitted caller instead
of 423ing on the one endpoint that exists to explain *why* they're locked out.

**Auth-specific rate limiting.** `enforce_auth_rate_limit` (`api/deps.py`) is a separate, stricter
Redis-backed limiter on `/auth/signup`, `/auth/login`, `/auth/register`, `/auth/forgot`, `/auth/google/start` and
`/auth/google/callback` (10 attempts / 60s per client IP; an IPv6 client counts by its /64),
deliberately not the app-wide `RateLimitMiddleware`, which is in-memory and per-process (see
[roadmap.md](../roadmap.md)) and nowhere near tight enough to blunt credential stuffing, now that
signup has no invite code to also slow down casual abuse.

---

## 3. Per-user data isolation

Every resource in the app belongs to exactly one user. Two different scoping strategies, chosen
per table:

**Top-level owner tables** (`documents`, `studies`, `sticky_notes`, `conversation_turns`) carry
a direct `user_id` column (nullable at the DB level only; see the ⚠ in
[database-schema.md](../03-reference/database-schema.md)). Every repository function for these
takes `user_id` as a required argument and filters by it in the `WHERE` clause: there is no code
path that lists or fetches one of these without a caller-supplied owner.

**Child tables** (`chunks`, `paper_notes`, `chunk_embeddings`, `ask_traces`, and everything else
that hangs off a `document_id`/`study_id`/etc.) have **no `user_id` column of their own**.
Ownership is established once, at the endpoint boundary, by loading the parent resource scoped to
the caller (e.g. `get_document(db, paper_id, current_user["id"])`, which 404s if it doesn't exist *or*
belongs to someone else), and every child lookup that follows within that request trusts the
already-verified `document_id`/`study_id`. Re-checking ownership on every child row would be
redundant: the parent lookup already proved the caller owns the whole subtree.

```text
GET /papers/{paper_id}/chunks
        │
        ▼
get_document(db, paper_id, current_user.id)   ← the ONE ownership check
        │
   found?  ──no──► 404 DocumentNotFound
        │yes
        ▼
get_document_chunks(db, paper_id, ...)        ← trusts paper_id, no user_id needed here
```

⚠ **Cross-tenant access 404s, not 403s.** A 403 on someone else's paper would confirm to a caller
that the ID exists and belongs to *somebody*, information a non-owner has no business learning.
Every ownership check in the app raises the same `DocumentNotFound`/`StudyNotFound`-style 404 a
truly nonexistent ID would.

**Global-scan endpoints were the actual risk.** Before this retrofit, two code paths did an
unscoped table scan with no owner filter at all: `search/vector` (a standalone endpoint, since
removed entirely because paper-scoped search covers its use case) and `pgvector.py`'s
`search_similar_chunks`/`search_chunks_fulltext`, which now return `[]` instead of scanning the
whole table when called with no document filter, rather than silently searching every user's
chunks.

---

## 4. Capacity: the waiting room

The site runs on one box with separate ingest and light/default Celery workers and no autoscaling.
Signup being open means anyone can create an account, so there's a separate, cheap cap on how many people can
be *actively using* the app at once — not an access-control gate, a defensive ceiling for a burst
this box genuinely can't serve. [`core/capacity.py`](../../backend/app/core/capacity.py):

```text
touch_and_check_admission(user_id)             called from: login, signup, get_current_user
        │
        ▼
ZREMRANGEBYSCORE active_users  (now - ACTIVE_WINDOW_SECONDS)   ← evict anyone gone stale
        │
        ▼
already a member of active_users?
   │yes ──► ZADD (refresh score) ──────────────────────────► admitted, no queue position
   │no
   ▼
ZCARD active_users < MAX_ACTIVE_USERS?
   │yes ──► ZADD (join) ───────────────────────────────────► admitted, no queue position
   │no
   ▼
RPUSH waiting_queue (if not already queued) ──► not admitted, position = LPOS in waiting_queue
```

```mermaid
%%{init: {'themeVariables': {'fontFamily': 'ui-monospace, SFMono-Regular, Menlo, monospace', 'lineColor': '#8b949e'}}}%%
flowchart TD
    T[touch_and_check_admission] --> EV[ZREMRANGEBYSCORE active_users<br/>evict stale members]
    EV --> MEM{{already a member?}}
    MEM -->|yes| REFRESH[ZADD refresh score]
    MEM -->|no| ROOM{{ZCARD < MAX_ACTIVE_USERS?}}
    ROOM -->|yes| JOIN[ZADD join]
    ROOM -->|no| Q[RPUSH waiting_queue<br/>if not already queued]

    REFRESH --> ADM[/"admitted, no queue position"/]
    JOIN --> ADM
    Q --> WAIT[/"not admitted,<br/>position = LPOS in waiting_queue"/]

    classDef owned stroke:#3b82f6,stroke-width:2px
    classDef bad stroke:#ef4444,stroke-width:2px
    class REFRESH,JOIN,EV owned
    class Q,WAIT bad
```

**"Active" is a 5-minute sliding window (`ACTIVE_WINDOW_SECONDS`, default 300), not "has a valid
session"** (sessions last 30 days — using that as the admission signal would mean the cap fills
up permanently after the 500th person ever logs in, and never frees again). `active_users` is a
Redis sorted set, member = `user_id`, score = last-seen unix timestamp; every authenticated
request through `get_current_user` refreshes the score, the same "touch on activity" idiom
`core/auth.py`'s session TTL already uses (§2).

**Admission is sticky.** Once a user is in `active_users`, they keep their slot for as long as
they stay active — a newcomer can never bump someone already using the site, no matter how long
the queue behind them grows. A slot frees two ways: idling past `ACTIVE_WINDOW_SECONDS` (the next
`touch_and_check_admission` call, from anyone, evicts them via `ZREMRANGEBYSCORE`), or logging
out (`capacity.release`, called from `auth.py::logout`, `ZREM`s them immediately — no reason to
make someone who explicitly left wait out the idle window).

**Enforcement, not just decoration.** `get_current_user` raises `NotAdmitted` (`api/errors.py`,
→ **423 Locked**, `{"code": "NOT_ADMITTED", "queue_position": N}`) for every protected route when
the caller isn't admitted — a queued user's requests are actually rejected, not just hidden by
the frontend. `GET /auth/me` is the one exception: it goes through `get_current_user_optional`,
which never raises `NotAdmitted` (§2), so it can keep answering with a queue position for the
waiting-room UI (`WaitingRoomView.tsx`) to poll every few seconds until `admitted` flips true.

**The ingestion queue has a database-backed capacity check.** The ingest worker consumes a
separate queue from the light/default worker; production Compose sets ingest concurrency to 2. The
check counts non-terminal ingestion jobs and rejects new uploads with 429 when
`MAX_QUEUED_INGESTION_JOBS` is reached. The progress endpoint reports a 1-based rank among
older queued jobs. Unlike the user cap, this check runs **before any destructive I/O** at each of
its three call sites
(`upload_paper`, URL-import, `reextract_paper`) — `reextract_paper` in particular checks capacity
*before* wiping the existing paper's chunks/embeddings, since rejecting after that point would
leave the paper half-deleted with nothing queued to regenerate it.

⚠ The active-user cap is enforced by a Redis Lua script; the ingestion cap uses a PostgreSQL
advisory lock and counts jobs in the transaction that creates them. Both are shared across API
processes. The `/ask` concurrency semaphore remains in-memory and therefore applies per API
process. See [capacity.py](../../backend/app/core/capacity.py) and
[ingestion.py](../../backend/app/services/ingestion.py).

---

## 5. Known sharp edges

- ~~**Public /static mounts bypassed authentication.**~~ Fixed 2026-09-10: those mounts were removed. Stored files are now served through authenticated API routes with ownership checks. See [the audit finding](../issues/001-public-static-files-bypass-authorization.md) and [roadmap.md](../roadmap.md).

- **No password reset, no email verification, unless Firebase mode is on** (§6). With it off, recovering a
  lost password or verifying an email address is still a manual DB fix out of band.
- **A stale tab's 423s aren't given bespoke handling.** If a user is evicted from `active_users`
  mid-session (idle timeout) while a tab is still open and they act again, they'll see a raw 423
  on whatever they clicked rather than being routed straight back to the waiting room — a page
  refresh (which re-runs the `GET /auth/me` gate) resolves it. Acceptable for how rarely a 5-minute
  idle eviction lines up with an in-flight click; revisit if it turns out to bite often.
- **Sessions don't survive a Redis flush.** Since the session store *is* Redis with no fallback,
  clearing Redis (or Redis losing its data) logs out every user at once, the same blast radius a
  signing-secret rotation would have had, just from a different cause. The same flush also empties
  `active_users` and `waiting_queue`, which is harmless: everyone just re-admits on their next
  request, up to the cap again.

---

## 6. Firebase and Google sign-in

> **Status:** optional, **off by default**. With `FIREBASE_API_KEY`, `FIREBASE_PROJECT_ID`,
> `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET` all empty, §1 to §5 describe the app
> exactly. Code: [`core/firebase.py`](../../backend/app/core/firebase.py),
> [`core/google_oidc.py`](../../backend/app/core/google_oidc.py),
> [`core/jwt_rs256.py`](../../backend/app/core/jwt_rs256.py),
> [`services/signin.py`](../../backend/app/services/signin.py),
> [`core/auth_limits.py`](../../backend/app/core/auth_limits.py).
> **Verify with:** `cd backend && pytest tests/test_firebase_signin.py tests/test_google_signin.py tests/test_jwt_rs256.py -v`

### 6.1 Switches

| Setting | Effect |
| --- | --- |
| `FIREBASE_API_KEY` + `FIREBASE_PROJECT_ID` (+ `FIREBASE_AUTH_MODE=on`) **and** `TURNSTILE_SECRET_KEY` | Firebase password accounts. `GET /auth/config` gains `signin.mode = "firebase"` and `forgot_password: true`. Firebase mode REQUIRES Turnstile: with the Firebase values set but no Turnstile secret it stays OFF and one startup warning (`Firebase sign-in is OFF`) is logged, the same pattern as Google needing `PUBLIC_URL` (`settings.firebase_enabled`). |
| `FIREBASE_AUTH_MODE=off` | Instant fall-back: behaves as if the keys were empty (see 6.6). |
| `GOOGLE_OAUTH_CLIENT_ID` + `_SECRET` | Google sign-in, independent of Firebase. `signin.google = true`. |
| neither | `GET /auth/config` is exactly `{"turnstile_site_key": ...}`. The `signin` block appears only when something is on. Microsoft is a reserved setting only: never advertised, nothing reads it. |

There is **no Firebase SDK in the browser.** The page posts to our API; the server calls the
Identity Toolkit REST API with `httpx`, verifies the Firebase ID token itself (RS256 against Google's
securetoken certificates, cached; issuer, audience, expiry, `sub`, `auth_time`, provider `password`)
and then opens the **existing** Redis session (§2). `core/jwt_rs256.py` is a 90-line verifier on the
already-installed `cryptography` package: only `alg: RS256` is accepted (never `none`/HS256), so no
JWT library was added. Passwords go request to Google and nowhere else: never stored, logged,
echoed or put in an error; `users.password_hash` of a new account is NULL.

### 6.2 The binding rules (each was found by a security review)

1. **Only our own accounts count.** A Firebase password identity is usable only when its uid has a row
   in `password_accounts` that **our** sign-up, forgot or migration route wrote. An account made by
   calling Firebase directly is never trusted and **never adopted** (`EMAIL_EXISTS` means "somebody
   else's": we log one line without the email and do nothing).
2. **Proof.** A new or forgot account starts with a long random password that is thrown away. It is
   usable only once Firebase's `passwordUpdatedAt` is later than the baseline we recorded: somebody
   opened the mailbox and chose a password. A migrated account is proven at creation (the proof is
   the correct local password).
3. **The recorded email is the only email.** Token email **and** `accounts:lookup` email must equal the
   email recorded when we made the account (ASCII only, compared case-insensitively; look-alike
   Unicode is refused on every route). Nothing ever updates the record. A mismatch refuses the
   sign-in and ends all sessions of that user.
4. **A password change we observe ends all sessions** of that user (and retires the local hash).
5. **No oracle.** `/auth/register` and `/auth/forgot` always answer `202 {"status":"check_email"}`
   and do their work after the answer is sent, so neither the body nor the timing shows whether an
   email has an account, a Firebase account or a record.
6. **Google never joins a live password path.** Linking a Google identity to an existing account first
   cancels the password path of that account (existing local emails were never verified, so whoever set
   that password may not own the mailbox), in the same transaction: `users.local_password_disabled =
   TRUE`, every `password_accounts` row `revoked`, then all that user's sessions end. The audit line
   carries the user id and counts, never the email. The reverse never happens: a password identity is
   **never** created for, or joined to, a user that already has a Google identity.
7. **A hash-less user cannot use the password path.** The timing-safe dummy hash is a real Argon2 hash
   of a fixed string, so "the verify passed" alone is never enough: a user needs a hash and
   `local_password_disabled = FALSE` as well.

### 6.3 Flows

```text
Create account (Firebase mode)                    Forgot password
POST /auth/register {email, display_name}         POST /auth/forgot {email}
  per-IP limit, Turnstile (fail closed),            per-IP limit, Turnstile (fail closed),
  ASCII check, per-IP hourly limit                  per-IP hourly limit
  (no per-email 429, see 6.8)                           │
  │                                                     ▼
  ▼                                               202 {"status":"check_email"}  (always)
202 {"status":"check_email"}  (always)                  │ then, in the background:
  │ then, in the background:                            ▼
  ▼                                               user has Google identity?      -> nothing
create users row (no password) if none              user has an active record?   -> send reset mail
  │                                                 user has a local hash, no record
  ▼                                                   -> accounts:signUp(random pw), record
user has Google identity?   -> nothing                   (origin forgot, unproven), send reset mail
user has an active record?  -> resend reset mail    unknown email                -> nothing
else accounts:signUp(random discarded pw)
  EMAIL_EXISTS (foreign) / any failure -> remove the empty row, nothing else
  ok -> record (uid, email, baseline), send PASSWORD_RESET mail
```

```text
POST /auth/login (Firebase mode)
  per-IP limit, per-(IP,email) limit (8 / 5 min), per-IP failure limit (60 / 15 min), Turnstile (always
  configured in this mode; fails open on a Cloudflare outage, but fail CLOSED once the email has 5 failures in
  15 min, and each further try waits 0.5 s more, up to 2.5 s).
  There is NO per-email 429 and NO per-account lock of any kind. Every REFUSED sign-in takes >= 1.2 s, answers the same 401 and is counted
  (per email and per IP); a success is not counted and clears the email's count.
  │
  ├─ no such user, or user has a Google identity ........... dummy Argon2 verify + one decoy Firebase
  │                                                           sign-in (same cost, same outage answer) -> 401
  ├─ user has an active record
  │     sign in at Firebase with the RECORDED email, verify the ID token, lookup:
  │       token uid / provider / email, lookup email all as recorded?  else 401 (+ end sessions)
  │       record unproven: passwordUpdatedAt > baseline? -> proven, local hash retired, sessions end
  │       record proven:   passwordUpdatedAt > seen?     -> change observed, sessions end
  │     refused (wrong password, Firebase TOO_MANY_ATTEMPTS, a record whose email drifted, ...) .. 401
  │                                                           (outage: 503, the same as for any refused
  │                                                           email; the drifted-record case makes the
  │                                                           decoy call first so it meets an outage too)
  │     record unproven: the local password is tried FIRST, and only for 15 minutes after the
  │       record was made; after that only a Firebase sign-in (the reset) counts
  └─ no record: local Argon2 check exactly as today; on success -> the quiet move (6.4), run AFTER the
     response in its own DB session; on failure the decoy sign-in above
  then: end the browser's old session (rotation), mint a new one (under the session generation read
  BEFORE the checks, see 6.9), set the cookie
```

```mermaid
%%{init: {'themeVariables': {'fontFamily': 'ui-monospace, SFMono-Regular, Menlo, monospace', 'lineColor': '#8b949e'}}}%%
flowchart TD
    L[POST /auth/login] --> U{{user, no Google identity?}}
    U -->|no| D[dummy Argon2 verify] --> E401[/401/]
    U -->|yes| R{{active record?}}
    R -->|yes, unproven: local first, 15 min| LOC
    R -->|yes| F[Firebase sign-in with recorded email<br/>verify token + lookup]
    F -->|ok, proven or just proven| S[rotate + create_session]
    F -->|refused| E401
    R -->|no| LOC[local Argon2 check]
    LOC -->|wrong| E401
    LOC -->|right| MV[quiet move, never blocks] --> S
    classDef bad stroke:#ef4444,stroke-width:2px
    class E401 bad
```

### 6.4 Quiet move of existing accounts

When Firebase mode is on and a user with a local hash and no record signs in with the **correct local
password**, the server then calls `accounts:signUp` with that same password and records
`(uid, email, baseline)` as a **migrated, proven** record; `users.firebase_migrated_at` is set. From the
next sign-in on, the password is verified at Firebase. `users.password_hash` is **kept** (rollback).
Failures never block the sign-in, they are retried at the next one:

| Firebase answers | What happens |
| --- | --- |
| `EMAIL_EXISTS` | Adopted **only if** a Firebase sign-in with the very password just proved succeeds (that is our own earlier attempt that lost its record, or an account holding nothing an outsider chose). Otherwise foreign: not adopted, one log line without the email, user stays on the local check. |
| `WEAK_PASSWORD` or any other refusal | Signed in the old way; retried next time. |
| outage / unreadable answer | Signed in the old way; retried next time. |
| `lookup` fails after the account was made | Recorded with our own clock as baseline (proven anyway), so it is not orphaned. The same holds for sign-up and forgot-password (an unproven record with our clock: proving still needs a password nobody knows or one chosen through the mail). |
| the record cannot be saved (database error) | Logged as `firebase account made but NOT recorded` (no email). A move heals itself: the next sign-in meets `EMAIL_EXISTS`, the account accepts the user's password and is adopted. See "Repairing a stray Firebase account" below for the other flows. |

Non-ASCII addresses are never moved. A migrated user whose Firebase is down gets a 503, not a silent
downgrade to the local hash; flipping `FIREBASE_AUTH_MODE=off` is the owner's decision.

### 6.5 Forgot password

A user who is not yet migrated gets their Firebase account made at that moment, with a random discarded
password and an **unproven** `forgot` record, then the reset mail. Until the link is used the old local
password still works, **but only for 15 minutes** after that record was made (and it is checked first, so the
usual case makes no Firebase call). After that only a Firebase sign-in counts, so a password chosen by a squatter
stops opening the account soon after the owner asks for a reset; asking again resends the mail. We chose this over a
TTL that deletes the record: deleting it while the Firebase account exists would orphan the account. When the link is used and they sign in, the record becomes proven, the local hash is
retired (`local_password_disabled`), and all their sessions end: they proved the mailbox, and the old
password may be the one they forgot.

### 6.6 Fall-back (`FIREBASE_AUTH_MODE=off`)

Password sign-in returns to the local check, and `/auth/register`, `/auth/forgot` answer 404 (the old
`/auth/signup` works again). A migrated user who **never changed** their password gets in with the old
local hash. ⚠ **Limitation:** once a change in Firebase has been *observed* (they signed in with the new
password, or reset through the mail), the local hash is retired for them and we never held the new
password, so they cannot sign in by password while the switch is off. They can use Google (same email) or
the owner can switch Firebase back on. Accounts created by `/auth/register` have no local hash at all.

### 6.7 Google

`GET /auth/google/start` -> redirect to Google with PKCE (S256), a one-time `state` and a `nonce`. The
code verifier, nonce and a hash of a browser-binding cookie (`9xaipal_oauth`, HttpOnly, SameSite=Lax,
path `/api/v1/auth/google`, 5 minutes) are kept in Redis under the hashed state. The callback
(`{PUBLIC_URL}/api/v1/auth/google/callback`) uses the flow exactly once, checks the binding cookie,
exchanges the code over TLS with the client secret, and verifies the ID token (RS256 against Google's
JWKS, issuer, audience, `azp`, expiry, `iat`, nonce, subject, `email_verified`). It then applies the
identity rules (6.2): a known `(google, sub)` signs in; a new subject with an unknown email creates a
password-less user; a new subject whose email belongs to an existing user links to it after cancelling the
password path; a second Google subject with an email already linked to another Google subject is refused.

**Linking by email needs Google to be authoritative for the address.** Linking cancels the password path, so it
only happens when Google can vouch for the mailbox: the address is `gmail.com` / `googlemail.com`, or the ID
token's hosted-domain claim `hd` equals the address's own domain (a Workspace domain). A verified address on any
other domain (an outside address registered with a Google account, a lapsed or transferred domain) is refused
with `error=google_use_password` ("sign in the way you did before") and changes nothing: the password,
its records and the sessions stay as they were (audit line `google_link_refused_not_authoritative`). A subject that is
already linked still signs in whatever its address now is, and a brand-new address still creates an account.
Residual risk, accepted: whoever holds a Google identity for `victim@corp.example` on a non-authoritative domain
can create the row first, and the real owner's register/forgot then quietly does nothing (an account with a Google
identity never gets a password identity). Firebase mode is off in production; if it is switched on for a
non-Google domain, treat this as a known gap (fix would be a mailbox-proven set-password mail replacing a
non-authoritative Google identity). SignalAct (`src/documentu/auth.py`) needs the same rule in its own change.
The redirect afterwards is fixed: `/` on success, `/#/signin?error=google` (or `google_cancelled`, or `google_use_password` for the case above) on any
failure. There is no `next` parameter, so nothing is an open redirect. No Google user is mirrored into
Firebase.

### 6.8 Limits and Turnstile

| Route | Per-IP (10/min, shared) | Extra | Turnstile |
| --- | --- | --- | --- |
| `login` | yes | Firebase mode only: 8 per (IP, email) per 5 min and 60 failures per source per 15 min (429, the sender only; never for an "unknown" address); per account a failure count (below) | always configured in this mode (Firebase mode is off without it); fails open on a Cloudflare outage, except past 5 failures for that account in 15 min, then it fails closed (503) and every try needs a fresh solve. There is no account lock (below) |
| `register` | yes | 10/h per source; mail and sign-up caps (silent, below) | action `signup`, fails closed (503) |
| `forgot` | yes | 10/h per source; mail caps (silent, below) | action `forgot`, fails closed (503) |
| `google/start` | yes | 5 per minute per source | **not required**: a plain redirect that creates nothing and sends no mail |
| `google/callback` | yes | none | not required |

A "source" is the client address with an IPv6 address counted as its whole /64 (one customer holds that much), for
every sender-keyed bucket (`register`, `forgot`, `google/start`, login failures, the mail budget). An `unknown`
address (a proxy misconfiguration: everybody shares it) is never counted or refused by the login limits.

**Mail is never rate-limited per email with a 429, and a stranger cannot leave the owner without a valid mail.**
Somebody who only knows an email can use that address's hourly allowance (item 2), but every mail goes to the owner's own mailbox, so the owner still holds it. Before any
work the background task claims a slot for the EXACT lower-cased address with one atomic Redis call. The call
enforces, all silently (the request is answered like any other and does nothing):

1. one mail per address per 120 s from anybody (`SET NX EX`, so N concurrent requests send one mail). A reset link
   lives about an hour, so an owner who is skipped inside that window already holds a usable mail;
2. 3 mails per hour per exact address across ALL senders, and 10 per day per (source, address) pair. The hourly cap is
   shared: a link lives about an hour, so a mail sent inside the window is still valid when it resets, and it went to
   the owner's own mailbox. The daily cap is per pair on purpose: a daily cap shared by every sender would let a
   stranger send 10 mails in 10 minutes and leave the owner without a valid link for the rest of the day;
3. a backstop of 50 mails per day per address across all senders, which only a distributed flood reaches;
4. the source's own budget of 10 mails per hour, and the budget of its source PREFIX (IPv4 /24, IPv6 /48) of 30 per
   hour, both reserved in the same call (not read, then spent) and given back when no mail went out;
5. per (source prefix, canonical mailbox) (`+tags`, Gmail dots, `googlemail.com` folded) 5 per hour and 15 per day,
   which applies ONLY to a variant address that has no account of its own. It is keyed per source prefix, never on the
   canonical mailbox alone, so one sender cannot use up an allowance that the owner or another sender shares. The exact
   address of an established account is exempt from this cap (it has its own per-address caps above). An unproven
   variant shell is not established, so `/forgot` and a repeat `/register` for it count here too;
6. per canonical mailbox across ALL senders, 15 per hour and 40 per day, again only for a variant address that is not
   itself an established account. Layers 5 and 6 are both silent skips; the plain address and an established account's
   exact address are never subject to either.

Accepted residual (final ruling, not to be re-opened in this design): a spread-out sender can fill layer 6 and delay
first-time sign-up for a person whose real address is a not-yet-established variant (a `+tag` or dotted address)
until the window passes. The plain address and established accounts are unaffected. This is preferred over unbounded
mail to one mailbox.

All hard limits are keyed by something an attacker cannot share with a victim (the sender's own address or prefix, an
exact address, or a mailbox's variants). The GLOBAL counts (mails per hour, 3000; new accounts per hour, 600) are
**alert-only**: past them one `ERROR` line (`mail volume passed the alert ceiling`, `sign-up volume passed the alert
ceiling`) is logged every 5 minutes and nothing is refused, because a global cap that fails closed lets one flood stop
mail for every owner. Watch for those lines; the backstop is Firebase's own project mail quota.

When no mail went out (the send failed, or there was nothing to send) the claim and every count it took are given
back at once, so the owner can retry. The sign-up route (`create`) also controls the making of new addresses, all
answered with the same 202:

- a NEW address that is a variant of a mailbox already held by an established account (one with a password, a Google
  identity or a proven password record) makes nothing and sends nothing;
- a variant address can be someone's real address, so silence applies ONLY when its canonical mailbox already has an
  established account. `/forgot`, and a repeat `/register`, for a never-proven variant shell send nothing in that case.
  When the canonical mailbox has no established account, the exact variant address registers and is mailed under the
  normal per-address limits (atomic 120 s claim, 3 per hour per address and 10 per day per sender and address), including a repeat for an
  unproven shell at that exact address. A variant account with a proven or local password is mailed as before;
- a registered-but-unfinished shell does not hold a mailbox, so nobody can use one to keep the real owner from signing up.

Cost: a person who really wants a second, tagged account on a mailbox that already has an established account cannot
create it through sign-up (use the plain address or Google).

**Sign-in has no per-account lock, ever.** A counter that any sender can raise must never refuse the owner's correct
credentials. Every password attempt is counted for its account first and atomically (15 min window, the same for every
email so nothing is revealed; a success resets the count; an attempt refused before any password was checked, such as a
failed human check or an outage, is given back). Past 5 failures every login for that account needs a fresh, fail-closed
Turnstile solve (a Cloudflare outage answers 503, not "let it through") and each try waits 0.5 s longer per extra
failure (at most 2.5 s): the owner is slowed, never refused, and a correct password with a valid check always gets in.
Firebase mode requires Turnstile (6.1), so there is no "Turnstile not configured" branch that locks an account.
Other 429s come only from limits keyed by the sender's own source
(per source+email 8 per 5 min, 60 failures per source per 15 min), which an attacker cannot use against another
person; a correct password is refused by them only from a source with that many recent failures (a shared office
address with many typos). A Firebase
`TOO_MANY_ATTEMPTS` answer is NOT a 429: Firebase throttles real accounts only, so it would show which emails have
accounts. It answers the same 401 as a wrong password (the log carries a warning with the user id only). The cost: a real
user whom Firebase throttles sees "Invalid email or password" for a few minutes, with Forgot password and Google as
the way out. Counters are updated by one Lua call so the expiry can never be lost.

**Accepted residual risks (final ruling, 2026-11-30).** These are known and chosen over adding a hard lock or a
fail-closed global cap. A reviewer who proposes re-adding either has the answer here and in `docs/decisions.md`.

- Distributed guessing at one account is bounded by one Turnstile solve per guess, the growing delay, and Firebase's own
  per-account throttling (which we map to the generic 401). It is not bounded by a lock, because a lock would let a
  third party keep the owner out.
- A large distributed sender can still cause many first-time mails to distinct mailboxes. The global alert and
  Firebase's own project mail quota are the backstop; nothing refuses mail globally.
- Someone who knows an address can use the 3 per hour allowance of that address; the mails still go to the owner's own
  mailbox and a link lives about an hour, so the owner holds a valid one. A sustained distributed attack could hold the
  50 per day backstop full and so delay the owner's mail for the rest of that day; it is bounded by the source and
  prefix budgets and is visible in the alerts.
- A never-proven variant shell is mailed again under the normal per-address limits and counts against the variant caps
  (layers 5 and 6 in 6.8 above); it is silent only when its plain mailbox has an established account.

**Refused sign-ins look alike.** In Firebase mode every refused password sign-in (no account, Google-only account,
wrong password, migrated account) makes exactly one Firebase call (a decoy address when there is no record), takes
at least 1.2 s plus jitter, and answers 401, or 503 for all of them during an outage. The cost: every refused login for an unknown address spends one Firebase `signInWithPassword` call (bounded by the per-IP limits), so many addresses together could burn Firebase's request quota; the wait also releases the database connection first, so a flood of refusals cannot hold the pool. Every new
session still goes through the capacity gate at `GET /auth/me` (§4).

### 6.9 Sessions end by generation

`end_user_sessions(user)` is one Redis `INCR` of `session_gen:{user_id}`; a session carries the generation it was made
under and stops working once the counter is higher. There is no keyspace scan, so it costs the same however often
anyone triggers it. A password login reads the generation **before** it checks anything and creates the session
under that value, so a Google link (or a password change) that lands in the middle of a login also kills the session
that login was about to open. Sessions made before this existed have no generation and count as 0. Trade-off: the
counter lives in Redis; if Redis evicted it, old sessions would revive, which is why Redis here must not use an
eviction policy for these keys (it is not configured to).

The Google link and the recording of a password account both take a row lock on `users` first
(`signin_repo.lock_user`), so a password record can never be written for a user while a Google identity is being
added to them.

### Repairing a stray Firebase account

If a log line says `firebase account made but NOT recorded`, a Firebase account for that address exists without a
record (the database failed between the two steps). For a sign-in move it heals itself at the next sign-in. For
create-account and forgot-password the account holds a discarded random password; delete it in the Firebase console
(Authentication, Users) and the person can register or reset again.

### 6.10 Data

`users.password_hash` is nullable; `users.local_password_disabled` and `users.firebase_migrated_at` are
new; `identities(provider, subject, user_id)` and `password_accounts(uid, user_id, email, origin,
baseline_ms, seen_ms, proven, revoked)` are new. All additive and idempotent: they are in
`schema.sql` and repeated in `migrations._ensure_recent_columns`, so a partial run cannot leave login
without its columns).
