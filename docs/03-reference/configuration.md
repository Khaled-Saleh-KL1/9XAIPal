# Configuration reference

> **What this is:** the canonical table of every environment variable the backend reads. This is
> the single home for that fact: other docs link here rather than restating defaults.
>
> **Owns:** env-var names, defaults, and what each one does.
> **Does not own:** how the provider chain resolves ([ai-backend.md](../02-architecture/ai-backend.md)),
> how to bring the stack up ([setup.md](../01-orientation/setup.md)).
>
> **Status:** current · **Reconciled with source:** 2026-10-05 (48cb8c6), checked against
> app/core/config.py and the Compose files. This documentation update did not read runtime
> environment files or contact a running service.
> **v3 update:** Arabic routing, gateway and refresh settings checked against source at `d73d5e9`, 2026-10-12.
> **Verify with:** inspect `backend/app/core/config.py` and `backend/.env.example`; do not print the full settings object, which includes credentials.
> **Volatile:** the whole file mirrors config.py, so re-verify on any change to that file.

Loaded by pydantic-settings from `backend/.env`, falling back to the process environment.
`extra="ignore"`, so an unknown key never breaks startup, and never warns either. ⚠ A typo'd key
is silently ignored; if a setting seems not to apply, check the spelling first.

---

## Application

| Key | Default | Purpose |
| --- | --- | --- |
| `DEBUG` | `false` | Verbose logging. |
| `STORAGE_ROOT` | `app/storage` | Root of all on-disk artifacts. Relative paths resolve from the process CWD. |

## PostgreSQL

| Key | Default | Purpose |
| --- | --- | --- |
| `POSTGRES_HOST` | `localhost` | |
| `POSTGRES_PORT` | `5432` | |
| `POSTGRES_DB` | `9xaipal` | |
| `POSTGRES_USER` | `9xaipal` | |
| `POSTGRES_PASSWORD` | development-only preset (value omitted) | ⚠ Startup warns while this default is in place. Replace it before exposing the app to anything. |
| `DB_POOL_SIZE` | `10` | SQLAlchemy pool. Raise for many concurrent `/ask`. |
| `DB_MAX_OVERFLOW` | `15` | |

Derived, not settable: `database_url` (asyncpg, used by the API) and `database_url_sync`
(psycopg2, used by Celery workers).

## LLM provider

Full resolution logic: [ai-backend.md](../02-architecture/ai-backend.md).

| Key | Default | Purpose |
| --- | --- | --- |
| `LLM_PROVIDER` | `auto` | `auto` = cascade: every Ollama key first (if reachable), then every cloud key present, in order openai → anthropic → xai → deepseek — a real failure at any point (not just Ollama being unreachable) falls through to the next with the same prompt. Pin with `ollama` \| `openai` \| `anthropic` \| `xai` \| `deepseek` \| `custom` to force exactly one, no fallback. See [ai-backend.md](../02-architecture/ai-backend.md). |
| `LLM_API_KEY` | (empty) | Generic key for a pinned provider. Per-provider keys win when both are set. |
| `LLM_BASE_URL` | (provider default) | Required for `custom`; otherwise an override (Azure, OpenRouter, vLLM). |
| `OPENAI_API_KEY` | (empty) | |
| `ANTHROPIC_API_KEY` | (empty) | |
| `XAI_API_KEY` | (empty) | |
| `DEEPSEEK_API_KEY` | (empty) | Not active by default: held as a template until wired in via `LLM_PROVIDER=deepseek`. |
| `OPENAI_CHAT_MODEL` | `gpt-4o` | |
| `ANTHROPIC_CHAT_MODEL` | `claude-sonnet-4-6` | |
| `XAI_CHAT_MODEL` | `grok-4` | |
| `DEEPSEEK_CHAT_MODEL` | `deepseek-chat` | ⚠ No vision: figure images cannot be described on this provider. |
| `CLOUD_THINKING_MODE` | `false` | Sends `reasoning_effort: "medium"` to OpenAI-compatible reasoning models. Ignored elsewhere. |

## Ollama

⚠ These four keys are **reserved for Ollama** (and `custom`). An Ollama tag is never sent to a
cloud API; each cloud provider has its own `*_CHAT_MODEL` above.

| Key | Default | Purpose |
| --- | --- | --- |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | ⚠ Compose services override this to `http://host.docker.internal:11434`, since inside a container, `localhost` is the container. |
| `CHAT_MODEL` | `gemma4:26b` | Answer model. |
| `VLM_MODEL` | (empty → reuses `CHAT_MODEL`) | Vision model for figure descriptions and image questions. |
| `CLASSIFIER_MODEL` | (empty → reuses `CHAT_MODEL`) | Router + guardrail only. Pointing this at a small fast model is the single biggest `/ask` speedup. |
| `OLLAMA_KEEP_ALIVE` | `30m` | How long a model stays resident. `-1` = forever, `0` = unload immediately. |
| `OLLAMA_FLASH_ATTENTION` | `0` | Set on the **Ollama process**, not the app. Required for stable quantized gemma4. |

