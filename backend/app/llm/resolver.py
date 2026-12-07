"""Backend auto-detection: which AI provider(s) answer this process's calls.

With LLM_PROVIDER=auto (the default), chat calls go through a cascade, not a
single pick — see llm_cascade()/llm_cascade_sync() below, consumed by
app.llm.client's chat()/stream_chat()/chat_sync(). Priority order:

1. Ollama — if it answers at OLLAMA_BASE_URL, tried first with the CHAT_MODEL
   / VLM_MODEL / CLASSIFIER_MODEL / EMBEDDING_MODEL configured in .env.
2. Cloud APIs, one by one, every one with an API key in .env, in order:
   openai → anthropic → xai → deepseek. Each uses its own
   <PROVIDER>_CHAT_MODEL / <PROVIDER>_EMBEDDING_MODEL setting, never the
   Ollama model names.
3. Nothing configured → NoLLMConfigured, whose message tells the user exactly
   what to put in backend/.env.

Ollama passing its cheap reachability probe doesn't guarantee the real chat
call succeeds (wrong model pulled, OOM, a crash mid-generation) — client.py's
retry loop catches that too and falls through to the next configured
provider, the same "try each, fall through on failure" shape the web search
cascade uses (app/search/web.py).

Setting LLM_PROVIDER / EMBEDDING_PROVIDER explicitly pins a backend and skips
both the probing and the cascade — a pin means exactly that one provider, no
fallback, same rule as a pinned WEB_SEARCH_PROVIDER. The Ollama reachability
probe is cached briefly so the chain doesn't add a round trip to every model
call; the embedding choice is pinned for the process lifetime so one library
is never embedded by two different models within a run (embeddings have no
cascade — a mid-run backend switch would produce vectors the rest of the
library isn't comparable against).
"""

from __future__ import annotations

import itertools
import random
import time
from dataclasses import dataclass
from typing import Optional

import httpx

from app.api.errors import ModelUnavailable, NoLLMConfigured
from app.core import circuit_breaker, rate_limit
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# Default API base URLs per cloud provider. Anthropic is its official
# OpenAI-compatibility endpoint. LLM_BASE_URL / EMBEDDING_BASE_URL override
# these.
PROVIDER_BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "xai": "https://api.x.ai/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "nvidia": "https://integrate.api.nvidia.com/v1",
}

# Auto-detection order for chat. For embeddings only OpenAI applies.
#
# NVIDIA sits last: it's the "everything else has failed" backstop, not a
# preferred paid provider. It is ALSO special-cased in llm_cascade_sync
# below (multi-key rotation, like Ollama) rather than going through
# _cloud_llm_target's single-key path every other entry here uses.
CLOUD_PROVIDER_ORDER = ["openai", "anthropic", "xai", "deepseek", "nvidia"]
EMBEDDING_CLOUD_ORDER = ["openai"]

# A model name pinned to a provider skips the rest of the provider cascade.
# Explicit picker models that are not cloud-pinned are Ollama catalog models;
# they must not be sent to other APIs with the same model string.
MODEL_PROVIDER_PINS: dict[str, str] = {
    "meta/muse-glimmer-30b": "nvidia",
}

NO_LLM_MESSAGE = (
    "No AI backend is configured. Put your API key or your Ollama connection in "
    "backend/.env: either start Ollama (OLLAMA_BASE_URL is {ollama_url}) or set "
    "one of OPENAI_API_KEY, ANTHROPIC_API_KEY, XAI_API_KEY, "
    "DEEPSEEK_API_KEY, NVIDIA_API_KEY, then restart the backend."
)

NO_EMBEDDING_MESSAGE = (
    "No embedding backend is configured. Put your API key or your Ollama "
    "connection in backend/.env: either start Ollama (OLLAMA_BASE_URL is "
    "{ollama_url}) or set OPENAI_API_KEY — Anthropic, xAI and "
    "DeepSeek don't offer embedding APIs — then restart the backend."
)


