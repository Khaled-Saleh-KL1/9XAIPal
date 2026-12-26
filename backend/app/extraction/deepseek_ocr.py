"""DeepSeek reads Arabic pages first, when DEEPSEEK_API_KEY is set.

It reads one page per request. Anything wrong (no answer in time, an HTTP error, a cut-off or unmarked page) sends
the whole batch to the Gemini client, so the chain behind it (Gemini, ModelGateway, Gemma) is unchanged.
"""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable, Sequence
from typing import Any

import httpx

from app.core import tracing
from app.core.config import Settings, settings
from app.core.logging import get_logger
from app.extraction.arabic_fallback import _fit_image
from app.extraction.arabic_types import OcrBatchResult, OcrUsage, RenderedPage
from app.extraction.gemini_ocr_client import Validator, batch_prompt

logger = get_logger(__name__)

PROVIDER = "deepseek_arabic"
MAX_ANSWER_BYTES = 1_000_000
# After this many failed batches in a row the rest of the document is not sent, so a dead service costs little.
_FAILED_BATCHES_BEFORE_SKIP = 2

HttpClientFactory = Callable[[], httpx.Client]


class _Unusable(Exception):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


def read_page(
    client: httpx.Client, config: Settings, page: RenderedPage, deadline: float | None = None,
) -> tuple[str, OcrUsage]:
    """One page as page-marked Markdown, done by ``deadline`` (time.monotonic).

    Raises _Unusable; nothing raised or logged holds the key or the text."""
    if deadline is None:
        deadline = time.monotonic() + config.arabic_gemini_timeout_seconds
    try:
        mime, image = _fit_image(page.png)
    except Exception:
        raise _Unusable("image_error") from None
    url = f"data:{mime};base64,{base64.b64encode(image).decode('ascii')}"
    payload = {
        "model": config.arabic_deepseek_model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": batch_prompt((page,))},
            {"type": "text", "text": f"PAGE {page.page_number}"},
            {"type": "image_url", "image_url": {"url": url, "detail": "high"}},
        ]}],
        "thinking": {"type": "disabled"},       # it is on by default, and copying a page needs none
        "temperature": 0,
        "max_tokens": min(config.arabic_ocr_max_output_tokens, config.arabic_gemma_max_output_tokens),
        "stream": False,
    }
    limit = deadline - time.monotonic()
    if limit <= 0:
        raise _Unusable("timeout")
    body = bytearray()
    try:
        with client.stream(
            "POST", f"{config.arabic_deepseek_base_url.rstrip('/')}/chat/completions", json=payload,
            # Unpacked, so the size bound below is applied to what is really received.
            headers={"Authorization": f"Bearer {config.deepseek_api_key}", "Accept-Encoding": "identity"},
            timeout=limit, follow_redirects=False,
        ) as response:
            if response.status_code != 200:
                raise _Unusable("authentication" if response.status_code in (401, 402, 403) else "http_error")
            if response.headers.get("Content-Encoding", "identity") != "identity":
                raise _Unusable("compressed_answer")
            # A total deadline: a busy service may keep the connection open by sending empty lines.
            for piece in response.iter_bytes():
                body += piece
                if len(body) > MAX_ANSWER_BYTES:
                    raise _Unusable("answer_too_large")
                if time.monotonic() > deadline:
                    raise _Unusable("timeout")
        data = json.loads(bytes(body))
        choice = data["choices"][0]
        if choice.get("finish_reason") != "stop":
            raise _Unusable("incomplete_output")
        text = choice["message"]["content"]
        usage = data.get("usage") or {}
        return str(text or ""), OcrUsage(
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            total_tokens=int(usage.get("total_tokens") or 0),
        )
    except _Unusable:
        raise
    except Exception as error:
        raise _Unusable("timeout" if isinstance(error, httpx.TimeoutException) else type(error).__name__) from None


class DeepSeekFirstOcr:
    """The Gemini client's interface, with DeepSeek tried before it."""

    def __init__(self, inner: Any, *, settings: Settings, http_client_factory: HttpClientFactory) -> None:
        self.inner = inner
        self.settings = settings
        self.http_client_factory = http_client_factory
        self._failed_batches = 0

    def generate_batch(self, pages: Sequence[RenderedPage], validator: Validator) -> OcrBatchResult:
        if self._failed_batches < _FAILED_BATCHES_BEFORE_SKIP:
            result = self._read(pages, validator)
            if result is not None:
                return result
        return self.inner.generate_batch(pages, validator=validator)

    @tracing.traced("llm.deepseek_ocr", tracing.LLM, record_args=False)
    def _read(self, pages: Sequence[RenderedPage], validator: Validator) -> OcrBatchResult | None:
        started = time.monotonic()
        texts: list[str] = []
        usages: list[OcrUsage] = []
        # One time limit for the whole batch, so a slow service delays Gemini once, not once per page.
        deadline = started + self.settings.arabic_gemini_timeout_seconds
        try:
            with self.http_client_factory() as client:
                for page in pages:
                    text, usage = read_page(client, self.settings, page, deadline)
                    try:
                        complete = validator(text, (page.page_number,)) == 1
                    except Exception:
                        complete = False
                    if not complete:
                        raise _Unusable("invalid_output")
                    texts.append(text)
                    usages.append(usage)
        except _Unusable as error:
            # A rejected key or an empty balance will not fix itself during this document.
            self._failed_batches = (
                _FAILED_BATCHES_BEFORE_SKIP if error.kind == "authentication" else self._failed_batches + 1)
            logger.warning("DeepSeek Arabic OCR failed pages=%d-%d failure_kind=%s; using Gemini",
                           pages[0].page_number, pages[-1].page_number, error.kind)
            return None
        self._failed_batches = 0
        return OcrBatchResult(
            text="\n\n".join(texts),
            provider=PROVIDER,
            model=self.settings.arabic_deepseek_model,
            key_index=0,
            usage=OcrUsage(
                prompt_tokens=sum(u.prompt_tokens for u in usages),
                output_tokens=sum(u.output_tokens for u in usages),
                total_tokens=sum(u.total_tokens for u in usages),
            ),
            latency_ms=round((time.monotonic() - started) * 1000),
            attempt_count=len(pages),
        )


def deepseek_first(
    inner: Any, *, settings: Settings = settings, http_client_factory: HttpClientFactory = httpx.Client,
) -> Any:
    """``inner`` itself when there is no DeepSeek key."""
    if not settings.deepseek_api_key.strip():
        return inner
    return DeepSeekFirstOcr(inner, settings=settings, http_client_factory=http_client_factory)