## Embeddings

| Key | Default | Purpose |
| --- | --- | --- |
| `EMBEDDING_PROVIDER` | `auto` | `auto` = Ollama if reachable, else OpenAI (the only cloud provider here with an embedding API). ⚠ Pinning arms the auto-wipe: a pinned provider whose model differs from what's stored **deletes all vectors and re-embeds the library** on next start. |
| `EMBEDDING_MODEL` | `qwen3-embedding:0.6b` | Ollama embedding model. ⚠ Must be a tag that actually exists locally (`ollama pull qwen3-embedding:0.6b`): a bare name with no matching tag 404s at first embed. |
| `OPENAI_EMBEDDING_MODEL` | `text-embedding-3-small` | |
| `EMBEDDING_API_KEY` | (falls back to `LLM_API_KEY`) | Override only. |
| `EMBEDDING_BASE_URL` | (falls back) | Override only. |
| `EMBED_MAX_CHARS` | `3000` | Chars per chunk sent to the embedder. Ollama 400s on over-window input; dense tables tokenize heavily. Raise for cloud embedders. |
| `CONTEXTUAL_EMBEDDINGS_ARABIC_ENABLED` | `false` | Optional title/section prefixes for Arabic passage embeddings. It remains off: the 2026-09-30 Arabic golden-set measurement reduced MRR@10 from 0.542 to 0.497 without reranking and from 0.803 to 0.762 with reranking; see app/core/config.py. |
| `VECTOR_DIMENSION` | `1024` | Stored vector size. Larger model outputs are truncated + renormalized (valid for MRL-trained models); smaller are zero-padded. ⚠ Keep ≤ 2000: pgvector's HNSW index has a hard 2000-dim limit, and without the index every search is a full scan. ⚠ Changing this wipes and re-embeds the library. |

## Extraction

| Key | Default | Purpose |
| --- | --- | --- |
| `MINERU_BINARY` | `mineru` | Absolute path if not on `$PATH`. MinerU 3.x only: `magic-pdf` 0.x is unsupported. |
| `MINERU_LANG` | `en` | OCR language hint. |
| `MINERU_TIMEOUT_SEC` | `14400` (4 h) | Wall clock for one MinerU subprocess. High by default because a 700-page book on CPU takes hours. |
| `ALLOW_PYMUPDF_FALLBACK` | `false` | `true` degrades to text-only extraction when MinerU is missing, with no OCR, no tables, no math. Default `false` so a missing extractor fails loudly. |
| `MINERU_PAGE_BATCH_SIZE` | `100` | Compose-only. Extract in page-range batches so peak RAM stays bounded on long books. `0` disables. |
| `MAX_UPLOAD_SIZE_MB` | `300` | Hard cap on the upload body — generous on purpose: whole books and scanned theses are routinely 200 MB+, and since the upload is streamed (010) the cap bounds disk, not memory. nginx has its own `client_max_body_size`, kept equal in `backend/nginx/9xaipal.conf`; both must move together. |

## Arabic document routing and OCR

The source defaults below are shared by `Settings` and both Compose files where forwarded.
An environment override can change the effective value. The master flag applies before
PDF extraction for both papers and books; HTML URL imports use their existing path.
See [routing](../05-features/16-arabic-document-routing.md) and
[operations](../runbooks/arabic-document-ocr.md).