@dataclass(frozen=True)
class LLMTarget:
    provider: str          # "ollama" | "openai" | ... | "custom"
    api_key: str           # "" for local ollama / optionally for custom
    base_url: str          # OpenAI-compatible base, or OLLAMA_BASE_URL for ollama
    chat_model: str
    classifier_model: str
    vlm_model: str
    # Which of the provider's configured keys this target uses. Providers
    # that accept a comma-separated key list (OLLAMA_API_KEY) produce one
    # target per key, so an exhausted key falls through to the next with the
    # same prompt instead of failing the request.
    key_index: int = 0

    @property
    def breaker_id(self) -> str:
        """Circuit-breaker name. Per-KEY, not per-provider: one spent key
        must stop being tried without taking the whole provider out."""
        return f"{self.provider}#{self.key_index}"

    def model_for_role(self, role: str) -> str:
        if role == "classifier":
            return self.classifier_model
        if role == "vlm":
            return self.vlm_model
        return self.chat_model


@dataclass(frozen=True)
class EmbeddingTarget:
    provider: str
    api_key: str
    base_url: str
    model: str


# ─────────────────────────────────────────────────────────────────────────────
# Ollama reachability probe (short timeout, briefly cached)
# ─────────────────────────────────────────────────────────────────────────────

_PROBE_TTL_SECONDS = 30.0
_probe_cache: dict[str, tuple[float, bool]] = {}


def _probe_cached(url: str) -> Optional[bool]:
    entry = _probe_cache.get(url)
    if entry and (time.monotonic() - entry[0]) < _PROBE_TTL_SECONDS:
        return entry[1]
    return None


def _probe_store(url: str, up: bool) -> None:
    _probe_cache[url] = (time.monotonic(), up)


def _ollama_headers() -> dict:
    """Headers for the reachability probe; adds Bearer auth when a key is set.

    ⚠ The FIRST key, never the raw setting. OLLAMA_API_KEY may hold a
    COMMA-SEPARATED LIST (see settings.ollama_api_keys), and sending the
    joined string as one Bearer token 401s every time — so the probe below
    concludes Ollama is down while it is running fine, and the whole chat and
    embedding cascade falls through to a cloud provider. The probe only needs
    to prove the host is up, and any one valid key does that. This is the
    same rule, and the same reason, as ollama_client._ollama_headers.
    """
    headers = {}
    keys = settings.ollama_api_keys
    if keys:
        headers["Authorization"] = f"Bearer {keys[0]}"
    return headers


def ollama_reachable_sync() -> bool:
    url = settings.ollama_base_url
    cached = _probe_cached(url)
    if cached is not None:
        return cached
    try:
        with httpx.Client(timeout=3.0) as client:
            up = client.get(f"{url}/api/tags", headers=_ollama_headers()).status_code == 200
    except Exception:
        up = False
    _probe_store(url, up)
    return up


async def ollama_reachable() -> bool:
    url = settings.ollama_base_url
    cached = _probe_cached(url)
    if cached is not None:
        return cached
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            up = (await client.get(f"{url}/api/tags", headers=_ollama_headers())).status_code == 200
    except Exception:
        up = False
    _probe_store(url, up)
    return up


# ─────────────────────────────────────────────────────────────────────────────
# Chat resolution
# ─────────────────────────────────────────────────────────────────────────────

def cloud_api_key(provider: str) -> str:
    return getattr(settings, f"{provider}_api_key", "") or ""


def _explicit_llm_provider() -> Optional[str]:
    p = (settings.llm_provider or "auto").strip().lower()
    return None if p in ("", "auto") else p


def exclusive_model() -> Optional[str]:
    """The only model readers may ask when LLM_PROVIDER pins one hosted endpoint.

    None under "auto" or "ollama", where the picker offers every model. A pin
    means one backend with no fallback, so offering Ollama tags or another
    provider's pinned model beside it would offer models that cannot answer.
    """
    provider = _explicit_llm_provider()
    if provider is None or provider == "ollama":
        return None
    return getattr(settings, f"{provider}_chat_model", "") or settings.chat_model


def _ollama_target(api_key: str = "", key_index: int = 0) -> LLMTarget:
    return LLMTarget(
        provider="ollama",
        api_key=api_key,
        base_url=settings.ollama_base_url,
        chat_model=settings.chat_model,
        classifier_model=settings.effective_classifier_model,
        vlm_model=settings.effective_vlm_model,
        key_index=key_index,
    )


