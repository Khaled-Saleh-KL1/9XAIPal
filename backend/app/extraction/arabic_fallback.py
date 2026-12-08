"""Printed-Arabic OCR fallback through Gemma.

Speaks either Ollama's native API or any OpenAI-compatible chat endpoint
(ARABIC_GEMMA_API_STYLE).
"""

from __future__ import annotations

import base64
import time
from collections.abc import Callable, Sequence
from typing import Any

import fitz
import httpx

from app.core import tracing
from app.core.config import Settings, settings
from app.core.logging import get_logger
from app.extraction.arabic_adapter import DIGIT_RULE, parse_complete_page_prefix
from app.extraction.arabic_types import (
    GemmaKeysExhausted,
    GemmaOutputInvalid,
    GemmaRequestInvalid,
    OcrBatchResult,
    OcrUsage,
    RenderedPage,
)

logger = get_logger(__name__)

_PROVIDER = "gemma4_arabic_fallback"
_MAX_OUTPUT_ATTEMPTS_PER_KEY = 2
_TIMEOUT = httpx.Timeout(connect=10.0, read=600.0, write=30.0, pool=10.0)
# Hosted OpenAI-compatible gateways cap the request body (RouterHub answers 413
# at about 11 MB encoded), so a heavy colour scan is re-encoded before sending.
_MAX_IMAGE_BYTES = 5_000_000


def _fit_image(png: bytes) -> tuple[str, bytes]:
    """The page as (mime type, bytes) within the request limit."""
    if len(png) <= _MAX_IMAGE_BYTES:
        return "image/png", png
    pixmap = fitz.Pixmap(png)
    if pixmap.alpha:
        pixmap = fitz.Pixmap(pixmap, 0)
    data = pixmap.tobytes("jpeg", jpg_quality=85)
    while len(data) > _MAX_IMAGE_BYTES:
        pixmap.shrink(1)
        data = pixmap.tobytes("jpeg", jpg_quality=85)
    return "image/jpeg", data


class HandwrittenFallbackForbidden(RuntimeError):
    """Gemma is not an approved OCR route for handwritten Arabic."""


HttpClientFactory = Callable[[str | None], Any]


def _default_http_client_factory(_api_key: str | None) -> httpx.Client:
    return httpx.Client()


def _count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _usage_from_payload(payload: dict[str, Any]) -> OcrUsage:
    prompt_tokens = _count(payload.get("prompt_eval_count"))
    output_tokens = _count(payload.get("eval_count"))
    return OcrUsage(
        prompt_tokens=prompt_tokens,
        output_tokens=output_tokens,
        total_tokens=prompt_tokens + output_tokens,
    )


def _sum_usage(usages: Sequence[OcrUsage]) -> OcrUsage:
    return OcrUsage(
        prompt_tokens=sum(usage.prompt_tokens for usage in usages),
        output_tokens=sum(usage.output_tokens for usage in usages),
        thought_tokens=sum(usage.thought_tokens for usage in usages),
        total_tokens=sum(usage.total_tokens for usage in usages),
    )


def _close(client: Any) -> None:
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


