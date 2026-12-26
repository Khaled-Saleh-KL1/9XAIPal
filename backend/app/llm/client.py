"""Provider-agnostic LLM client.

Every chat call in the app goes through this module. With LLM_PROVIDER=auto
(the default), each of chat()/stream_chat()/chat_sync() below tries every
configured backend in priority order (app.llm.resolver.llm_cascade: Ollama
first if reachable, then every cloud provider with a key set, in order) and
falls through to the next on failure — the SAME messages get resent to the
next provider, never re-sent to the caller to retry itself. A pinned
LLM_PROVIDER still means exactly that one backend, no fallback.

⚠ **Streaming's fallback only covers pre-first-token failures.** Once even
one token has reached the caller (already rendered in the UI), silently
discarding it and restarting on a different provider would be a worse
experience than a clean error — so a stream that fails after starting to
answer raises, same as before this cascade existed. A stream that fails
before yielding anything (the common real case: a provider is down,
rate-limited, or misconfigured) falls through exactly like chat()/chat_sync()
do, with no visible effect on the caller at all.

Local Ollama uses its native API (keeps tag resolution and keep_alive
semantics); any cloud provider dispatches to its OpenAI-compatible endpoint.
OpenAI, Anthropic, xAI (Grok) and DeepSeek all expose the OpenAI
chat-completions protocol, so a single HTTP implementation covers all of
them; "custom" lets the user point LLM_BASE_URL at anything else that speaks
the same protocol (OpenRouter, vLLM, llama.cpp server, ...).

Callers say what KIND of call they make via ``role`` ("chat", "classifier",
"vlm") instead of naming a model, so the right model is used whichever
backend is active; an explicit ``model`` argument still overrides.

Message format: callers build Ollama-style messages (optional base64 `images`
list on a message). The OpenAI path converts those to content arrays with
data: URIs, so call sites never care which provider is active.
"""

import json
from typing import AsyncIterator, Callable, Optional

import httpx

from app.api.errors import ModelUnavailable
from app.core import circuit_breaker, tracing
from app.core.config import settings
from app.core.logging import get_logger
from app.llm import availability
from app.llm import ollama_client, resolver
from app.llm.http import model_http_client
from app.llm.resolver import LLMTarget

logger = get_logger(__name__)


def _llm_start_attributes(target, messages, *, resolved, **_kwargs) -> dict:
    return {
        "llm.model_name": resolved,
        "llm.provider": getattr(target, "provider", None),
        "llm.invocation_parameters": tracing.to_text({
            "temperature": _kwargs.get("temperature"),
            "num_predict": _kwargs.get("num_predict"),
            "images": f"<{len(_kwargs['images'])} image(s)>" if _kwargs.get("images") else None,
        }),
        **tracing.llm_messages_attributes("llm.input_messages", messages),
    }


def _llm_result(result) -> dict:
    # Streams hand the wrapper the list of events; plain calls hand it a dict.
    if isinstance(result, list):
        done = next((e for e in reversed(result) if isinstance(e, dict) and e.get("type") == "done"), {})
        text = done.get("content") or "".join(e.get("text", "") for e in result if isinstance(e, dict) and e.get("type") == "token")
        result = {**done, "content": text}
    tracing.set_attributes(**{
        "llm.output_messages.0.message.role": "assistant",
        "llm.output_messages.0.message.content": tracing.to_text(result.get("content", "")),
        "llm.token_count.prompt": result.get("prompt_tokens"),
        "llm.token_count.completion": result.get("completion_tokens"),
        "llm.finish_reason": result.get("finish_reason"),
        "llm.response_model": result.get("model"),
    })
    return result.get("content", "")


_LLM_TRACE_HOOKS = {"record_args": False, "attributes": _llm_start_attributes, "output": _llm_result}

# Cloud inference can be slow on long prompts, but nowhere near local-26B slow.
_CLOUD_TIMEOUT = httpx.Timeout(connect=15.0, read=600.0, write=30.0, pool=10.0)


def _headers(target: LLMTarget) -> dict:
    # The resolver guarantees a key for known cloud providers; "custom"
    # endpoints (local vLLM, llama.cpp) may legitimately run keyless.
    headers = {"Content-Type": "application/json"}
    if target.api_key:
        headers["Authorization"] = f"Bearer {target.api_key}"
    return headers


def _b64_mime(b64: str) -> str:
    """Sniff the image type from base64 magic-byte prefixes."""
    if b64.startswith("iVBOR"):
        return "image/png"
    if b64.startswith("/9j/"):
        return "image/jpeg"
    if b64.startswith("R0lGOD"):
        return "image/gif"
    if b64.startswith("UklGR"):
        return "image/webp"
    return "image/png"