def _ollama_targets() -> list[LLMTarget]:
    """One target per configured Ollama key, in order.

    A local Ollama needs no key at all, so an empty OLLAMA_API_KEY still
    yields exactly one (keyless) target — the single-key and no-key cases
    behave exactly as they did before multi-key support.
    """
    keys = settings.ollama_api_keys
    if not keys:
        return [_ollama_target()]
    return [_ollama_target(key, i) for i, key in enumerate(keys)]


def _nvidia_target(api_key: str, key_index: int = 0) -> LLMTarget:
    return LLMTarget(
        provider="nvidia",
        api_key=api_key,
        base_url=PROVIDER_BASE_URLS["nvidia"],
        chat_model=settings.nvidia_chat_model,
        classifier_model=settings.nvidia_chat_model,
        vlm_model=settings.nvidia_chat_model,
        key_index=key_index,
    )


# Where the next call starts in the key list. Seeded at a random offset so
# that separate processes (uvicorn --workers 2, plus the Celery worker) do not
# all march through the keys in lockstep, and stepped once per call so that
# within a process the spread is exact rather than merely probable.
_nvidia_rotation = itertools.count(random.randrange(1024))


def _nvidia_targets() -> list[LLMTarget]:
    """One target per configured NVIDIA key, starting from a rotating offset.

    ⚠ The rotation is what makes multiple keys mean more throughput.

    The cascade tries targets in order and returns on the FIRST success (see
    client.chat), so a fixed order would send every single request to key 0
    and only ever touch keys 1 and 2 after key 0 had actually failed — three
    keys would buy failover spares, not 3x the budget, and key 0 would sit
    permanently against its own 40 RPM ceiling while the others idled.

    Rotating the starting point spreads calls evenly across the keys while
    keeping every key in the list, so a saturated or dead key still falls
    through to the next one exactly as before.
    """
    keys = settings.nvidia_api_keys
    if not keys:
        return []
    targets = [_nvidia_target(key, i) for i, key in enumerate(keys)]
    offset = next(_nvidia_rotation) % len(targets)
    return targets[offset:] + targets[:offset]


def _cloud_llm_target(provider: str) -> LLMTarget:
    if provider == "nvidia":
        # Comma-separated multi-key, like Ollama — never the generic
        # single-key path below, which would send the whole raw
        # "key1,key2,key3" string as one Bearer token.
        targets = _nvidia_targets()
        if not targets:
            raise ModelUnavailable(
                "LLM_PROVIDER is 'nvidia' but NVIDIA_API_KEY is not set in backend/.env"
            )
        return targets[0]
    if settings.llm_base_url:
        base_url = settings.llm_base_url.rstrip("/")
    else:
        base_url = PROVIDER_BASE_URLS.get(provider, "")
        if not base_url:
            raise ModelUnavailable(
                f"LLM_PROVIDER '{provider}' is not recognized and no LLM_BASE_URL "
                f"override is set. Known providers: auto, ollama, "
                f"{', '.join(PROVIDER_BASE_URLS)}, custom"
            )

    api_key = cloud_api_key(provider) or settings.llm_api_key
    if not api_key and provider in PROVIDER_BASE_URLS:
        raise ModelUnavailable(
            f"LLM_PROVIDER is '{provider}' but {provider.upper()}_API_KEY "
            f"(or LLM_API_KEY) is not set in backend/.env"
        )

    # "custom" serves whatever the user's endpoint hosts → CHAT_MODEL applies.
    chat_model = getattr(settings, f"{provider}_chat_model", "") or settings.chat_model
    return LLMTarget(
        provider=provider,
        api_key=api_key,
        base_url=base_url,
        chat_model=chat_model,
        classifier_model=chat_model,
        vlm_model=chat_model,
    )


def _first_cloud_llm() -> Optional[LLMTarget]:
    for provider in CLOUD_PROVIDER_ORDER:
        if cloud_api_key(provider):
            return _cloud_llm_target(provider)
    return None


_last_logged_llm: Optional[str] = None


