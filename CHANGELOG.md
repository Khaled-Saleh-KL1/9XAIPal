# Changelog

## Unreleased

- The light look is warm sand instead of white, with a rust accent; text colours meet WCAG AA on it. PDF pages,
  figures and raw snapshots sit on a sand paper tone too; "Use white paper" in the user menu brings back white.
- A paper on the full chain can be read as soon as its text and search index are ready; section summaries and the
  overview arrive behind it, and a half-written set is never used in answers. Until then an overview
  question is answered from the paper's text.
- Section summaries are written up to three at a time for the whole server (`SUMMARY_MAX_CONCURRENCY`), with the
  same model calls and order as before, and wait and retry when the provider says it is rate limited.
- Fixed: the automatic rollback after a failed deploy stopped before restoring anything, because one file it needs
  was not set aside.
- Extraction talks to the reader over HTTP instead of starting its command-line tool for every batch of pages (about
  5 seconds less per batch); the request and the files are the same.
- Limits against overloading the server, far above normal reading: request and download sizes, pages per PDF
  (10,000), picture size when a page is drawn, and daily counts for AI answers, web searches and imports. New
  database columns are added at startup.
- Each reader may keep 5 GB of original files, and uploads stop while under 2 GB of disk is free. Uploads beyond three
  at a time (two per reader) wait their turn.
- An export with more than 50 MB of notes asks for fewer papers. Arabic search's model calls count towards the daily
  AI limit; past it, search uses the words as typed.
- Ctrl/⌘ K in the library now goes to the search box, as the hint on screen says.
- Text read again for a page that had none is now placed on that page, and a failed write no longer damages the
  first reading. That second reading now gives up after 15 minutes instead of 4 hours.
- Short pieces of text that MinerU's layout step left out altogether (mostly in forms and letters) are now read again
  from the page picture. Papers that were already extracted keep their old reading.
- Faster first visit: the reading and desk screens, with the Markdown and KaTeX renderer, are fetched only for
  signed-in readers, and the font stylesheet no longer waits for the app's own. On a simulated phone the landing
  page went from 668 KB to 420 KB and from about 1.1 s to 0.6 s to load.
- Public profile text: the creator is based in Amman, and Rami Alkarmi is described as 9XAI's leader.
- Arabic OCR stays inside Google's free limits: one request at a time, 5 a minute per key (`ARABIC_GEMINI_REQUESTS_PER_MINUTE`),
  rotating keys, no same-key retry on "high demand", and a key out for the day is skipped until it resets.
- Optional `MODELGATEWAY_PRO_API_KEY` for handwritten pages.
- OCR keeps numbers in the digits printed (Arabic stays Arabic, English stays English).

- Arabic OCR asks the Google Gemini keys first and uses ModelGateway only as the backup; after two failed Google batches the rest of that
  document asks the gateway first. The gateway's retry time is counted from its own start.

- AI chat, vision and summaries run on RouterHub (`gemma-4-26b`, the only model offered; new required `LLM_API_KEY`).
  Ollama Cloud ended free API use and the NVIDIA backup model had been retired.
- Arabic OCR is un-paused and uses `gemini-4-hydrogen` for every Gemini route; its Gemma fallback can speak an OpenAI-compatible API
  (`ARABIC_GEMMA_API_STYLE`).
- A failed summary or figure description is no longer stored as the error message itself; the run is retried next time
  and its trace block is marked failed.
- A pasted PDF link is no longer logged and traced as a failed task; trace errors now name their cause.
- Trace viewer memory ceiling raised to 1G (`PHOENIX_MEM_LIMIT`).

- Sign-in limit gaps closed (Firebase/Google, off in production): the shared 10-per-minute auth limit counts an IPv6 client by its /64
  like the other per-IP limits; the silent 3-per-hour mail cap counts per exact address across all senders (the 10-per-day cap stays per sender and address); a plain
  address is no longer silenced just because a tagged or dotted variant of it is established (only variants are).

