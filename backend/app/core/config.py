"""Application settings loaded from environment variables."""

import re
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.logging import get_logger

logger = get_logger(__name__)
_CLOUDFLARE_ACCOUNT_ID_RE = re.compile(r"^[0-9a-f]{32}$")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application
    app_name: str = "9XAIPal"
    debug: bool = False

    # PostgreSQL
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "9xaipal"
    postgres_user: str = "9xaipal"
    postgres_password: str = "9xaipal_dev_password"

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def database_url_sync(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    # Storage
    storage_root: str = "app/storage"
    r2_bucket: str = ""
    r2_endpoint_url: str = ""
    r2_access_key_id: SecretStr = SecretStr("")
    r2_secret_access_key: SecretStr = SecretStr("")

    # MinerU (installed CLI for PDF extraction). MinerU 3.x ships the `mineru`
    # binary; the legacy `magic-pdf` 0.x package is abandoned.
    mineru_binary: str = "mineru"
    # OCR language hint for the pipeline backend.
    mineru_lang: str = "en"
    # When mineru isn't installed, allow degraded PyMuPDF text-only fallback.
    # Disabled by default so a missing extractor fails loudly instead of silently
    # producing low-quality output with no OCR/tables/math.
    allow_pymupdf_fallback: bool = False
    # Hard wall-clock timeout (seconds) for a single MinerU subprocess. A large
    # book (e.g. a 700-page PDF) through the full pipeline on CPU-only hardware
    # can take hours, so this defaults high. Lower it to fail fast on small docs.
    mineru_timeout_sec: int = 14400  # 4 hours

    # ── PDF extractor selection ─────────────────────────────────────────────
    # "mineru" (default, local high-quality), "vlm" (cloud Qwen3-VL via Ollama
    # Cloud — no torch/MinerU needed), or "pymupdf" (plain text fallback).
    extractor_provider: str = "mineru"
    extractor_vlm_model: str = "qwen3-vl:235b-cloud"  # confirm exact cloud tag; configurable
    extractor_vlm_dpi: int = 180
    extractor_vlm_max_pages: int = 0        # 0 = unlimited; guardrail for credit use
    extractor_vlm_concurrency: int = 3      # bounded to respect Ollama Cloud rate limits

    # ── Arabic document OCR (feature-flagged; separate from English extractors) ──
    arabic_ocr_enabled: bool = True
    arabic_processing_paused: bool = False
    arabic_handwritten_ocr_enabled: bool = True
    arabic_router_model: str = "qwen3-vl:4b-instruct"
    arabic_router_base_url: str = "http://localhost:11434"
    modelgateway_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("MODELGATEWAY_API_KEY", "modelgateway_api_key"),
    )
    # Optional second gateway key used for handwritten pages only (the "pro"
    # route), so that model's usage and balance can be kept apart.
    modelgateway_pro_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("MODELGATEWAY_PRO_API_KEY", "modelgateway_pro_api_key"),
    )
    modelgateway_base_url: str = Field(
        default="https://www.modelgateway.co",
        validation_alias=AliasChoices("MODELGATEWAY_BASE_URL", "modelgateway_base_url"),
    )
    gemini_api_keys_raw: str = Field(
        default="",
        validation_alias=AliasChoices("GEMINI_API_KEYS", "gemini_api_keys_raw"),
    )
    arabic_gemini_printed_model: str = "gemini-4-hydrogen"
    arabic_gemini_printed_thinking_level: Literal["low"] = "low"
    arabic_gateway_printed_model: str = "gemini-4-hydrogen"
    arabic_gateway_handwritten_model: str = "gemini-4-hydrogen"
    arabic_gemini_timeout_seconds: float = Field(default=120.0, gt=0)
    # Google counts requests per key (project) and per model; the free tier of
    # gemini-4-hydrogen allows 5 a minute, and a "high demand" 503 counts too
    # (measured 2026-12-08). 0 turns the pacing off (paid keys).
    arabic_gemini_requests_per_minute: int = Field(default=5, ge=0)
    arabic_gemini_retry_after_max_seconds: float = Field(default=10.0, ge=0, le=60)
    # Not a Pro model: free-tier Gemini keys have no Pro quota.
    arabic_gemini_handwritten_model: str = "gemini-4-hydrogen"
    arabic_gemini_send_thinking_config: bool = True
    arabic_gemini_send_media_resolution: bool = True
    arabic_gemini_gateway_batch_pages: int = Field(default=1, ge=1)
    arabic_gemini_gateway_max_wait_seconds: float = Field(default=120.0, ge=0)
    # With DEEPSEEK_API_KEY set, DeepSeek reads Arabic pages before Gemini (app/extraction/deepseek_ocr.py).
    arabic_deepseek_model: str = "deepseek-flash"
    arabic_deepseek_base_url: str = "https://api.deepseek.com"
    arabic_gemma_fallback_model: str = "gemma4:31b-cloud"
    arabic_gemma_base_url: str = "https://ollama.com"
    # How to talk to that endpoint: Ollama's native /api/chat, or any
    # OpenAI-compatible /chat/completions (set the base URL to its /v1 root).
    arabic_gemma_api_style: Literal["ollama", "openai"] = "ollama"
    arabic_gemma_api_keys_raw: str = Field(
        default="",
        validation_alias=AliasChoices(
            "ARABIC_GEMMA_API_KEYS",
            "OLLAMA_API_KEY",
            "arabic_gemma_api_keys_raw",
        ),
    )
    arabic_ocr_dpi: int = 200
    arabic_gemini_media_resolution: Literal["HIGH"] = "HIGH"
    arabic_ocr_single_request_max_pages: int = 4
    arabic_ocr_batch_pages: int = 4
    arabic_ocr_max_output_tokens: int = 32768
    # Gemma OCRs one page per request; a page of dense Arabic is a few thousand
    # tokens, and a runaway repetition loop hit the 32,768 cap in ~3.5 min.
    arabic_gemma_max_output_tokens: int = 8192
    # Share of a document's pages (rounded down) that may come back unreadable
    # from every provider before the whole document fails.
    arabic_ocr_max_unreadable_page_share: float = Field(default=0.10, ge=0, le=1)
    arabic_min_body_char_count: int = 20
    arabic_min_body_letter_share: float = Field(default=0.10, ge=0, le=1)
    # With the local classifier down, a document with no substantive Arabic
    # text still goes to MinerU when at least this share of its pages has a
    # clear English text layer (the rest being blank, figure, or scan pages).
    arabic_classifier_outage_english_page_share: float = Field(default=0.80, gt=0, le=1)
    arabic_classifier_confidence_min: float = Field(default=0.80, ge=0, le=1)
    arabic_handwritten_confidence_min: float = Field(default=0.97, ge=0, le=1)
    arabic_classifier_batch_pages: int = 2
    arabic_router_timeout_seconds: float = Field(default=600.0, gt=0)

    # Pipeline tracing (docs/superpowers/specs/2026-09-26-pipeline-tracing-design.md).
    # Off by default: with it off no OpenTelemetry object is ever created.
    trace_enabled: bool = False
    trace_max_text_chars: int = Field(default=8000, ge=200, le=200_000)
    phoenix_collector_endpoint: str = "http://phoenix:6006/v1/traces"
    phoenix_api_key: str = ""

    @property
    def gemini_api_keys(self) -> list[str]:
        return self._split_keys(self.gemini_api_keys_raw)

    @property
    def arabic_gemma_api_keys(self) -> list[str]:
        return self._split_keys(self.arabic_gemma_api_keys_raw)

    # ── LLM provider ────────────────────────────────────────────────────────
    # Which API answers questions. "auto" (default): use Ollama when it is
    # reachable at OLLAMA_BASE_URL, otherwise fall back to the first cloud
    # provider below with an API key set (openai → anthropic → xai →
    # deepseek); if neither exists, requests fail with instructions to add an
    # API key or an Ollama connection. Set explicitly to pin one backend:
    # "ollama", "openai" (GPT), "anthropic" (Claude), "xai" (Grok),
    # "deepseek", or "custom" (any OpenAI-compatible endpoint).
    llm_provider: str = "auto"
    # Generic key, used when LLM_PROVIDER is pinned explicitly. The
    # per-provider keys below also work in pinned mode and win when both set.
    llm_api_key: str = ""
    # Override the provider's default API base URL (required for "custom",
    # optional otherwise — e.g. an Azure/OpenRouter/proxy endpoint).
    llm_base_url: str = ""

    # Per-provider API keys — in auto mode the first non-empty one (in the
    # order above) is used when Ollama is unreachable.
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    xai_api_key: str = ""
    # Not active by default — set this and DEEPSEEK_CHAT_MODEL, then pin
    # LLM_PROVIDER=deepseek, when ready to switch to it.
    deepseek_api_key: str = ""
    # NVIDIA's OpenAI-compatible NIM endpoint (integrate.api.nvidia.com) —
    # last resort in the cloud cascade, reached only once Ollama and every
    # other configured cloud provider have failed. Comma-separated like
    # OLLAMA_API_KEY: NVIDIA's free tier caps each key at 40 requests/minute
    # (see resolver.py's throttle_nvidia_key), so multiple keys are separate
    # 40 RPM budgets, not a shared one. Also reached DIRECTLY, bypassing the
    # rest of the cascade entirely, whenever NVIDIA_CHAT_MODEL itself is
    # explicitly requested — see resolver.MODEL_PROVIDER_PINS.
    nvidia_api_key: str = ""

    # Chat model used when each cloud provider is active. CHAT_MODEL /
    # VLM_MODEL / CLASSIFIER_MODEL stay reserved for Ollama (and "custom"),
    # so switching backends never sends an Ollama tag to a cloud API.
    openai_chat_model: str = "gpt-4o"
    anthropic_chat_model: str = "claude-sonnet-4-6"
    xai_chat_model: str = "grok-4"
    # Note: DeepSeek models have no vision support — figure images can't be
    # described when DeepSeek is the active provider (captions still work).
    deepseek_chat_model: str = "deepseek-chat"
    # A NIM-hosted reasoning model — confirmed present on this account via a
    # live GET /v1/models call (2026-09-08), owned_by "meta" despite living
    # alongside NVIDIA's DeepSeek/Kimi/MiniMax/Yi entries. Burns real
    # completion tokens on hidden chain-of-thought before answering (~270
    # tokens of reasoning for a one-sentence reply, observed directly), so a
    # small CHAT_NUM_PREDICT override would truncate before real content
    # appears — the default (unset, no cap) is what was actually verified
    # against this model.
    nvidia_chat_model: str = "meta/muse-glimmer-30b"

    # ── Cloud thinking / reasoning mode ─────────────────────────────────────
    # When True, sends ``reasoning_effort: "medium"`` to OpenAI-compatible
    # chat-completions endpoints for reasoning models (o1, o3-mini, o4-mini,
    # etc.). Only affects providers/models that support it; silently ignored
    # for Anthropic, xAI, DeepSeek, Ollama, and non-reasoning models.
    # Make sure your active chat model is a reasoning model before enabling.
    cloud_thinking_mode: bool = False

    # ── Embedding provider ──────────────────────────────────────────────────
    # "auto" (default): Ollama when reachable, else OPENAI_API_KEY — only
    # OpenAI offers an embedding API among the cloud providers above
    # (Anthropic/xAI/DeepSeek don't). Pin to "ollama", "openai", or "custom"
    # (OpenAI-compatible /embeddings endpoint) to force one. Key/base-url fall
    # back to the llm_* values when left empty.
    embedding_provider: str = "auto"
    embedding_api_key: str = ""
    embedding_base_url: str = ""

    # Embedding model used when each cloud provider is active. EMBEDDING_MODEL
    # stays reserved for Ollama (and "custom").
    openai_embedding_model: str = "text-embedding-3-small"

    # Ollama (local default backend; model names live in .env)
    ollama_base_url: str = "http://localhost:11434"
    # Optional API key for hosted/protected Ollama endpoints (leave empty for
    # local). ⚠ Accepts a COMMA-SEPARATED LIST, same as tavily_api_key: each
    # key becomes its own entry in the chat cascade, so an exhausted or
    # rate-limited key falls through to the next one with the same prompt.
    ollama_api_key: str = ""
    chat_model: str = "gemma4:26b"
    # Vision model for figure descriptions / image questions. Empty = reuse
    # chat_model (set it only when a separate multimodal model should handle
    # vision, e.g. a smaller VLM).
    vlm_model: str = ""
    embedding_model: str = "qwen3-embedding:0.6b"

    @property
    def effective_vlm_model(self) -> str:
        return self.vlm_model or self.chat_model

    # How many figure descriptions to generate concurrently at ingestion.
    # The VLM calls are pure network I/O, so running them in a small thread
    # pool turns total wall-clock from the SUM of every figure into roughly the
    # slowest one. Measured 2026-07-25 on a 14-page paper: sequential was
    # 190+210+72 = 472s, i.e. 86% of a 549s ingestion.
    # Keep this modest — it is concurrent load on one inference endpoint, and a
    # hosted one may rate-limit. 1 restores the old sequential behaviour.
    vlm_max_concurrency: int = 4
    # Section-summary calls in flight at once, counted across all worker processes (not per paper).
    summary_max_concurrency: int = Field(default=3, gt=0)

    # Whether ingestion auto-generates a VLM description for every figure.
    # Each one is a cloud VLM call (see effective_vlm_model) — off saves that
    # cost/time for readers who would rather look at the figure themselves.
    # Section summaries are unaffected; this only skips the figure-describer
    # phase.
    generate_figure_descriptions: bool = True

    # Bound interactive query embedding so library search can degrade to
    # full-text search while the local embedding model is under load.
    query_embedding_timeout_s: float = Field(default=8.0, gt=0)
    bulk_embedding_max_inflight: int = Field(default=1, gt=0)
    bulk_embedding_batch_size: int = Field(default=4, gt=0)
    # Must outlive the synchronous embedding HTTP timeout (300 seconds).
    bulk_embedding_semaphore_ttl_s: int = Field(default=360, gt=300)

    # How many embedding batches (see embed_document_chunks_sync's batch_size)
    # run concurrently against the embedding backend. Measured directly on
    # this deployment's local Ollama (qwen3-embedding:0.6b, 6-core host): a
    # single batch request occupies only ~2.8 cores server-side, and
    # one-request-per-chunk is ~13x slower than batching at all — so a couple
    # of batches in flight uses the box's other idle cores. Kept modest like
    # vlm_max_concurrency: local CPU inference degrades under oversubscription
    # rather than just queuing, unlike a hosted rate-limited endpoint.
    embedding_max_concurrency: int = 2

    # ── Latency tuning ──────────────────────────────────────────────────────
    # Small, fast model used ONLY for cheap classification (router + guardrail).
    # Leave empty to reuse chat_model. Pointing this at a 1–3B model (e.g.
    # "llama3.2:3b", "gemma2:2b") removes two big-model calls from the critical
    # path of every question — usually the single biggest /ask speedup.
    classifier_model: str = ""
    # How long Ollama keeps a model resident after a call. Without this the big
    # chat model is unloaded between requests and every question pays a cold
    # reload. "-1" = keep forever, "30m" = 30 minutes, "0" = unload immediately.
    ollama_keep_alive: str = "30m"
    # Cap the answer length so generation can't run away on slow hardware.
    # 0 = uncapped (model decides). Classification calls are capped separately.
    chat_num_predict: int = 0
    # Skip the LLM topic-guardrail when the user is reading a paper. Paper Q&A is
    # in-scope by definition, so this removes a whole model call per question.
    guardrail_skip_in_paper: bool = True
    # After every AI answer, run one extra model call that checks each claim
    # against the passages it cites and flags what the paper does not
    # actually say (chat/grounding.py). One call per answer; free on a local
    # model, cents on a cloud one. Off = answers render exactly as before,
    # with no verdicts at all — never a false "verified".
    grounding_check: bool = True

    @property
    def effective_classifier_model(self) -> str:
        return self.classifier_model or self.chat_model

    @staticmethod
    def _split_keys(raw: str) -> list[str]:
        """Parse a comma-separated credential setting into a list.

        Several providers hand out per-key free allowances, so the natural
        way to get more headroom is more keys rather than a paid plan. Both
        OLLAMA_API_KEY and TAVILY_API_KEY therefore accept either a single
        key (unchanged behavior) or a comma-separated list, which the
        respective clients rotate through. Blanks and stray whitespace are
        dropped so a trailing comma or a wrapped .env line can't inject an
        empty key that would fail every request it served.
        """
        return [k.strip() for k in (raw or "").split(",") if k.strip()]

    @property
    def ollama_api_keys(self) -> list[str]:
        """Every configured Ollama key, in cascade order. May be empty."""
        return self._split_keys(self.ollama_api_key)

    @property
    def nvidia_api_keys(self) -> list[str]:
        """Every configured NVIDIA key, in rotation order. May be empty."""
        return self._split_keys(self.nvidia_api_key)

    @property
    def tavily_api_keys(self) -> list[str]:
        """Every configured Tavily key, in rotation order. May be empty."""
        return self._split_keys(self.tavily_api_key)

    @property
    def cloudflare_ai_accounts(self) -> list[tuple[str, str]]:
        """Configured (account id, token) pairs; malformed entries are ignored."""
        accounts = []
        for index, entry in enumerate(self._split_keys(self.cloudflare_ai_accounts_raw), start=1):
            account_id, separator, token = entry.partition(":")
            if not separator:
                logger.warning(
                    "Ignoring Cloudflare AI account entry %d without an account/token separator",
                    index,
                )
                continue
            account_id = account_id.strip()
            if not _CLOUDFLARE_ACCOUNT_ID_RE.fullmatch(account_id):
                logger.warning(
                    "Ignoring Cloudflare AI account entry %d with an invalid account ID",
                    index,
                )
                continue
            if not token.strip():
                logger.warning(
                    "Ignoring Cloudflare AI account entry %d without a token",
                    index,
                )
                continue
            accounts.append((account_id, token.strip()))
        return accounts

    @property
    def cloudflare_image_models(self) -> list[str]:
        """Optional image model order, with blanks removed."""
        return self._split_keys(self.cloudflare_image_models_raw)

    # ── Ingest profile ──────────────────────────────────────────────────────
    # "fast" (default): a paper is DONE the moment MinerU has extracted it and
    # the chunker has run. No whole-document embedding pass or section
    # summaries; figure descriptions and figure-only vectors may still be
    # generated asynchronously when GENERATE_FIGURE_DESCRIPTIONS is enabled.
    # Everything the model needs is derived at question time by
    # app.chat.paper_agent (whole-document stuffing, or full-text SEARCH/READ
    # over chunks when the paper is too large to stuff).
    #
    # "full": the historical chain (embeddings → summaries → figure
    # descriptions), still honouring paper_only_mode below.
    #
    # ⚠ The profile only applies to doc_kind='paper'. Books are far too large
    # to stuff or to full-text-scan usefully, so they always take the full
    # chain regardless of this setting.
    ingest_profile: str = "fast"

    @property
    def fast_ingest(self) -> bool:
        return self.ingest_profile.strip().lower() == "fast"

    # ── Paper agent (answering without embeddings) ──────────────────────────
    # Whether a note may be answered by stuffing the ENTIRE paper into the
    # prompt.
    #
    # ⚠ Default False, and that default is the product decision. A note is a
    # question about one passage the reader is pointing at; handing the model
    # forty pages of unrelated prose buys nothing, costs the whole prompt, and
    # measurably dilutes the answer — the model starts describing the paper
    # instead of the sentence. The anchored path gives it the quote, its
    # neighbours, and the paper's contents index, and lets it pull the rest
    # itself with SEARCH / READ / SECTION.
    #
    # Set True to restore the old behavior for papers under
    # whole_paper_max_tokens.
    paper_whole_document_context: bool = False
    # The ceiling that applies when the setting above is True.
    # ⚠ token_count is len(plain_text)/4 — a character heuristic that
    # undercounts math and tables badly. Leave headroom below the real window.
    whole_paper_max_tokens: int = 120_000
    # How many SEARCH/READ rounds the agent may run before it is forced to
    # answer with whatever it has gathered.
    paper_agent_max_steps: int = 4
    # Ceiling on how many chunks a single READ may pull back, so one greedy
    # range request cannot blow the context window.
    paper_agent_read_max_chunks: int = 40
    # Ceiling on how many chunks a single SEARCH may return as hits.
    paper_agent_search_limit: int = 8
    # How many blocks the contents index falls back to sampling when a paper
    # has no detected headings at all, so the model still gets a map of it.
    paper_agent_map_stride: int = 12
    # Ceiling on results returned by one WEB call. Kept small: web extracts are
    # long, and three good sources beat eight that crowd out the paper's own
    # text in the prompt.
    paper_agent_web_limit: int = 4
    # How many rounds a HOLISTIC question gets (asked from the panel about the
    # whole paper rather than about a passage). Higher than the anchored
    # default because there is no anchor doing half the retrieval work: the
    # agent has to find the relevant sections before it can read them.
    paper_agent_holistic_max_steps: int = 6
    # How many opening blocks a holistic question is shown as orientation —
    # normally title, authors, and abstract. The contents index says what
    # exists; this says what the paper claims to be about.
    paper_agent_opening_blocks: int = 6

    # ── Study agent (answering across a group of papers) ────────────────────
    # Tool rounds a desk question gets. Higher than either paper-agent budget
    # because the first round or two are usually spent working out WHICH papers
    # the question turns on, before any of them has been read.
    study_agent_max_steps: int = 8
    # Ceiling on papers one study may hold. The index is headings only, so the
    # prompt cost is modest, but every paper is a full chunk load per question —
    # this is a guard against a study of the entire library.
    study_max_papers: int = 24

    # ── Paper-only mode ─────────────────────────────────────────────────────
    # Skip the embedding pass for documents small enough to fit whole in the
    # chat model's context, serving GLOBAL from full-text search + document
    # stuffing instead of pgvector. See
    # docs/plans/paper-only-embedding-skip.md.
    #
    # Default False so upgrading changes nothing. The decision is made once, at
    # ingestion, and stored in documents.embedding_mode — it is never
    # re-derived, so flipping this (or the threshold) never reclassifies a
    # library that is already ingested.
    paper_only_mode: bool = False
    # Skip only when SUM(chunks.token_count) is at or below this.
    # NOT set near the model's full context: the document body has to share the
    # window with the system prompt, conversation history, and the answer.
    # ⚠ token_count is len(plain_text)/4 — a character heuristic that
    # undercounts math and tables badly, which is most of what this app ingests.
    # 50k against a 262k window absorbs that error; 250k would not.
    paper_only_max_tokens: int = 50_000

    # LOCAL context window size (number of chunks on each side of the current one)
    local_context_window: int = 3   # Increased from 2 for better "see surrounding" experience

    # Stored embedding dimension. Embeddings larger than this are truncated and
    # re-normalized (valid for MRL-trained models: qwen3-embedding,
    # text-embedding-3-*); smaller ones are zero-padded.
    # Keep ≤ 2000: pgvector's HNSW index has a hard 2000-dim limit, and without
    # the index every search is a brute-force scan of all embeddings.
    # Changing this triggers an automatic re-embed of the library on next start.
    vector_dimension: int = 1024

    # Arabic full-text matching. The exact simple-config leg remains active;
    # Snowball contributes a lower-weight score when enabled.
    arabic_fts_stemming_enabled: bool = True
    arabic_fts_v2_enabled: bool = True
    arabic_query_understanding_enabled: bool = True
    rerank_arabic_enabled: bool = True
    rerank_english_enabled: bool = False
    rerank_candidates: int = 30
    # Off: measured on the Arabic golden set (2026-09-30), prefixing title and
    # section to every passage lowered MRR@10 from 0.542 to 0.497 without the
    # re-ranker and from 0.803 to 0.762 with it.
    contextual_embeddings_arabic_enabled: bool = False

    # ── Web search ──────────────────────────────────────────────────────────
    # Which provider(s) serve the EXTERNAL route, the research agent, and the
    # paper agent's WEB tool. "auto" (default): try every configured provider
    # in priority order — tavily, linkup, exa, serpapi, duckduckgo —
    # and fall through to the next the moment one errors or returns zero
    # results. A query never goes unanswered just because the first provider
    # in line is down or out of quota; duckduckgo needs no key at all, so
    # "auto" always has at least one provider to fall back to. Pin to one
    # name to force exactly that provider with no fallback (debugging only),
    # or "none" to disable web search entirely. See app/search/web.py.
    #
    # ⚠ The first four are hosted third parties: the query string reaches
    # them. duckduckgo is a scrape via the `ddgs` library, not a hosted API,
    # but the query still leaves the machine either way. None of them ever
    # receives paper text, chunks, or chat history — only the query itself.
    web_search_provider: str = "auto"

    # Tavily (https://tavily.com) — search built for agents: ranked, already
    # extracted page content instead of a SERP that still needs scraping.
    # ⚠ Accepts a COMMA-SEPARATED LIST of keys. Each Tavily key has its own
    # monthly free allowance, so the client rotates: when one is exhausted
    # or rejected it moves to the next, and only reports failure once every
    # key is spent. A single key still works exactly as before.
    tavily_api_key: str = ""
    # Cloudflare Workers AI accounts in failover order. Each entry is
    # <account_id>:<api_token>; the whole value is comma-separated.
    cloudflare_ai_accounts_raw: str = Field(
        default="",
        validation_alias=AliasChoices("CLOUDFLARE_AI_ACCOUNTS", "cloudflare_ai_accounts_raw"),
    )
    # Optional comma-separated image model order. Empty uses the defaults in
    # services/cloudflare_images.py.
    cloudflare_image_models_raw: str = Field(
        default="",
        validation_alias=AliasChoices("CLOUDFLARE_IMAGE_MODELS", "cloudflare_image_models_raw"),
    )
    # "basic" (one credit, fast) or "advanced" (two credits, deeper extraction
    # and better recall on niche research queries).
    tavily_search_depth: str = "basic"

    # Linkup (https://linkup.so) — agent-oriented search, real page content
    # per result plus a proper image-search mode.
    linkup_api_key: str = ""

    # Exa (https://exa.ai) — neural/semantic search over an indexed corpus,
    # strong on academic and technical sources. No image-search endpoint (a
    # document search engine, not a SERP) — search_images() is always [].
    exa_api_key: str = ""

    # Semantic Scholar (https://www.semanticscholar.org/product/api) — resolves
    # a paper's own bibliography entries ("[12] Cho et al., ..., 2014") to an
    # actual paper: title/authors/year plus arXiv ID, DOI and often a direct
    # open-access PDF URL in one call. ⚠ The unauthenticated tier is heavily
    # rate-limited (verified: every call from this box came back 429) — a free
    # key here is effectively required, not optional. Sent as the `x-api-key`
    # header; empty means "not configured" and the client returns
    # resolve_status='unavailable' rather than failing loudly.
    semantic_scholar_api_key: str = ""
    # The keyed tier allows ONE request per second per key, shared by every
    # API worker. All Semantic Scholar calls go through one Redis-backed FIFO
    # line (core/pacer.py) spaced this far apart; readers who arrive while
    # someone else's slot is pending are told their place and served in
    # order. Slightly over 1.0 so jitter between "slot time" and "socket
    # write" can't land two requests inside the same provider-side second.
    semantic_scholar_min_interval_seconds: float = 1.05
    # Semantic Scholar's limiter is bursty: measured live, a third to a half
    # of correctly spaced requests still get 429 — and on 2026-09-29, 9 of 12
    # at 1.05 s and half at 3 s. Each retry backs off exponentially (honouring
    # Retry-After, capped at 8 s) and then re-queues in the shared line, and a
    # 429 never opens the outage breaker (search/semantic_scholar_client.py).
    semantic_scholar_max_attempts: int = 6

    # SerpApi (https://serpapi.com) — a paid scraping API returning genuine
    # Google SERP data (organic_results / images_results). This is the only
    # way Google's index is reached now: the Google APIs themselves were
    # removed 2026-09-01 (grounding was geo-blocked; Custom Search bills
    # past 100 queries/day, and nothing here should be able to cost money).
    serpapi_api_key: str = ""

    # DuckDuckGo needs no key — the `ddgs` library scrapes it directly. Last
    # in the cascade and always "configured": see app/search/web.py and
    # app/search/duckduckgo_client.py.

    # ── Article scraping ─────────────────────────────────────────────────────
    # Managed scrape APIs that front app/services/article_extraction.py's
    # article-import fetch, ahead of this box's own free direct fetch. Each
    # runs a real browser on its own infrastructure, which can get past a JS
    # bot-challenge (Cloudflare, etc.) no plain HTTP client — however good its
    # headers — ever can. Tried in this order, each circuit-broken
    # independently, falling through to the next on any failure; the free
    # direct fetch is always the last tier, so an unconfigured/exhausted key
    # here degrades to today's behavior rather than breaking imports.
    #
    # Tavily Extract is a THIRD, separate last-resort tier (see
    # try_tavily_extract_fallback), reusing tavily_api_key above — no
    # extra setting needed for it.

    # Firecrawl (https://firecrawl.dev) — first in the cascade.
    firecrawl_api_key: str = ""

    # CRW (https://fastcrw.com) — a Firecrawl-response-compatible managed
    # scrape API, tried second.
    crw_api_key: str = ""

    # Upload limits. 300, not 100: this is a private box for Khaled and a
    # few friends, and the library holds whole books and long theses — a
    # scanned textbook is routinely 200 MB+. (Was 500; lowered 2026-11 to
    # bound the disk and worker time one upload can take.) The number is safe to be
    # generous with because the upload is streamed to disk in 1 MB chunks
    # with the count checked as it goes (docs/issues/010), so the cap
    # bounds disk, not API-worker memory. ⚠ nginx enforces its own copy
    # (client_max_body_size in backend/nginx/9xaipal.conf); raise both or
    # the browser sees nginx's bare 413 page before this value matters.
    max_upload_size_mb: int = 300
    # Ceiling on the body of every other request (app/core/body_limit.py).
    max_request_body_bytes: int = 2 * 1024 * 1024
    # A PDF with more pages than this is not extracted. A 10,000-page book is
    # the largest this box is designed for (see celery_app's visibility timeout).
    max_pdf_pages: int = 10_000
    # Daily ceilings, per user and for the whole box (app/core/quota.py and
    # services/ingestion.py). 0 turns one off.
    ai_daily_per_user: int = 500
    ai_daily_total: int = 3000
    search_daily_per_user: int = 500
    search_daily_total: int = 3000
    imports_daily_per_user: int = 100
    imports_daily_total: int = 400
    quota_new_account_days: int = 3        # younger accounts cannot use the last third of a daily total
    # Hard ceiling on ingestion jobs that are queued or in progress at once
    # (see app/services/ingestion.py::create_ingestion_job) — Celery runs
    # this box's extraction pipeline at --concurrency=1, so this is what
    # stops an extreme burst of uploads from growing disk/DB rows without
    # bound; a fresh upload past the ceiling is rejected with a clear error
    # instead of silently queuing forever.
    max_queued_ingestion_jobs: int = 50
    max_queued_jobs_per_user: int = 5
    stalled_job_minutes: int = 45
    alert_email_to: str = ""
    alert_email_from: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    alert_max_emails_per_day: int = 20
    alert_repeat_window_minutes: int = 60

    # Refuse to accept or start an ingestion once the disk under storage_root
    # is this full — see app.services.ingestion.check_disk_headroom. The
    # host's disk-watchdog cron emails at 80%, so this is the backstop.
    ingestion_disk_refuse_percent: int = 90
    ingestion_min_free_gb: float = 2.0     # and never less free space than this, however large the percent allows
    user_storage_max_mb: int = 5 * 1024    # the original files one reader may keep; 0 turns it off

    # Max characters of a chunk's text sent to the embedder. Ollama's
    # /api/embed hard-400s when inputs exceed the model context window (dense
    # tables tokenize heavily — ~3000 chars is a safe ceiling for local
    # models). Cloud embedders have larger windows; raise this accordingly.
    embed_max_chars: int = 3000

    # ── Security ────────────────────────────────────────────────────────────
    # Comma-separated list of allowed browser origins. Add your LAN address
    # (e.g. "http://192.168.1.50:5173") when serving the dev frontend to other
    # machines. Irrelevant in single-port SPA mode (same origin, no CORS).
    cors_origins: str = "http://localhost:5173,http://localhost:3000,http://127.0.0.1:5173"
    # Per-client-IP request ceiling across all /api routes. Generous enough for
    # the UI's polling, low enough to blunt scripted abuse. 0 disables.
    rate_limit_per_minute: int = 300
    # Direct peers allowed to tell us the real client address (X-Real-IP /
    # X-Forwarded-For): loopback, and the docker bridge range, where nginx's
    # connection arrives from the network gateway. See app/core/client_ip.py.
    trusted_proxy_cidrs: str = "127.0.0.0/8,::1/128,172.16.0.0/12"
    # Fair sharing of the global LLM slots (app/api/deps.py::ask_slot). One
    # user may have this many heavy LLM requests (ask, notes, study chat)
    # running at once, and a request that cannot get a global slot within the
    # timeout is answered "busy, try again" instead of waiting forever.
    ask_max_inflight_per_user: int = 1
    ask_acquire_timeout_s: float = 60.0

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    # ── Auth ─────────────────────────────────────────────────────────────────
    # Signup is open — anyone can create an account, no invite code (removed
    # 2026-09-01). See app.core.capacity for what actually protects a single
    # box with no autoscaling from a burst of new signups all showing up at
    # once.
    #
    # Session cookie name and sliding TTL. Refreshed on every authenticated
    # request, so an active user is never logged out mid-session; an idle one
    # expires this many seconds after their last request.
    session_cookie_name: str = "9xaipal_session"
    session_ttl_seconds: int = 60 * 60 * 24 * 30  # 30 days
    # Set SESSION_COOKIE_SAMESITE=none when the SPA and API are on different
    # sites. Browsers require Secure alongside SameSite=None, so production's
    # existing DEBUG=false setting supplies it automatically.
    session_cookie_samesite: Literal["lax", "strict", "none"] = "lax"

    # ── Cloudflare Turnstile (human check on signup and login) ───────────────
    # See app/core/turnstile.py. The secret is what switches enforcement on:
    # unset (local dev, tests) means the check is skipped. The site key is
    # public; the frontend learns it from GET /auth/config, which returns it
    # only while the secret is set, so the widget and the check never disagree.
    turnstile_secret_key: str = ""
    turnstile_site_key: str = ""
    # Hostnames Cloudflare may report the solved widget was shown on.
    turnstile_allowed_hostnames: str = "9xaipal.kl1.site,localhost"

    @property
    def turnstile_hostname_list(self) -> list[str]:
        return [h.strip().lower() for h in self.turnstile_allowed_hostnames.split(",") if h.strip()]

    # ── Firebase password sign-in and Google sign-in (all optional) ──────────
    # See docs/02-architecture/auth.md and app/core/firebase.py. Everything here
    # is OFF while the values are empty, and the app then behaves exactly as it
    # did before these settings existed. The web API key and project id are
    # public identifiers; they still live only in the server's untracked
    # backend/.env, never in git.
    firebase_api_key: str = ""
    firebase_project_id: str = ""
    # "on" uses Firebase whenever both values above are set. "off" is the
    # instant fall-back switch: password sign-in goes back to the local hash
    # (see app/services/signin.py for who can still get in).
    # Read as plain text and normalised, never rejected: an operator who types
    # OFF, Off, 0, false or a value with a stray space must not stop the API from
    # starting, because this is the very switch used to rescue production.
    firebase_auth_mode: str = "on"
    # Google sign-in (server-side OIDC code flow). Independent of Firebase.
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    # The public origin of the site, for the Google redirect URI
    # ({public_url}/api/v1/auth/google/callback). Required for Google sign-in:
    # with it empty Google stays off (a warning is logged at startup).
    public_url: str = ""
    # Reserved for a later Microsoft sign-in. Nothing reads these yet and no
    # button is ever shown for it.
    microsoft_oauth_client_id: str = ""
    microsoft_oauth_client_secret: str = ""

    @field_validator("firebase_auth_mode", mode="before")
    @classmethod
    def _normalise_firebase_auth_mode(cls, value):
        text = str(value if value is not None else "").strip().lower()
        if text in ("off", "0", "false", "no"):
            return "off"
        if text not in ("", "on", "1", "true", "yes"):
            # Unknown words fall back to the default and say so once.
            get_logger(__name__).warning("FIREBASE_AUTH_MODE has an unknown value; using 'on'. Use 'off' to turn it off.")
        return "on"

    @property
    def firebase_configured(self) -> bool:
        """The Firebase switch is on and both values are set (whether or not Firebase mode can run)."""
        return self.firebase_auth_mode == "on" and bool(self.firebase_api_key and self.firebase_project_id)

    @property
    def firebase_enabled(self) -> bool:
        """Firebase password sign-in runs only with Turnstile configured as well: the human check is what
        bounds guessing at one account, since there is deliberately no per-account lock (see
        docs/02-architecture/auth.md, "Limits"). With the secret missing Firebase mode stays OFF, like Google
        without a PUBLIC_URL, and a warning is logged once at startup."""
        return self.firebase_configured and bool(self.turnstile_secret_key)

    @property
    def google_configured(self) -> bool:
        """Both Google values are set (whether or not Google sign-in can be offered)."""
        return bool(self.google_oauth_client_id and self.google_oauth_client_secret)

    @property
    def google_enabled(self) -> bool:
        """Google sign-in is offered only with a PUBLIC_URL: the redirect address must be the
        operator's own site, never a guess (a guessed address sends the callback somewhere else)."""
        return self.google_configured and bool(self.public_url.strip())

    @property
    def public_origin(self) -> str:
        return self.public_url.strip().rstrip("/")

    # ── Capacity: concurrent-active-user cap + waiting queue ────────────────
    # See app/core/capacity.py. "Active" = made an authenticated request in
    # the last ACTIVE_WINDOW_SECONDS, not "has a valid session" — a session
    # lasts 30 days, so that can never be the presence signal. A slot frees
    # automatically this many seconds after someone goes idle, or immediately
    # on logout.
    max_active_users: int = 500
    active_window_seconds: int = 300  # 5 minutes

    # Celery / Redis
    enable_model_availability_refresh: bool = True
    model_availability_refresh_hours: int = Field(default=3, gt=0)
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str | None = None
    celery_result_backend: str | None = None

    @property
    def effective_celery_broker_url(self) -> str:
        return self.celery_broker_url or self.redis_url

    @property
    def effective_celery_result_backend(self) -> str:
        return self.celery_result_backend or self.redis_url

    # Concurrency tuning for "my machine = server" with multiple simultaneous users.
    # These control SQLAlchemy async + sync pool sizes. Increase on a beefy machine
    # with many concurrent /ask or ingestion jobs. Decrease for very low-RAM setups.
    db_pool_size: int = 10
    db_max_overflow: int = 15


settings = Settings()