def _log_llm_choice(target: LLMTarget) -> None:
    """Log the active backend once (and again whenever it changes)."""
    global _last_logged_llm
    signature = f"{target.provider}|{target.base_url}|{target.chat_model}"
    if signature == _last_logged_llm:
        return
    _last_logged_llm = signature
    if target.provider == "ollama":
        logger.info("LLM backend: ollama @ %s (chat model: %s)", target.base_url, target.chat_model)
    else:
        logger.info("LLM backend: %s (chat model: %s)", target.provider, target.chat_model)


def resolve_llm_sync(ollama_up: Optional[bool] = None) -> LLMTarget:
    """Pick the chat backend. ``ollama_up`` injects the probe result (tests)."""
    explicit = _explicit_llm_provider()
    if explicit == "ollama":
        target = _ollama_targets()[0]
    elif explicit:
        target = _cloud_llm_target(explicit)
    else:
        up = ollama_reachable_sync() if ollama_up is None else ollama_up
        if up:
            target = _ollama_targets()[0]
        else:
            cloud = _first_cloud_llm()
            if cloud is None:
                raise NoLLMConfigured(NO_LLM_MESSAGE.format(ollama_url=settings.ollama_base_url))
            target = cloud
    _log_llm_choice(target)
    return target


async def resolve_llm(ollama_up: Optional[bool] = None) -> LLMTarget:
    """Async variant of resolve_llm_sync (uses the async Ollama probe)."""
    explicit = _explicit_llm_provider()
    if explicit is not None or ollama_up is not None:
        return resolve_llm_sync(ollama_up=ollama_up)
    return resolve_llm_sync(ollama_up=await ollama_reachable())


# ─────────────────────────────────────────────────────────────────────────────
# Chat cascade: every target "auto" would try, in order
# ─────────────────────────────────────────────────────────────────────────────
#
# resolve_llm() above picks ONE target and stops — today, if Ollama passes its
# cheap /api/tags probe but the real completion call then fails (wrong model
# pulled, OOM, mid-generation crash), the whole request dies even when a cloud
# key is configured and would have answered. app.llm.client wraps the actual
# chat/stream_chat/chat_sync calls in a retry loop over this list instead: the
# probe still avoids paying a full connect-timeout on every request when
# Ollama is simply not running, but a REAL failure past that point now falls
# through to the next provider — the same "try each, fall through on failure"
# shape as the web search cascade (app/search/web.py).


def llm_cascade_sync(ollama_up: Optional[bool] = None) -> list[LLMTarget]:
    """Every target to try, in priority order, for THIS call.

    An explicit LLM_PROVIDER pin returns exactly that one target (or raises,
    via resolve_llm_sync's existing validation) — no fallback, matching how a
    pinned web search provider also skips the cascade. This is deliberate:
    a pin exists to force one specific backend for debugging, and silently
    falling through would defeat that.
    """
    explicit = _explicit_llm_provider()
    if explicit:
        # A pin deliberately bypasses the circuit breaker too: pinning exists
        # to watch one specific backend, including watching it fail.
        return [resolve_llm_sync(ollama_up=ollama_up)]
    up = ollama_reachable_sync() if ollama_up is None else ollama_up
    targets: list[LLMTarget] = []
    if up:
        # One entry per configured Ollama key: an exhausted or rate-limited
        # key then falls through to the next with the same prompt, using the
        # same retry loop that handles falling through to a cloud provider.
        targets.extend(_ollama_targets())
    for provider in CLOUD_PROVIDER_ORDER:
        if provider == "nvidia":
            # One entry per configured NVIDIA key, same reasoning as Ollama.
            targets.extend(_nvidia_targets())
        elif cloud_api_key(provider):
            targets.append(_cloud_llm_target(provider))
    if not targets:
        raise NoLLMConfigured(NO_LLM_MESSAGE.format(ollama_url=settings.ollama_base_url))
    # Skip backends that have failed repeatedly (app/core/circuit_breaker.py),
    # keeping their priority intact for when they recover. Keyed per-KEY, so
    # one spent Ollama key doesn't take the others down with it. filter_open
    # returns the full list unchanged if EVERY backend is tripped — a slow
    # answer from a struggling provider still beats refusing to try at all.
    live = set(circuit_breaker.filter_open([t.breaker_id for t in targets]))
    return [t for t in targets if t.breaker_id in live]