- Sign-in hardening round (Firebase/Google, off in production): a Google identity links to an existing account only when Google
  is authoritative for the address (Gmail, or `hd` equals the domain), otherwise "sign in the way you did before"; no per-email
  sign-in 429 (past 5 failures the human check fails closed and tries slow down, correct passwords always get in); Firebase
  throttling answers the generic 401; mail slots are claimed per exact address before sending with silent 3/hour and 10/day caps;
  mail budgets are per source address and the global figure only alarms. See [auth](docs/02-architecture/auth.md#68-limits-and-turnstile).
- Sign in and create account are now full pages (`#/signin`, `#/signup`, `#/forgot`) instead of a sheet: Google button when
  offered, email + password with show/hide, "Forgot password?" and the "check your email" state in Firebase mode. With Firebase
  and Google off they offer exactly the old email + password sign-in and sign-up.
- Optional Firebase password sign-in and Google sign-in (backend). Off unless `FIREBASE_API_KEY` +
  `FIREBASE_PROJECT_ID` (and `GOOGLE_OAUTH_CLIENT_ID` + `GOOGLE_OAUTH_CLIENT_SECRET`) are set, and
  then nothing changes for anyone. With Firebase on: create-account is a name and an email and the
  password is chosen from Firebase's mail (`POST /auth/register`), existing accounts move quietly at
  their next sign-in, "Forgot password?" exists (`POST /auth/forgot`), and `FIREBASE_AUTH_MODE=off`
  falls back to the local hash. Google uses a server-side code flow
  (`GET /auth/google/start`, `/auth/google/callback`) and cancels the password path of an account it
  links to. New tables `identities` and `password_accounts`; `users.password_hash` is now nullable.
  See [auth](docs/02-architecture/auth.md#6-firebase-and-google-sign-in).
  Hardened after review: accounts we make always get a record, mail uses a silent cooldown instead of a per-email 429, refused
  sign-ins look and cost alike, Firebase throttling is a clear 429, sessions end by generation, the Google link and password
  records are serialised by a row lock, `FIREBASE_AUTH_MODE` is read leniently, Google needs `PUBLIC_URL`, and the Google
  callback query is kept out of access logs.
- Fair AI sharing: one user can run one heavy LLM request at a time (`ASK_MAX_INFLIGHT_PER_USER`,
  429 for the second) and a request waits at most 60 s (`ASK_ACQUIRE_TIMEOUT_S`) for a free slot
  before a 503 "busy, try again".
- Covers render within an 8-megapixel budget and a failed render is remembered; the API container
  has a 3G memory ceiling (`API_MEM_LIMIT`).
- Rate limits (general and login) key on the real client address behind nginx, trusting
  `X-Real-IP` only from the proxy (`TRUSTED_PROXY_CIDRS` setting `trusted_proxy_cidrs`).
- The URL-fetch guard also refuses CGNAT, benchmarking, reserved and unique-local ranges and IPv4
  hidden inside IPv6.
- Upload limit lowered from 500 MB to 300 MB; nginx allows large bodies only on the upload routes (50m elsewhere), and a chat question takes at most 4 images.
- Deploys: Python base images pinned by digest; the MinerU worker image is built once and only
  when its Dockerfile, `pyproject.toml` or `uv.lock` changed, otherwise the workers are restarted.
- Extraction uses the shared always-on MinerU server when `MINERU_API_URL` is set (production
  default `http://mineru-shared:8000`), falling back to a local `mineru-api` subprocess when it
  is unset, empty or unhealthy, or fails mid-document. The workers join their own external network
  `mineru_9xaipal` to it (one network per app, so the apps cannot reach each other).
- Cloudflare Turnstile human check on sign-up and log-in. Off unless
  `TURNSTILE_SECRET_KEY` is set. See
  [configuration](docs/03-reference/configuration.md).

## v3 — Arabic document routing

Version `3.0.0`: 2026-10-12. Feature documentation reconciled with the merged
source at `d73d5e9`; the release synchronizes API and package version metadata.

### Added and updated

- Arabic-aware classification before PDF extraction, including English, printed Arabic,
  mixed-language PDFs, confident handwriting and an uncertain-style confirmation state.
- Arabic OCR through the configured ModelGateway/direct Gemini cascade, with recoverable
  Gemma fallback, page-boundary validation, provider provenance and RTL content rendering.
- Android/iPhone installation, QR handoff and automatic PWA update handling.
- Cached model availability with scheduled light-worker refresh.
- Upload reservations and identity, execution fencing, progress observation, durable
  failed-job records, retry tooling and optional owner alerts.
- Public discovery metadata and static About content identifying Khaled Saleh, his 9XAI
  fellowship, the program at HTU, and its leader, Rami Alkarmi.

### Current limits and configuration

`ARABIC_OCR_ENABLED` and `ARABIC_HANDWRITTEN_OCR_ENABLED` default to `true` in
`Settings` and both Compose files. An installation can override them. Startup currently
requires direct `GEMINI_API_KEYS` and probes the printed Flash model even when a
ModelGateway key is configured. The local classifier also needs its configured Ollama
vision model. These are source defaults, not a claim about a particular server's secrets
or provider access.

Automatic confident handwriting can reach the handwritten OCR path when its flag is
enabled. The separate manual `arabic-writing-style` endpoint still records a handwritten
choice as unavailable; it does not enqueue handwriting OCR. See the
[Arabic routing feature](docs/05-features/16-arabic-document-routing.md) and
[operator runbook](docs/runbooks/arabic-document-ocr.md).

The README, backend `APP_VERSION`, Python project and npm package are synchronized
at `3.0.0`, including their project lockfile records. `/health.version` reports the
backend build actually running; it changes to `3.0.0` after the updated backend is
deployed. `test_version.py` verifies the release identifiers agree.

Synthetic tests establish implementation behavior, not measured Arabic OCR quality.
Held-out routing precision/recall, OCR error rates, provider costs and browser acceptance
need a real labeled corpus and approved evaluation. Documentation changes do not enable
provider calls or establish those metrics.

### Documentation map

Start at [docs/README.md](docs/README.md). The numbered catalogue now includes PWA,
Arabic routing, model refresh, queue reliability and public discovery. Historical plans,
specifications and audits retain their original decisions; their indexes point to this
current milestone so earlier disabled-handwriting assumptions are not read as runtime
contracts.

## v2 — Article reader and research desk

Introduced continuous paper reading, margin notes, paper/study agents, a research desk,
grounding evidence, accounts, a waiting room, exports, decks and clickable citations.
The backend and frontend version identifiers were set to `2.0.0` on 2026-09-12.