def _to_openai_messages(messages: list[dict]) -> list[dict]:
    """Convert Ollama-style messages (base64 `images` on the message) to the
    OpenAI content-array format with data: URIs."""
    out = []
    for m in messages:
        images = m.get("images")
        if not images:
            out.append({"role": m["role"], "content": m.get("content", "")})
            continue
        content: list[dict] = [{"type": "text", "text": m.get("content", "")}]
        for b64 in images:
            content.append({
                "type": "image_url",
                "image_url": {"url": f"data:{_b64_mime(b64)};base64,{b64}"},
            })
        out.append({"role": m["role"], "content": content})
    return out


def _is_reasoning_model(model: str) -> bool:
    """Heuristic: OpenAI reasoning model names start with 'o' + digit."""
    base = model.split("/")[-1]
    return len(base) >= 2 and base[0] == "o" and base[1].isdigit()


# ⚠ A model that thinks before it answers spends its max_tokens budget on
# hidden reasoning FIRST, and only starts the visible answer once that is
# done. Callers size num_predict for the ANSWER ("one word", "a short JSON
# object"), so on such a model a small cap is consumed entirely by thinking
# and the reply comes back finish_reason="length" with content="".
#
# Measured on meta/muse-glimmer-30b with this app's own prompts: the
# guardrail's one-word ALLOWED/BLOCKED verdict took up to 576 completion
# tokens, the router's short JSON ~204. Against their caps of 8 and 64 both
# returned an empty string — and an empty verdict reads as "not ALLOWED", so
# every question would have been blocked the moment NVIDIA served a request.
#
# Raising the floor is free: max_tokens is only an upper bound, so a model
# that does NOT hide reasoning still stops at its own stop token and spends
# nothing extra. And it costs no additional requests, which is the budget
# that actually matters here (see resolver's NVIDIA rate limit).
_HIDDEN_REASONING_HEADROOM = 1024


def _effective_max_tokens(target: LLMTarget, cap: Optional[int]) -> Optional[int]:
    """Raise a small cap to leave room for hidden reasoning tokens.

    Ollama is excluded: num_predict there is a local generation limit on
    models that don't hide reasoning, and the callers' small caps do what
    they say.
    """
    if cap is None or target.provider == "ollama":
        return cap
    return max(cap, _HIDDEN_REASONING_HEADROOM)


def _reasoning_effort_for(target: LLMTarget, resolved_model: str) -> Optional[str]:
    """Return a ``reasoning_effort`` value when cloud thinking mode is
    enabled and the resolved model looks like an OpenAI reasoning model."""
    if not settings.cloud_thinking_mode:
        return None
    if target.provider == "ollama":
        return None
    if not _is_reasoning_model(resolved_model):
        return None
    return "medium"


def _openai_payload(
    messages: list[dict],
    *,
    model: str,
    temperature: float,
    max_tokens: Optional[int],
    stream: bool,
    reasoning_effort: Optional[str] = None,
) -> dict:
    payload: dict = {
        "model": model,
        "messages": _to_openai_messages(messages),
        "temperature": temperature,
        "stream": stream,
    }
    if max_tokens:
        payload["max_tokens"] = max_tokens
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort
    return payload


def _retry_after(response: httpx.Response) -> Optional[float]:
    """The Retry-After header in seconds; its date form is ignored."""
    try:
        return max(0.0, float(response.headers.get("retry-after", "")))
    except ValueError:
        return None


# ─────────────────────────────────────────────────────────────────────────────
# Async chat (FastAPI request path)
# ─────────────────────────────────────────────────────────────────────────────