async def llm_cascade(ollama_up: Optional[bool] = None) -> list[LLMTarget]:
    """Async variant of llm_cascade_sync (uses the async Ollama probe)."""
    explicit = _explicit_llm_provider()
    if explicit is not None or ollama_up is not None:
        return llm_cascade_sync(ollama_up=ollama_up)
    return llm_cascade_sync(ollama_up=await ollama_reachable())


def _pinned_model_targets(provider: str) -> list[LLMTarget]:
    if provider == "nvidia":
        targets = _nvidia_targets()
    else:
        targets = [_cloud_llm_target(provider)]
    if not targets:
        raise NoLLMConfigured(
            f"'{provider.upper()}_API_KEY' is not set in backend/.env, but a model "
            f"pinned to it was requested"
        )
    live = set(circuit_breaker.filter_open([t.breaker_id for t in targets]))
    return [t for t in targets if t.breaker_id in live]


def _provider_for_explicit_model(model: str) -> str:
    """Resolve an explicit model name to its configured owner.

    Provider-specific cloud defaults are recognized when their provider is
    configured, which keeps a cloud-only catalog usable. Every other explicit
    catalog value came from Ollama's tag list and stays on Ollama.
    """
    provider = MODEL_PROVIDER_PINS.get(model)
    if provider:
        return provider
    for candidate in CLOUD_PROVIDER_ORDER:
        if (
            model == (getattr(settings, f"{candidate}_chat_model", "") or "")
            and cloud_api_key(candidate)
        ):
            return candidate
    explicit = _explicit_llm_provider()
    if explicit and explicit != "ollama":
        configured = getattr(settings, f"{explicit}_chat_model", "") or settings.chat_model
        if model == configured:
            return explicit
    return "ollama"


def targets_for_sync(model: Optional[str], ollama_up: Optional[bool] = None) -> list[LLMTarget]:
    """Return only the owner of an explicit model; otherwise use the default cascade.

    A pinned model name (e.g. meta/muse-glimmer-30b → nvidia) skips straight
    to its provider's own targets. Other picker models are routed only to
    Ollama, without a reachability probe that could send the same tag to an
    unrelated provider after the probe fails.
    """
    if model:
        provider = _provider_for_explicit_model(model)
        if provider == "ollama":
            targets = _ollama_targets()
            live = set(circuit_breaker.filter_open([t.breaker_id for t in targets]))
            return [t for t in targets if t.breaker_id in live]
        return _pinned_model_targets(provider)
    return llm_cascade_sync(ollama_up=ollama_up)


async def targets_for(model: Optional[str], ollama_up: Optional[bool] = None) -> list[LLMTarget]:
    """Async variant of targets_for_sync."""
    if model:
        return targets_for_sync(model, ollama_up=ollama_up)
    return await llm_cascade(ollama_up=ollama_up)


# ─────────────────────────────────────────────────────────────────────────────
# NVIDIA per-key rate limit: the free tier caps each key at 40 requests/minute,
# counted at NVIDIA across every process holding that key. So the gate has to
# be SHARED, not per-process — see app/core/rate_limit.py for why a
# per-process one silently multiplied the real rate by the number of workers.
# Each key is its own budget and its own Redis entry; keys never block each
# other.
# ─────────────────────────────────────────────────────────────────────────────

NVIDIA_REQUESTS_PER_MINUTE = 40
_NVIDIA_MIN_INTERVAL_SECONDS = 60.0 / NVIDIA_REQUESTS_PER_MINUTE


def _nvidia_budget_name(key_index: int) -> str:
    return f"nvidia#{key_index}"


async def throttle_nvidia_key(key_index: int) -> None:
    """Block until this key may be used again. Call immediately before every
    NVIDIA HTTP request."""
    await rate_limit.acquire(_nvidia_budget_name(key_index), _NVIDIA_MIN_INTERVAL_SECONDS)