class GemmaArabicFallback:
    """Run an eligible Arabic page through Gemma, rotating Ollama credentials."""

    def __init__(
        self,
        *,
        settings: Settings = settings,
        http_client_factory: HttpClientFactory = _default_http_client_factory,
    ) -> None:
        self.settings = settings
        self.http_client_factory = http_client_factory

    @tracing.traced("llm.gemma_ocr", tracing.LLM, record_args=False)
    def generate_page(
        self,
        page: RenderedPage,
        *,
        writing_style: str = "printed",
        allow_handwritten: bool = False,
    ) -> OcrBatchResult:
        if writing_style != "printed" and not (
            writing_style == "handwritten" and allow_handwritten
        ):
            raise HandwrittenFallbackForbidden(
                "The Gemma Arabic fallback accepts only printed Arabic or an explicitly enabled handwritten route."
            )
        if page.page_number < 1 or not page.png:
            raise GemmaRequestInvalid(
                "A positive absolute page number and rendered PNG are required."
            )

        openai_style = self.settings.arabic_gemma_api_style == "openai"
        # Ollama keys are never sent to another vendor's endpoint.
        configured_keys = self.settings.arabic_gemma_api_keys or (
            [] if openai_style else self.settings.ollama_api_keys
        )
        key_slots: list[str | None] = configured_keys or [None]
        path = "chat/completions" if openai_style else "api/chat"
        url = f"{self.settings.arabic_gemma_base_url.rstrip('/')}/{path}"
        mime, image = _fit_image(page.png) if openai_style else ("image/png", page.png)
        image_base64 = base64.b64encode(image).decode("ascii")
        usages: list[OcrUsage] = []
        last_output_error: GemmaOutputInvalid | None = None
        final_kind = "provider_unavailable"
        batch_started = time.monotonic()
        attempt_count = 0

        for key_index, api_key in enumerate(key_slots):
            for attempt_index in range(_MAX_OUTPUT_ATTEMPTS_PER_KEY):
                started = time.monotonic()
                attempt_count += 1
                client = None
                try:
                    client = self.http_client_factory(api_key)
                    response = client.post(
                        url,
                        json=self._payload(page, image_base64, mime),
                        headers=self._headers(api_key),
                        timeout=_TIMEOUT,
                    )
                    response.raise_for_status()
                except httpx.HTTPStatusError as error:
                    _close(client)
                    status = error.response.status_code
                    final_kind = self._status_failure_kind(status)
                    self._log_failure(
                        key_index if api_key is not None else None,
                        page.page_number,
                        final_kind,
                        self._elapsed_ms(started),
                    )
                    if final_kind == "invalid_request":
                        raise GemmaRequestInvalid(
                            f"The provider rejected the Gemma OCR request (HTTP {status})."
                        ) from None
                    break
                except (httpx.TransportError, TimeoutError, ConnectionError):
                    _close(client)
                    final_kind = "network_error"
                    self._log_failure(
                        key_index if api_key is not None else None,
                        page.page_number,
                        final_kind,
                        self._elapsed_ms(started),
                    )
                    break
                except Exception:
                    _close(client)
                    self._log_failure(
                        key_index if api_key is not None else None,
                        page.page_number,
                        "client_error",
                        self._elapsed_ms(started),
                    )
                    raise GemmaRequestInvalid(
                        "The configured Gemma OCR request could not be issued."
                    ) from None
                else:
                    _close(client)

                try:
                    payload = response.json()
                except (ValueError, TypeError):
                    payload = None
                if not isinstance(payload, dict):
                    final_kind = "invalid_output"
                    last_output_error = GemmaOutputInvalid(
                        "The provider returned a non-JSON OCR response."
                    )
                    usage = OcrUsage()
                else:
                    if openai_style:
                        payload = self._from_openai(payload)
                    usage = _usage_from_payload(payload)
                    usages.append(usage)
                    text = self._response_text(payload)
                    parsed = parse_complete_page_prefix(
                        text,
                        expected_pages=[page.page_number],
                        provider=_PROVIDER,
                        model=self.settings.arabic_gemma_fallback_model,
                    )
                    if parsed.is_complete and parsed.pages:
                        duration = self._elapsed_ms(batch_started)
                        totals = _sum_usage(usages)
                        logger.info(
                            "Gemma Arabic OCR succeeded key_index=%s model=%s "
                            "pages=%d latency_ms=%d prompt_tokens=%d output_tokens=%d "
                            "thought_tokens=%d total_tokens=%d",
                            key_index if api_key is not None else "none",
                            self.settings.arabic_gemma_fallback_model,
                            page.page_number,
                            duration,
                            totals.prompt_tokens,
                            totals.output_tokens,
                            totals.thought_tokens,
                            totals.total_tokens,
                        )
                        return OcrBatchResult(
                            text=text,
                            provider=_PROVIDER,
                            model=self.settings.arabic_gemma_fallback_model,
                            key_index=key_index if api_key is not None else None,
                            usage=totals,
                            latency_ms=duration,
                            attempt_count=attempt_count,
                        )
                    final_kind = "invalid_output"
                    last_output_error = GemmaOutputInvalid(
                        "The provider returned an incomplete, empty, or repeated page."
                    )

                self._log_failure(
                    key_index if api_key is not None else None,
                    page.page_number,
                    final_kind,
                    self._elapsed_ms(started),
                    usage=usage,
                )
                if attempt_index == 0:
                    continue
                break

        exhausted = GemmaKeysExhausted(
            final_kind=final_kind,
            attempt_usage=usages,
            attempt_count=attempt_count,
            latency_ms=self._elapsed_ms(batch_started),
        )
        if final_kind == "invalid_output" and last_output_error is not None:
            raise exhausted from last_output_error
        raise exhausted

    def _payload(
        self, page: RenderedPage, image_base64: str, mime: str = "image/png"
    ) -> dict[str, Any]:
        prompt = (
            "Transcribe the document body on this confidently printed Arabic page verbatim. "
            "Omit running headers, running footers, and bare page numbers. Keep footnotes. "
            "Output paragraphs, headings, lists, tables, displayed equations, and captions in Markdown. "
            "Read the rightmost column top to bottom, then each column to the left "
            "through the leftmost column, each top to bottom; "
            "keep any English spans and numerals in their original order. "
            f"{DIGIT_RULE} "
            "Do not translate, summarize, infer, perform spelling correction, invent diacritics, "
            "or modernize historical spelling. "
            "Mark illegible text as [غير واضح]. "
            "Do not output image links or image URLs; write a figure's caption as plain text. "
            "If the page has no text at all "
            "(a cover picture, a blank page, a full-page image), write exactly [NO_TEXT] as its Markdown. "
            "Return only this page wrapped "
            f"exactly as <!-- PAGE:{page.page_number} -->, followed by its Markdown, "
            f"then <!-- END_PAGE:{page.page_number} -->."
        )
        max_tokens = min(
            self.settings.arabic_ocr_max_output_tokens,
            self.settings.arabic_gemma_max_output_tokens,
        )
        if self.settings.arabic_gemma_api_style == "openai":
            image_url = {"url": f"data:{mime};base64,{image_base64}"}
            return {
                "model": self.settings.arabic_gemma_fallback_model,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": image_url},
                ]}],
                "stream": False,
                "temperature": 0,
                "max_tokens": max_tokens,
            }
        return {
            "model": self.settings.arabic_gemma_fallback_model,
            "messages": [
                {"role": "user", "content": prompt, "images": [image_base64]}
            ],
            "stream": False,
            "options": {"temperature": 0, "num_predict": max_tokens},
        }

    @staticmethod
    def _from_openai(payload: dict[str, Any]) -> dict[str, Any]:
        """A chat-completions reply in the shape the Ollama path reads."""
        choices = payload.get("choices")
        first = choices[0] if isinstance(choices, list) and choices else {}
        usage = payload.get("usage") or {}
        return {
            "message": first.get("message") if isinstance(first, dict) else None,
            "prompt_eval_count": usage.get("prompt_tokens"),
            "eval_count": usage.get("completion_tokens"),
        }

    @staticmethod
    def _headers(api_key: str | None) -> dict[str, str]:
        return {"Authorization": f"Bearer {api_key}"} if api_key else {}

    @staticmethod
    def _response_text(payload: dict[str, Any]) -> str:
        message = payload.get("message")
        if not isinstance(message, dict):
            return ""
        content = message.get("content")
        return content if isinstance(content, str) else ""

    @staticmethod
    def _status_failure_kind(status: int) -> str:
        if status in (401, 402, 403):  # 402: the account is out of credit
            return "authentication"
        if status == 429:
            return "rate_limited"
        if status == 408:
            return "timeout"
        if status >= 500:
            return "provider_error"
        return "invalid_request"

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return max(0, round((time.monotonic() - started) * 1000))

    def _log_failure(
        self,
        key_index: int | None,
        page_number: int,
        failure_kind: str,
        latency_ms: int,
        *,
        usage: OcrUsage = OcrUsage(),
    ) -> None:
        logger.warning(
            "Gemma Arabic OCR failed key_index=%s model=%s pages=%d "
            "failure_kind=%s latency_ms=%d prompt_tokens=%d output_tokens=%d "
            "thought_tokens=%d total_tokens=%d",
            key_index if key_index is not None else "none",
            self.settings.arabic_gemma_fallback_model,
            page_number,
            failure_kind,
            latency_ms,
            usage.prompt_tokens,
            usage.output_tokens,
            usage.thought_tokens,
            usage.total_tokens,
        )