@tracing.traced("llm.chat", tracing.LLM, **_LLM_TRACE_HOOKS)
async def _chat_once(
    target: LLMTarget,
    messages: list[dict],
    *,
    resolved: str,
    temperature: float,
    num_predict: Optional[int],
    keep_alive: Optional[str],
) -> dict:
    """One provider, one attempt. Raises ModelUnavailable on any failure —
    never partially handled, so the cascade loop in chat() can always just
    catch-and-continue without guessing what state was left behind."""
    if target.provider == "ollama":
        return await ollama_client.chat(
            messages, model=resolved, temperature=temperature,
            num_predict=num_predict, keep_alive=keep_alive,
            # This target's OWN key — OLLAMA_API_KEY may be a list, and
            # sending the joined string would 401 on every key.
            api_key=target.api_key,
        )

    cap = num_predict if num_predict is not None else (settings.chat_num_predict or None)
    payload = _openai_payload(
        messages, model=resolved, temperature=temperature,
        max_tokens=_effective_max_tokens(target, cap), stream=False,
        reasoning_effort=_reasoning_effort_for(target, resolved),
    )
    url = f"{target.base_url}/chat/completions"
    if target.provider == "nvidia":
        await resolver.throttle_nvidia_key(target.key_index)
    async with model_http_client() as client:
        try:
            response = await client.post(url, json=payload, headers=_headers(target), timeout=_CLOUD_TIMEOUT)
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            body = e.response.text[:500]
            raise ModelUnavailable(
                f"{resolved} ({e.response.status_code}: {body})",
                status_code=e.response.status_code,
            )
        except httpx.RequestError as e:
            raise ModelUnavailable(f"{resolved} (network error: {e})")
        data = response.json()

    choice = (data.get("choices") or [{}])[0]
    usage = data.get("usage") or {}
    return {
        "content": (choice.get("message") or {}).get("content") or "",
        "model": data.get("model") or resolved,
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        # "length" means the model was cut off, not that it answered. Callers
        # that parse a short verdict MUST distinguish the two: an empty string
        # is not a "no" (see chat/guardrail.py).
        "finish_reason": choice.get("finish_reason"),
    }


async def chat(
    messages: list[dict],
    *,
    model: Optional[str] = None,
    role: str = "chat",
    temperature: float = 0.7,
    num_predict: Optional[int] = None,
    keep_alive: Optional[str] = None,
) -> dict:
    """Provider-dispatched chat completion. Same return shape as
    ollama_client.chat: {content, model, prompt_tokens, completion_tokens}.

    Tries every target in the cascade with the SAME messages, in order,
    until one succeeds. No partial output is possible here (unlike
    stream_chat), so a failure at any point is a clean, invisible-to-the-
    caller fall-through to the next provider.
    """
    targets = await resolver.targets_for(model)
    last_error: Optional[ModelUnavailable] = None
    for target in targets:
        resolved = model or target.model_for_role(role)
        try:
            result = await _chat_once(
                target, messages, resolved=resolved, temperature=temperature,
                num_predict=num_predict, keep_alive=keep_alive,
            )
        except ModelUnavailable as e:
            logger.warning(f"{target.provider} chat failed, falling through: {e}")
            await availability.record_model_result(
                target.provider, resolved, available=False, status_code=e.status_code
            )
            circuit_breaker.record_failure(target.breaker_id)
            last_error = e
            continue
        circuit_breaker.record_success(target.breaker_id)
        await availability.record_model_result(target.provider, resolved, available=True)
        return result
    raise last_error or ModelUnavailable("no LLM provider configured")