def throttle_nvidia_key_sync(key_index: int) -> None:
    """Sync variant (Celery workers) — the same shared budget."""
    rate_limit.acquire_sync(_nvidia_budget_name(key_index), _NVIDIA_MIN_INTERVAL_SECONDS)


# ─────────────────────────────────────────────────────────────────────────────
# Embedding resolution (pinned per process)
# ─────────────────────────────────────────────────────────────────────────────

def _explicit_embedding_provider() -> Optional[str]:
    p = (settings.embedding_provider or "auto").strip().lower()
    return None if p in ("", "auto") else p


def _ollama_embedding_target() -> EmbeddingTarget:
    return EmbeddingTarget(
        provider="ollama",
        api_key=settings.ollama_api_key,
        base_url=settings.ollama_base_url,
        model=settings.embedding_model,
    )


def _cloud_embedding_target(provider: str) -> EmbeddingTarget:
    if settings.embedding_base_url:
        base_url = settings.embedding_base_url.rstrip("/")
    elif settings.llm_base_url and provider == (settings.llm_provider or "").strip().lower():
        base_url = settings.llm_base_url.rstrip("/")
    else:
        base_url = PROVIDER_BASE_URLS.get(provider, "")
        if not base_url:
            raise ModelUnavailable(
                f"EMBEDDING_PROVIDER '{provider}' is not recognized and no "
                f"EMBEDDING_BASE_URL override is set"
            )

    api_key = settings.embedding_api_key or cloud_api_key(provider) or settings.llm_api_key
    if not api_key and provider in PROVIDER_BASE_URLS:
        raise ModelUnavailable(
            f"EMBEDDING_PROVIDER is '{provider}' but {provider.upper()}_API_KEY "
            f"(or EMBEDDING_API_KEY / LLM_API_KEY) is not set in backend/.env"
        )

    model = getattr(settings, f"{provider}_embedding_model", "") or settings.embedding_model
    return EmbeddingTarget(provider=provider, api_key=api_key, base_url=base_url, model=model)


# Embeddings are pinned for the process lifetime: vectors from different
# models are not comparable, so a mid-run Ollama hiccup must not silently
# switch a half-embedded library to a cloud model. Only successful
# resolutions are pinned — a process started before anything is configured
# recovers as soon as a backend appears.
_pinned_embedding: Optional[EmbeddingTarget] = None


def _resolve_embedding_unpinned(up: bool) -> EmbeddingTarget:
    if up:
        return _ollama_embedding_target()
    for provider in EMBEDDING_CLOUD_ORDER:
        if cloud_api_key(provider):
            return _cloud_embedding_target(provider)
    raise NoLLMConfigured(NO_EMBEDDING_MESSAGE.format(ollama_url=settings.ollama_base_url))


def resolve_embedding_sync(ollama_up: Optional[bool] = None) -> EmbeddingTarget:
    """Pick the embedding backend. ``ollama_up`` injects the probe (tests)."""
    global _pinned_embedding
    explicit = _explicit_embedding_provider()
    if explicit == "ollama":
        return _ollama_embedding_target()
    if explicit:
        return _cloud_embedding_target(explicit)
    if _pinned_embedding is not None:
        return _pinned_embedding
    up = ollama_reachable_sync() if ollama_up is None else ollama_up
    target = _resolve_embedding_unpinned(up)
    _pinned_embedding = target
    logger.info("Embedding backend: %s (model: %s)", target.provider, target.model)
    return target


async def resolve_embedding(ollama_up: Optional[bool] = None) -> EmbeddingTarget:
    """Async variant of resolve_embedding_sync (uses the async Ollama probe)."""
    explicit = _explicit_embedding_provider()
    if explicit is not None or _pinned_embedding is not None or ollama_up is not None:
        return resolve_embedding_sync(ollama_up=ollama_up)
    return resolve_embedding_sync(ollama_up=await ollama_reachable())


def reset_resolution_cache() -> None:
    """Clear probe cache, embedding pin and choice log (tests / reconfigure)."""
    global _pinned_embedding, _last_logged_llm
    _probe_cache.clear()
    _pinned_embedding = None
    _last_logged_llm = None
    rate_limit.reset()