| Key | Default | Purpose |
| --- | --- | --- |
| `ARABIC_OCR_ENABLED` | `true` | Classify PDFs locally and route Arabic/mixed content to Arabic OCR. `false` restores the configured extractor path. |
| `ARABIC_HANDWRITTEN_OCR_ENABLED` | `true` | Permit confidently classified handwriting through the handwritten pipeline. Manual handwriting confirmation still returns unavailable. |
| `ARABIC_ROUTER_MODEL` | `qwen3-vl:4b-instruct` | Local Ollama language/writing-style classifier. |
| `ARABIC_ROUTER_BASE_URL` | `http://localhost:11434` | Local classifier endpoint; Compose uses `http://host.docker.internal:11434`. |
| `ARABIC_ROUTER_TIMEOUT_SECONDS` | `600` | Classifier request timeout in seconds. |
| `MODELGATEWAY_API_KEY` | empty | Optional gateway credential; used when the direct Gemini keys fail. |
| `MODELGATEWAY_PRO_API_KEY` | empty | Optional second gateway key used for handwritten pages. |
| `MODELGATEWAY_BASE_URL` | `https://www.modelgateway.co` | Gateway endpoint. |
| `GEMINI_API_KEYS` | empty | Comma-separated direct Gemini keys. Current enabled-OCR startup requires these and probes printed Flash access. |
| `ARABIC_GATEWAY_PRINTED_MODEL` | `gemini-4-hydrogen` | Configured printed gateway model identifier. |
| `ARABIC_GATEWAY_HANDWRITTEN_MODEL` | `gemini-4-hydrogen` | Configured handwritten gateway model identifier. |
| `ARABIC_GEMINI_PRINTED_MODEL` | `gemini-4-hydrogen` | Direct printed OCR model identifier. |
| `ARABIC_GEMINI_HANDWRITTEN_MODEL` | `gemini-4-hydrogen` | Direct handwritten OCR model identifier. Free-tier keys have no Pro quota. |
| `ARABIC_GEMINI_PRINTED_THINKING_LEVEL` | `low` | Direct printed request thinking level; also used by the startup probe. |
| `ARABIC_GEMINI_SEND_THINKING_CONFIG` | `true` | Send the client thinking configuration where supported. |
| `ARABIC_GEMINI_SEND_MEDIA_RESOLUTION` | `true` | Send the client media-resolution configuration where supported. |
| `ARABIC_GEMINI_TIMEOUT_SECONDS` | `120` | OCR provider request timeout. |
| `ARABIC_GEMINI_RETRY_AFTER_MAX_SECONDS` | `10` | Maximum bounded provider Retry-After delay. |
| `ARABIC_GEMINI_GATEWAY_BATCH_PAGES` | `1` | Pages per gateway request. |
| `ARABIC_GEMINI_GATEWAY_MAX_WAIT_SECONDS` | `120` | Gateway wait budget. |
| `ARABIC_GEMINI_REQUESTS_PER_MINUTE` | `5` | Requests per minute sent with each direct Google key; one OCR request per provider runs at a time. `0` turns pacing off. |
| `ARABIC_GEMMA_FALLBACK_MODEL` | `gemma4:31b-cloud` | Recoverable OCR fallback model. |
| `ARABIC_GEMMA_BASE_URL` | `https://ollama.com` | Fallback endpoint. Production Compose: `https://routerhub.si/v1` with model `gemma-4-26b`. |
| `ARABIC_GEMMA_API_STYLE` | `ollama` | `ollama` (native `/api/chat`) or `openai` (`/chat/completions`; production Compose). With `openai`, Ollama keys are never used and Compose sends `LLM_API_KEY`. |
| `ARABIC_GEMMA_API_KEYS` | empty | Fallback keys; `OLLAMA_API_KEY` is an accepted alias and the Compose source. |
| `ARABIC_OCR_DPI` | `200` | Rendered page resolution. |
| `ARABIC_GEMINI_MEDIA_RESOLUTION` | `HIGH` | OCR media-resolution value. |
| `ARABIC_OCR_SINGLE_REQUEST_MAX_PAGES` | `4` | Small-document single-request threshold. |
| `ARABIC_OCR_BATCH_PAGES` | `4` | Normal OCR page batch size. |
| `ARABIC_OCR_MAX_OUTPUT_TOKENS` | `32768` | Main OCR output-token cap. |
| `ARABIC_GEMMA_MAX_OUTPUT_TOKENS` | `8192` | Per-page fallback output-token cap. |
| `ARABIC_OCR_MAX_UNREADABLE_PAGE_SHARE` | `0.10` | Maximum unreadable-page share retained as explicit markers; the page budget is rounded down. |
| `ARABIC_MIN_BODY_CHAR_COUNT` | `20` | Minimum body letter count for language evidence. |
| `ARABIC_MIN_BODY_LETTER_SHARE` | `0.10` | Minimum Arabic body letter share. |
| `ARABIC_CLASSIFIER_OUTAGE_ENGLISH_PAGE_SHARE` | `0.80` | Clear-English page share required for the classifier-outage fallback, with no substantive Arabic body text. |
| `ARABIC_CLASSIFIER_CONFIDENCE_MIN` | `0.80` | General classifier acceptance threshold. |
| `ARABIC_HANDWRITTEN_CONFIDENCE_MIN` | `0.97` | Handwriting acceptance threshold. |
| `ARABIC_CLASSIFIER_BATCH_PAGES` | `2` | Classifier detail-check batch size. |