@tracing.traced("llm.chat", tracing.LLM, **_LLM_TRACE_HOOKS)
async def _stream_once(
    target: LLMTarget,
    messages: list[dict],
    *,
    resolved: str,
    temperature: float,
    num_predict: Optional[int],
    keep_alive: Optional[str],
) -> AsyncIterator[dict]:
    """One provider, one streaming attempt. Raises ModelUnavailable on
    failure at any point — stream_chat() below decides whether that's safe
    to retry based on whether it had already forwarded a token to ITS
    caller when the exception arrived."""
    if target.provider == "ollama":
        async for event in ollama_client.stream_chat(
            messages, model=resolved, temperature=temperature,
            num_predict=num_predict, keep_alive=keep_alive,
            api_key=target.api_key,
        ):
            yield event
        return

    cap = num_predict if num_predict is not None else (settings.chat_num_predict or None)
    payload = _openai_payload(
        messages, model=resolved, temperature=temperature,
        max_tokens=_effective_max_tokens(target, cap), stream=True,
        reasoning_effort=_reasoning_effort_for(target, resolved),
    )
    url = f"{target.base_url}/chat/completions"
    if target.provider == "nvidia":
        await resolver.throttle_nvidia_key(target.key_index)
    content_parts: list[str] = []
    final_model = resolved
    finish_reason: Optional[str] = None
    async with model_http_client() as client:
        try:
            async with client.stream(
                "POST", url, json=payload, headers=_headers(target), timeout=_CLOUD_TIMEOUT,
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", "replace")[:500]
                    raise ModelUnavailable(
                        f"{resolved} ({response.status_code}: {body})",
                        status_code=response.status_code,
                    )
                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        data = json.loads(data_str)
                    except ValueError:
                        continue
                    final_model = data.get("model") or final_model
                    choice = (data.get("choices") or [{}])[0]
                    # Arrives on the last chunk only, and is the one signal
                    # that the answer was cut off rather than finished.
                    finish_reason = choice.get("finish_reason") or finish_reason
                    delta = choice.get("delta") or {}
                    token = delta.get("content") or ""
                    if token:
                        content_parts.append(token)
                        yield {"type": "token", "text": token, "model": final_model}
        except httpx.RequestError as e:
            raise ModelUnavailable(f"{resolved} (network error: {e})")

    yield {
        "type": "done",
        "content": "".join(content_parts),
        "model": final_model,
        "prompt_tokens": None,
        "completion_tokens": None,
        "finish_reason": finish_reason,
    }


async def stream_chat(
    messages: list[dict],
    *,
    model: Optional[str] = None,
    role: str = "chat",
    temperature: float = 0.7,
    num_predict: Optional[int] = None,
    keep_alive: Optional[str] = None,
    can_fallback: Optional[Callable[[], bool]] = None,
) -> AsyncIterator[dict]:
    """Provider-dispatched streaming chat.

    Yields ``{"type": "token", "text": ...}`` per token, then a final
    ``{"type": "done", "content", "model", "prompt_tokens", "completion_tokens"}``.
    An explicit-model failure may add a ``notice`` before default-model output.

    By default, falls through to the next cascade target only when a failure
    happens before any token reaches the caller. A filtering caller may pass
    ``can_fallback`` to allow retries while all yielded text is still hidden
    from the user. If such a retry follows yielded events, this stream emits
    an internal ``_retry`` event so the filter can discard its buffered state.
    Once visible output has gone out, a later failure raises instead of
    silently restarting on a different provider.
    """
    explicit = bool(model)
    resolution_error: Optional[ModelUnavailable] = None
    try:
        targets = await resolver.targets_for(model)
    except ModelUnavailable as e:
        if not explicit:
            raise
        targets = []
        resolution_error = e

    last_error: Optional[ModelUnavailable] = None
    fallback_allowed = True
    if resolution_error is not None:
        last_error = resolution_error

    for target in targets:
        resolved = model or target.model_for_role(role)
        yielded_any = False
        try:
            async for event in _stream_once(
                target, messages, resolved=resolved, temperature=temperature,
                num_predict=num_predict, keep_alive=keep_alive,
            ):
                yielded_any = True
                yield event
            circuit_breaker.record_success(target.breaker_id)
            await availability.record_model_result(target.provider, resolved, available=True)
            return
        except ModelUnavailable as e:
            await availability.record_model_result(
                target.provider, resolved, available=False, status_code=e.status_code
            )
            circuit_breaker.record_failure(target.breaker_id)
            may_fallback = can_fallback() if can_fallback is not None else not yielded_any
            fallback_allowed = may_fallback
            if not may_fallback:
                raise
            logger.warning(
                f"{target.provider} stream failed before visible output, falling through: {e}"
            )
            last_error = e
            if yielded_any and can_fallback is not None:
                yield {"type": "_retry"}

    if explicit and fallback_allowed:
        # An explicitly selected model has already been sent only to its owner.
        # Retry the normal configured defaults with each target's own role
        # model, never the picked string. Buffer these events until a default
        # completes so a failed fallback attempt cannot leave a false notice or
        # partial answer visible.
        try:
            fallback_targets = await resolver.targets_for(None)
        except ModelUnavailable:
            fallback_targets = []
        selected_model_error = last_error

        for target in fallback_targets:
            resolved = target.model_for_role(role)
            if resolved == model:
                continue
            buffered: list[dict] = []
            try:
                async for event in _stream_once(
                    target, messages, resolved=resolved, temperature=temperature,
                    num_predict=num_predict, keep_alive=keep_alive,
                ):
                    buffered.append(event)
            except ModelUnavailable as e:
                await availability.record_model_result(
                    target.provider, resolved, available=False, status_code=e.status_code
                )
                circuit_breaker.record_failure(target.breaker_id)
                logger.warning(
                    f"{target.provider} default stream failed before output, falling through: {e}"
                )
                last_error = e
                continue

            circuit_breaker.record_success(target.breaker_id)
            await availability.record_model_result(target.provider, resolved, available=True)
            done = next((event for event in reversed(buffered) if event.get("type") == "done"), {})
            answered_by = done.get("model") or resolved
            yield {
                "type": "notice",
                "message": _fallback_notice(model, answered_by, selected_model_error),
            }
            for event in buffered:
                yield event
            return

    raise last_error or ModelUnavailable("no LLM provider configured")


_NOTICE_MODEL_NAMES = {
    "glm-5.3-flash": "GLM 5.3 Flash",
    "gemma4:31b": "Gemma 4 31B",
    "gemma-4-26b": "Gemma 4 26B",
    "meta/muse-glimmer-30b": "Muse Glimmer 30B",
}


def _notice_model_name(model: str) -> str:
    known = _NOTICE_MODEL_NAMES.get((model or "").casefold())
    if known:
        return known
    return (model or "the selected model").replace(":", " ").replace("-", " ").title()


def _fallback_notice(
    requested_model: str,
    answered_by: str,
    error: Optional[ModelUnavailable],
) -> str:
    requested = _notice_model_name(requested_model)
    actual = _notice_model_name(answered_by)
    if error and error.status_code == 402:
        return f"{requested} isn't available on the current plan, so {actual} answered instead."
    return f"{requested} couldn't answer, so {actual} answered instead."


async def is_available() -> bool:
    """Whether at least one cascade target answers right now (used by /health)."""
    try:
        targets = await resolver.llm_cascade()
    except ModelUnavailable:
        return False
    for target in targets:
        try:
            if target.provider == "ollama":
                if await ollama_client.is_available():
                    return True
                continue
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(f"{target.base_url}/models", headers=_headers(target))
                if resp.status_code == 200:
                    return True
        except Exception:
            continue
    return False


# ─────────────────────────────────────────────────────────────────────────────
# Sync chat (Celery workers: summaries, figure descriptions)
# ─────────────────────────────────────────────────────────────────────────────

@tracing.traced("llm.chat", tracing.LLM, **_LLM_TRACE_HOOKS)
def _chat_sync_once(
    target: LLMTarget,
    messages: list[dict],
    *,
    resolved: str,
    temperature: float,
    images: Optional[list[str]],
) -> dict:
    """One provider, one attempt. Raises ModelUnavailable on any failure."""
    if target.provider == "ollama":
        return ollama_client.chat_sync(
            messages, model=resolved, temperature=temperature, images=images,
            api_key=target.api_key,
        )

    final_messages = list(messages)
    if images and final_messages and final_messages[-1].get("role") == "user":
        final_messages[-1] = {**final_messages[-1], "images": images}

    payload = _openai_payload(
        final_messages, model=resolved, temperature=temperature, max_tokens=None, stream=False,
        reasoning_effort=_reasoning_effort_for(target, resolved),
    )
    url = f"{target.base_url}/chat/completions"
    if target.provider == "nvidia":
        resolver.throttle_nvidia_key_sync(target.key_index)
    with httpx.Client(timeout=300.0) as client:
        try:
            response = client.post(url, json=payload, headers=_headers(target))
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            body = e.response.text[:500]
            raise ModelUnavailable(
                f"{resolved} ({e.response.status_code}: {body})",
                status_code=e.response.status_code,
                retry_after=_retry_after(e.response),
            )
        except httpx.RequestError as e:
            raise ModelUnavailable(f"{resolved} (network error: {e})")
        data = response.json()

    choice = (data.get("choices") or [{}])[0]
    usage = data.get("usage") or {}
    return {
        "content": (choice.get("message") or {}).get("content") or "",
        "model": data.get("model") or resolved,
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        # "length" means the model was cut off, not that it answered. Callers
        # that parse a short verdict MUST distinguish the two: an empty string
        # is not a "no" (see chat/guardrail.py).
        "finish_reason": choice.get("finish_reason"),
    }


def chat_sync(
    messages: list[dict],
    *,
    model: Optional[str] = None,
    role: str = "chat",
    temperature: float = 0.3,
    images: Optional[list[str]] = None,
) -> dict:
    """Provider-dispatched synchronous chat for Celery workers.

    Same cascade as chat(): tries every configured target with the SAME
    messages until one succeeds. No streaming here, so no partial-output
    caveat — every failure is a clean fall-through.
    """
    targets = resolver.targets_for_sync(model)
    last_error: Optional[ModelUnavailable] = None
    for target in targets:
        resolved = model or target.model_for_role(role)
        try:
            result = _chat_sync_once(
                target, messages, resolved=resolved, temperature=temperature, images=images,
            )
        except ModelUnavailable as e:
            logger.warning(f"[sync] {target.provider} chat failed, falling through: {e}")
            availability.record_model_result_sync(
                target.provider, resolved, available=False, status_code=e.status_code
            )
            circuit_breaker.record_failure(target.breaker_id)
            last_error = e
            continue
        circuit_breaker.record_success(target.breaker_id)
        availability.record_model_result_sync(target.provider, resolved, available=True)
        return result
    raise last_error or ModelUnavailable("no LLM provider configured")