Model names here describe configured identifiers, not a guarantee of provider availability.
`probe_printed_flash` requires direct Google keys while OCR is enabled and never probes
the handwritten Pro model. A definitively invalid key/model combination can block startup;
quota, rate-limit and transient network failures are recorded as unconfirmed.

## Scheduled model availability

| Key | Default | Purpose |
| --- | --- | --- |
| `ENABLE_MODEL_AVAILABILITY_REFRESH` | `true` | Enable light-worker startup and scheduled catalog probes. |
| `MODEL_AVAILABILITY_REFRESH_HOURS` | `3` | Probe cadence in hours. |

`GET /models` reads the availability cache rather than making live completion requests.
See [feature 120](../05-features/08-models-and-configuration.md#120-scheduled-model-availability-refresh).

## Ingest profile

Which pipeline a document takes after chunking. Detail:
[ingestion-pipeline.md](../02-architecture/ingestion-pipeline.md).

| Key | Default | Purpose |
| --- | --- | --- |
| `INGEST_PROFILE` | `fast` | `fast` = a paper is complete once MinerU and the chunker have run: no whole-document embeddings or section summaries; figure-only retrieval indexing still runs when enabled. `full` = the historical chain, still honouring `PAPER_ONLY_MODE` below. |
| `VLM_MAX_CONCURRENCY` | `4` | Figure descriptions generated in parallel. The calls are network I/O, so a small pool turns wall-clock from the sum of every figure into roughly the slowest one. `1` restores sequential. ⚠ Concurrent load on one inference endpoint: a hosted one may rate-limit. |
| `SUMMARY_MAX_CONCURRENCY` | `3` | Section-summary calls in flight at once, counted across all worker processes. `1` restores one by one. A 429 is waited out (`Retry-After`, else 5 s doubling), at most 4 times. |

⚠ The profile applies **only to `doc_kind='paper'`**. A book always takes the full chain: it can
neither be stuffed into a context window nor usefully full-text scanned, so it still needs vectors
to be answerable.

⚠ Under `fast`, `documents.embedding_mode` is recorded as `'skipped'` with reason `fast_ingest`,
and the document reaches `status='complete'` inside `run_pipeline_sync` rather than at the end of
the Celery chain. Optional figure descriptions and figure-only vectors are indexed afterward and
do not delay readiness or change the reader payload
([`pipeline_sync.py`](../../backend/app/extraction/pipeline_sync.py)).

## Paper agent

How a question is answered when there are no embeddings. Detail:
[chat-and-ask.md](../02-architecture/chat-and-ask.md).

| Key | Default | Purpose |
| --- | --- | --- |
| `PAPER_WHOLE_DOCUMENT_CONTEXT` | `False` | Whether a note may be answered by stuffing the **entire** paper into the prompt. Off by default: the model gets the anchor, its neighbours and the contents index, and pulls the rest with `SECTION`/`SEARCH`/`READ`. ⚠ Turning this on reverts to pre-2026-08-18 behavior for any paper under the ceiling below. |
| `WHOLE_PAPER_MAX_TOKENS` | `120000` | The ceiling that applies **only when the key above is `True`**: stuff the document when `SUM(chunks.token_count)` is at or below this. ⚠ `token_count` is a `len/4` heuristic that undercounts math and tables, so leave headroom below the model's real window. |
| `PAPER_AGENT_MAX_STEPS` | `4` | Tool rounds an **anchored** note gets before the model is forced to answer with what it has. |
| `PAPER_AGENT_HOLISTIC_MAX_STEPS` | `6` | Tool rounds a **whole-paper** question gets (asked from the assistant panel). Higher because there is no anchor doing half the retrieval: the agent must find the relevant sections before it can read them. |
| `PAPER_AGENT_READ_MAX_CHUNKS` | `40` | Ceiling on one `READ` or `SECTION` range, so a greedy request cannot blow the context window. Enforced in SQL. |
| `PAPER_AGENT_SEARCH_LIMIT` | `8` | Ceiling on hits returned by one `SEARCH`. |
| `PAPER_AGENT_WEB_LIMIT` | `4` | Ceiling on results returned by one `WEB` call. Small on purpose: web extracts are long, and three good sources beat eight that crowd the paper's own text out of the prompt. |
| `PAPER_AGENT_OPENING_BLOCKS` | `6` | How many opening blocks a whole-paper question is shown as orientation, normally title, authors, abstract. Unused on the anchored path, which shows the anchor's neighbours instead. |
| `PAPER_AGENT_MAP_STRIDE` | `12` | Only used when a paper has **no detected headings**: sample every Nth block as a stand-in contents index, so the model still gets a map. |

## Study agent

Answering across a group of papers. Detail:
[chat-and-ask.md § Part 1b](../02-architecture/chat-and-ask.md#part-1b-the-study-agent-the-desk).

| Key | Default | Purpose |
| --- | --- | --- |
| `STUDY_AGENT_MAX_STEPS` | `8` | Tool rounds a desk question gets. Higher than either paper-agent budget because the first round or two go on working out **which** papers the question turns on, before any of them has been read. |
| `STUDY_MAX_PAPERS` | `24` | Ceiling on one study's membership, enforced with a `400` on `PUT /studies/{id}/papers`. The index is headings only, so the prompt cost is modest, but every paper is a full chunk load on every question. |

## Paper-only mode

⚠ `[historical]` for papers: superseded by `INGEST_PROFILE=fast`, which skips more than just
embeddings. These keys still govern the `full` profile and books.

Skip the embedding pass for documents that fit whole in the chat model's context. Design and
rationale: [paper-only-embedding-skip.md](../plans/paper-only-embedding-skip.md).

| Key | Default | Purpose |
| --- | --- | --- |
| `PAPER_ONLY_MODE` | `false` | Master switch. Default off so upgrading changes nothing. ⚠ Only segment S1 has landed: with this on, a skipped document's GLOBAL route degrades to full-text search alone until S2 adds the stuffing fallback. |
| `PAPER_ONLY_MAX_TOKENS` | `50000` | Skip only when `SUM(chunks.token_count)` is at or below this. ⚠ Not set near the model's full window: the body shares it with the system prompt, history, and the answer, and `token_count` is a `len/4` heuristic that undercounts math and tables. |

The decision is made **once, at ingestion**, and stored in `documents.embedding_mode`
(`'embedded'` | `'skipped'`) with `embedding_skip_reason`. It is never re-derived, so changing
either setting cannot retroactively reclassify a library that is already ingested.

⚠ `doc_kind` is a **guard, not the gate**: a book is never skipped, but `doc_kind` defaults to
`'paper'` for every document predating the book/paper chooser, so gating on it alone would sweep
in the entire existing library. The gate is measured token count.

## Chat behavior

| Key | Default | Purpose |
| --- | --- | --- |
| `LOCAL_CONTEXT_WINDOW` | `3` | Chunks on each side of the anchor. Used by the LOCAL route **and** by the paper agent for the window around a note's anchor. |
| `GUARDRAIL_SKIP_IN_PAPER` | `true` | Skip the topic guardrail while reading a paper: paper Q&A is in-scope by definition, so this removes a model call per question. |
| `CHAT_NUM_PREDICT` | `0` | Cap on answer length. `0` = uncapped. |
| `MAX_CONCURRENT_ASKS` | `3` | Concurrent `/ask` per uvicorn worker; protects Ollama from OOM. |
| `ASK_MAX_INFLIGHT_PER_USER` | `1` | Heavy LLM requests (ask, notes, study chat) one user may run at once; the next gets 429. |
| `ASK_ACQUIRE_TIMEOUT_S` | `60` | Seconds a request waits for a free LLM slot before answering 503 "busy, try again". |

## Web search

Serves the EXTERNAL chat route, the research agent, and the paper agent's `WEB` tool. Dispatch
lives in [`app/search/web.py`](../../backend/app/search/web.py); every caller imports from there
and never from a provider module.

| Key | Default | Purpose |
| --- | --- | --- |
| `WEB_SEARCH_PROVIDER` | `auto` | `auto` \| `tavily` \| `linkup` \| `exa` \| `serpapi` \| `duckduckgo` \| `none`. `auto` tries every configured key below in cascade order and falls through to the next the moment one errors or returns zero results. Pinning to one name forces exactly that provider with no fallback (debugging only). `none` makes every web call return `[]` and withdraws the `WEB` tool from the paper agent — the only way to fully disable web search, since `duckduckgo` needs no key. |
| `TAVILY_API_KEY` | (empty) | Key from <https://app.tavily.com>. Free tier is 1,000 searches/month **per key**. ⚠ Accepts a **comma-separated list** — the client rotates through them, moving to the next when one is exhausted or rejected, and only falls through to Linkup once every key is spent. More free headroom = more keys, no code change. |
| `TAVILY_SEARCH_DEPTH` | `basic` | `basic` (1 credit, fast) or `advanced` (2 credits, deeper extraction, better recall on niche research queries). |
| `LINKUP_API_KEY` | (empty) | Key from <https://app.linkup.so>. Real page content per result, plus a proper image-search mode. |
| `EXA_API_KEY` | (empty) | Key from <https://exa.ai>. Neural/semantic search, strong on academic sources. No image-search endpoint — a document index, not a SERP. |
| `SERPAPI_API_KEY` | (empty) | Key from <https://serpapi.com>. Genuine Google SERP data (organic + image results) via a paid scraping API — the current Google SERP integration; the Google APIs themselves are not active providers. |
| *(none — `ddgs` library)* | always on | DuckDuckGo via the `ddgs` package. Last in the cascade, no key, no quota — the one provider that's always "configured". Least reliable of the five: it scrapes an undocumented endpoint, since DuckDuckGo has no official search API. |

⚠ **Web-search data flow:** a selected provider receives the query string. Search callers do not
send paper text, chunks, or chat history. This statement is specific to web search: configured
cloud models, managed article fetchers, enabled Arabic OCR, and optional article-image generation
have separate external data flows. See [overview.md §7](../02-architecture/overview.md#7-network-and-data-boundaries).

⚠ **`/api/v1/health` does not probe Tavily.** Tavily exposes no health endpoint, so the only way to
verify a key is to spend a search credit, and the container healthcheck polls `/health` every 30
seconds. `health.web_search` therefore reports "a key is configured", not "the key works"; a bad key
surfaces as a logged `401` on the first real search.

## Article scraping

Fronts the article-import fetch (`POST /papers/import-url`) ahead of this box's own free direct
fetch. Dispatch lives in
[`app/services/article_extraction.py::fetch_resource`](../../backend/app/services/article_extraction.py);
each runs a real browser on its own infrastructure, which can get past a JS bot-challenge
(Cloudflare, etc.) no plain HTTP client — however good its headers — ever can. See that module's
own docstring for the full cascade order and reasoning.

| Key | Default | Purpose |
| --- | --- | --- |
| `FIRECRAWL_API_KEY` | (empty) | Key from <https://firecrawl.dev>. First in the cascade. Free tier includes a monthly credit allowance, no card required. |
| `CRW_API_KEY` | (empty) | Key from <https://fastcrw.com/register>. Second in the cascade — a self-described "Firecrawl-compatible" managed scrape API (confirmed via its own OpenAPI spec: same response shape). Free credits, no card required. |
| *(reuses `TAVILY_API_KEY` above)* | — | A third, separate LAST-resort tier (`try_tavily_extract_fallback`), tried only once even the free direct fetch has failed. Structurally different from the other two: Tavily's `/extract` endpoint returns already-extracted text, never HTML, so it can save an article from failing outright but leaves nothing for the raw-snapshot save (`services/article_crawl.py`) to work with. |

⚠ Leaving both `FIRECRAWL_API_KEY` and `CRW_API_KEY` empty is not a broken configuration — the
cascade just skips straight to the free direct fetch, which is exactly what article import already
did before these existed. They only change behavior for the pages that fetch would have failed on.

## Article thumbnail image generation

Optional generated covers for imported articles use Cloudflare Workers AI. If no usable account is
configured, the background task reports disabled and the imported article remains complete.
Compose passes both settings to the API and light worker; see the
[article thumbnail runbook](../runbooks/article-thumbnails.md).

| Key | Default | Purpose |
| --- | --- | --- |
| `CLOUDFLARE_AI_ACCOUNTS` | `(empty)` | Optional comma-separated failover list. Each entry has the placeholder shape `<account_id>:<token>`; provide actual credentials only through the runtime environment or a secret store, never in tracked files or documentation. |
| `CLOUDFLARE_IMAGE_MODELS` | `(empty → code defaults)` | Optional comma-separated model order. The default order is maintained in `app/services/cloudflare_images.py`; model identifiers are not repeated here. |

## Bibliography citations

Resolving a paper's own "[12]" citations (and the author/year enrichment on BibTeX/CSV export)
against Semantic Scholar — `search/semantic_scholar_client.py`. Separate from the web-search keys
above: a different provider for a different question ("what paper is this citation?").

| Variable | Default | Notes |
| --- | --- | --- |
| `SEMANTIC_SCHOLAR_API_KEY` | (empty) | Free key from <https://www.semanticscholar.org/product/api>, sent as `x-api-key`. ⚠ Effectively required: the unauthenticated tier 429s from this box on every call. Empty → every citation stays `resolve_status='unavailable'` (never cached as final; resolves on its next open once the key lands). |
| `SEMANTIC_SCHOLAR_MIN_INTERVAL_SECONDS` | `1.05` | The keyed tier allows **one request per second per key**, for the whole box. Every call — from any API worker, any reader, the export loop — waits its turn in one Redis-backed FIFO line (`core/pacer.py`) spaced this far apart; simultaneous readers are told their place ("in the queue — #3, the link will open shortly") and served in arrival order. |
| `SEMANTIC_SCHOLAR_MAX_ATTEMPTS` | `4` | Semantic Scholar's limiter is bursty: measured live (2026-09-11), a third to a half of correctly spaced requests still get 429. A 429 re-queues in the same line and backs off one extra interval per attempt; only when the attempts are spent does the citation show "unavailable" with a Retry. |

## Background jobs

| Key | Default | Purpose |
| --- | --- | --- |
| `REDIS_URL` | `redis://localhost:6379/0` | Celery broker + result backend. |
| `CELERY_BROKER_URL` | (falls back to `REDIS_URL`) | Override only. |
| `CELERY_RESULT_BACKEND` | (falls back to `REDIS_URL`) | Override only. |

## Security

| Key | Default | Purpose |
| --- | --- | --- |
| `CORS_ORIGINS` | `http://localhost:5173,http://localhost:3000,http://127.0.0.1:5173` | Comma-separated. Add your LAN address when serving the dev UI to other machines. Irrelevant in single-port SPA mode (same origin). |
| `RATE_LIMIT_PER_MINUTE` | `300` | Per-client-IP ceiling across `/api` (an IPv6 client counts by its /64). `0` disables. ⚠ In-memory and **per-process**: with `--workers 2` the real ceiling is 600. |
| `TURNSTILE_SECRET_KEY` | *(empty)* | Cloudflare Turnstile human check on `POST /auth/signup` and `/auth/login`. Empty means the check is **off** (local dev, tests). Set it only in the server's untracked `backend/.env`, never in git. Unset it and recreate the api container to switch enforcement off in an emergency. Signup fails closed (503) if Cloudflare is unreachable; login fails open, still rate-limited and still password-checked. Firebase password sign-in also REQUIRES this secret: without it Firebase mode stays off (one startup warning). |
| `TURNSTILE_SITE_KEY` | *(empty)* | The public widget key. Served to the SPA by `GET /auth/config`, and only while the secret is set. |
| `TURNSTILE_ALLOWED_HOSTNAMES` | `9xaipal.kl1.site,localhost` | Hostnames a solved widget may report. |
| `FIREBASE_API_KEY` | *(empty)* | Firebase web API key (a public identifier; still keep it in the untracked `backend/.env`). With `FIREBASE_PROJECT_ID` it switches Firebase password accounts on: create-account becomes name + email, the password is chosen from Firebase's mail, existing accounts are moved quietly at their next sign-in, "Forgot password?" exists. Empty means everything works exactly as before. See [auth.md](../02-architecture/auth.md#6-firebase-and-google-sign-in). |
| `FIREBASE_PROJECT_ID` | *(empty)* | The Firebase project id (the audience and issuer of its ID tokens). Both this and the key must be set. |
| `FIREBASE_AUTH_MODE` | `on` | `on` or `off`, read leniently (`OFF`, ` off `, `0`, `false`, `no` all mean off; empty or anything unknown means `on` with one warning), so a typo can never stop the API from starting. `off` is the instant fall-back: password sign-in returns to the local Argon2 hash. Migrated users who never changed their password get in with it; those who changed it in Firebase cannot (we never had the new one) and must use Google. Recreate the api container after changing it. |
| `GOOGLE_OAUTH_CLIENT_ID` | *(empty)* | Google OAuth client id. With the secret it switches Google sign-in on (independent of Firebase). Register `{PUBLIC_URL}/api/v1/auth/google/callback` as the redirect URI. |
| `GOOGLE_OAUTH_CLIENT_SECRET` | *(empty)* | Google OAuth client secret. Server `backend/.env` only; never in git, never logged. |
| `PUBLIC_URL` | *(empty)* | Public origin of the site, no trailing slash, for the Google redirect URI. **Required for Google sign-in**: with it empty, Google stays off and a warning is logged at startup (the redirect address is never guessed). Example: `https://pal.example.org`. |
| `MICROSOFT_OAUTH_CLIENT_ID` / `MICROSOFT_OAUTH_CLIENT_SECRET` | *(empty)* | Reserved. Nothing reads them yet and no Microsoft button is ever shown. |
| `SERVE_FRONTEND` | `true` (compose) | Serve the built SPA at `/` from the API container. |
| `SESSION_COOKIE_NAME` | `9xaipal_session` | Name of the httponly session cookie. |
| `SESSION_TTL_SECONDS` | `2592000` (30 days) | Sliding session expiry, refreshed on every authenticated request, so an active user is never logged out mid-session. |
| `SESSION_COOKIE_SAMESITE` | `lax` | `lax`, `strict`, or `none`. Set `none` only for a cross-site HTTPS SPA/API deployment; production cookies are Secure when `DEBUG=false`. |
| `MAX_ACTIVE_USERS` | `500` | Signup is open (no invite code). This is the concurrent-active-user cap that actually protects a single box with no autoscaling — everyone past it waits in a FIFO queue, auto-promoted the moment a slot frees. "Active" = made a request in the last `ACTIVE_WINDOW_SECONDS`, not "has a session" (sessions last 30 days). See [auth.md](../02-architecture/auth.md). |
| `ACTIVE_WINDOW_SECONDS` | `300` | How long since their last request before an idle user's slot frees automatically. Freed immediately on logout regardless of this. |
| `MAX_QUEUED_INGESTION_JOBS` | `50` | Hard ceiling on ingestion jobs queued or in progress. It applies across API processes; production Compose's ingest worker runs with concurrency 2. New uploads past the ceiling are rejected with 429. |
| `MAX_REQUEST_BODY_BYTES` | `2097152` (2 MiB) | Ceiling on every request body except upload and import-url, which have their own. A larger one gets 413 before any route reads it (408 if it stalls for 20 s, averages under 32 KiB/s after 30 s, or takes over 60 s). The ask routes take up to 45 MiB, for pictures, from admitted readers, one at a time each. One server process holds at most 200 MiB of request bodies at once. |
| `MAX_PDF_PAGES` | `10000` | A PDF with more pages, or one whose pages cannot be counted, fails its job with a plain message. |
| `AI_DAILY_PER_USER` / `AI_DAILY_TOTAL` | `500` / `3000` | AI answers, heavy AI re-runs and Arabic search's own model calls (past the limit it searches the words as typed) per UTC day, counted in Redis. An answer counts 1; re-chunk, summaries and reading order count 1 plus one per 10 pages (at most 100). Past it: 429 with `Retry-After`. `0` disables. |
| `SEARCH_DAILY_PER_USER` / `SEARCH_DAILY_TOTAL` | `500` / `3000` | The same for web searches (paid provider). |
| `IMPORTS_DAILY_PER_USER` / `IMPORTS_DAILY_TOTAL` | `100` / `400` | New uploads and link imports per UTC day, including a retry of a failed one. |
| `QUOTA_NEW_ACCOUNT_DAYS` | `3` | Accounts younger than this cannot use the last third of any daily total above. |

## MinerU weights

| Key | Default | Purpose |
| --- | --- | --- |
| `HF_TOKEN` / `HUGGING_FACE_HUB_TOKEN` | (empty) | Read by `huggingface_hub` for MinerU's ~5 GB first-run weight download. |

## Queue reliability and owner alerts

All values are environment-backed settings. Empty mail addresses or host disable email and leave failures in the database/logs. No email is sent from a failing task; a light-queue task sends plain text with STARTTLS.

| Variable | Default | Purpose |
| --- | --- | --- |
| `MAX_QUEUED_JOBS_PER_USER` | `5` | Per-owner queued/in-progress ingestion ceiling |
| `STALLED_JOB_MINUTES` | `45` | Heartbeat inactivity threshold, active-task allowance is three times this |
| `ALERT_EMAIL_TO` | empty | Owner recipient |
| `ALERT_EMAIL_FROM` | empty | Alert sender |
| `SMTP_HOST` | empty | SMTP server, empty disables sending |
| `SMTP_PORT` | `587` | STARTTLS port |
| `SMTP_USERNAME` | empty | Optional SMTP account |
| `SMTP_PASSWORD` | empty | Optional SMTP credential, inject outside version control |
| `ALERT_MAX_EMAILS_PER_DAY` | `20` | Atomic immediate-mail cap; summary is exempt |
| `ALERT_REPEAT_WINDOW_MINUTES` | `60` | Suppression window per normalized task/error fingerprint |

Existing `MAX_QUEUED_INGESTION_JOBS=50`, `MAX_UPLOAD_SIZE_MB=300`, `INGESTION_DISK_REFUSE_PERCENT=90`, `STORAGE_ROOT`, `REDIS_URL` and optional `CELERY_BROKER_URL` remain authoritative. Disk admission projects all expiring upload byte reservations against `INGESTION_DISK_REFUSE_PERCENT`, covering multipart spooling plus original/raw copies. Uploads also stop when less than `INGESTION_MIN_FREE_GB` (default 2) would be left free. One reader may keep `USER_STORAGE_MAX_MB` (default 5120, `0` disables) of original files. A server process reads 3 uploads at a time, 2 per reader; others wait up to 90 s before 503. SMTP retries use pending delivery leases; only successful immediate emails spend the daily cap or start repeat suppression. Compose passes queue settings to API/workers and mail settings to workers. Both compose files keep the embedded-beat light worker at exactly one replica. [Operator runbook](../runbooks/queue-reliability.md).
