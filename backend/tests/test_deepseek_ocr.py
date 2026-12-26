"""DeepSeek reads Arabic pages first when it has a key; anything wrong falls back to today's chain."""
import json

import fitz
import httpx
import pytest

from app.core.config import Settings
from app.extraction import deepseek_ocr
from app.extraction.arabic_ocr import extract_arabic_document
from app.extraction.arabic_types import (
    ClassificationDecision,
    DocumentRoute,
    OcrBatchResult,
    OcrUsage,
    RenderedPage,
    mineru_repairs_apply,
)


def section(number: int, text: str = "نص عربي") -> str:
    return f"<!-- PAGE:{number} -->\n{text}\n<!-- END_PAGE:{number} -->"


def answer(content: str, *, finish: str = "stop", status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={
        "choices": [{"message": {"content": content}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    })


class Inner:
    """Stands for the Gemini client, the start of today's chain."""

    def __init__(self):
        self.batches = []

    def generate_batch(self, pages, validator):
        numbers = [page.page_number for page in pages]
        self.batches.append(numbers)
        return OcrBatchResult(
            text="\n".join(section(n, "من جيميني") for n in numbers), provider="gemini_arabic_flash",
            model="gemini-test", key_index=0, usage=OcrUsage(total_tokens=5), latency_ms=1, attempt_count=1)


def config(**values) -> Settings:
    return Settings(_env_file=None, **{"deepseek_api_key": "test-key", **values})


def reader(replies, inner=None, **values):
    """The wrapped client and the requests it made. ``replies``: responses or exceptions, in order."""
    requests, waiting = [], list(replies)

    def handle(request):
        requests.append(request)
        outcome = waiting.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    client = deepseek_ocr.deepseek_first(
        inner or Inner(), settings=config(**values),
        http_client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handle)))
    return client, requests


def pages(*numbers):
    return [RenderedPage(page_number=n, png=b"picture") for n in numbers]


def complete(text, requested):
    from app.extraction.arabic_adapter import parse_complete_page_prefix
    return len(parse_complete_page_prefix(text, requested, provider="deepseek_arabic", model="m").pages)


def test_without_a_key_the_gemini_client_is_used_as_it_is():
    inner = Inner()
    assert deepseek_ocr.deepseek_first(inner, settings=config(deepseek_api_key="")) is inner


def test_reads_each_page_with_deepseek():
    inner = Inner()
    client, requests = reader([answer(section(3)), answer(section(4))], inner)

    result = client.generate_batch(pages(3, 4), complete)

    assert inner.batches == []
    assert (result.provider, result.model, result.attempt_count) == ("deepseek_arabic", "deepseek-flash", 2)
    assert result.usage == OcrUsage(prompt_tokens=22, output_tokens=14, total_tokens=36)
    assert complete(result.text, (3, 4)) == 2
    sent = json.loads(requests[0].content)
    assert str(requests[0].url) == "https://api.deepseek.com/chat/completions"
    assert requests[0].headers["Authorization"] == "Bearer test-key"
    assert (sent["model"], sent["thinking"], sent["temperature"], sent["max_tokens"], sent["stream"]) == (
        "deepseek-flash", {"type": "disabled"}, 0, 8192, False)
    content = sent["messages"][0]["content"]
    assert content[1] == {"type": "text", "text": "PAGE 3"}
    assert content[2]["image_url"]["url"].startswith("data:image/png;base64,")
    assert content[2]["image_url"]["detail"] == "high"


def test_model_and_endpoint_are_settings():
    client, requests = reader([answer(section(1))], arabic_deepseek_model="other",
                              arabic_deepseek_base_url="http://fake.test/v1/")
    client.generate_batch(pages(1), complete)
    assert str(requests[0].url) == "http://fake.test/v1/chat/completions"
    assert json.loads(requests[0].content)["model"] == "other"


@pytest.mark.parametrize("bad", [
    httpx.ReadTimeout("slow"),
    httpx.ConnectError("down"),
    httpx.Response(500, json={}),
    httpx.Response(429, json={}),
    httpx.Response(401, json={}),
    httpx.Response(302, headers={"Location": "http://elsewhere.test"}),
    httpx.Response(200, content=b"not json"),
    httpx.Response(200, json={"choices": []}),
    answer(""),
    answer(section(1), finish="length"),
    answer("no page markers"),
    answer(section(9)),
    answer(section(1) + "x" * (deepseek_ocr.MAX_ANSWER_BYTES + 1)),
])
def test_an_unusable_answer_falls_back_to_the_whole_batch(bad):
    inner = Inner()
    client, requests = reader([bad], inner)

    result = client.generate_batch(pages(1, 2), complete)

    assert inner.batches == [[1, 2]]
    assert result.provider == "gemini_arabic_flash"
    assert len(requests) == 1


def test_a_trickling_answer_is_cut_off_at_the_deadline(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(deepseek_ocr.time, "monotonic", lambda: now[0])

    def trickle():
        for _ in range(100):
            now[0] += 50
            yield b" "

    inner = Inner()
    client, _ = reader([httpx.Response(200, content=trickle())], inner)
    client.generate_batch(pages(1), complete)
    assert inner.batches == [[1]]


def test_the_time_limit_covers_the_whole_batch(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(deepseek_ocr.time, "monotonic", lambda: now[0])

    def slow_page(number):
        def body():
            now[0] += 80
            yield answer(section(number)).content
        return httpx.Response(200, content=body())

    inner = Inner()
    client, requests = reader([slow_page(1), slow_page(2), slow_page(3)], inner)
    client.generate_batch(pages(1, 2, 3), complete)
    assert len(requests) == 2 and inner.batches == [[1, 2, 3]]


def test_a_compressed_answer_is_refused_unread():
    inner = Inner()
    client, requests = reader(
        [httpx.Response(200, headers={"Content-Encoding": "br"}, stream=httpx.ByteStream(b"x"))], inner)
    client.generate_batch(pages(1), complete)
    assert inner.batches == [[1]] and requests[0].headers["Accept-Encoding"] == "identity"


def test_a_picture_that_cannot_be_prepared_falls_back():
    inner = Inner()
    client, requests = reader([], inner)
    client.generate_batch([RenderedPage(page_number=1, png=b"x" * 6_000_000)], complete)
    assert inner.batches == [[1]] and not requests


def test_a_rejected_key_is_not_tried_again_for_this_document():
    inner = Inner()
    client, requests = reader([httpx.Response(402, json={})], inner)
    client.generate_batch(pages(1), complete)
    client.generate_batch(pages(2), complete)
    assert len(requests) == 1 and inner.batches == [[1], [2]]


def test_two_failed_batches_in_a_row_end_the_attempts():
    inner = Inner()
    client, requests = reader([httpx.Response(500), answer(section(2)), httpx.Response(500),
                               httpx.Response(500)], inner)
    for number in (1, 2, 3, 4, 5):
        client.generate_batch(pages(number), complete)
    assert len(requests) == 4 and inner.batches == [[1], [3], [4], [5]]


@pytest.mark.parametrize("route, style", [
    (DocumentRoute.ARABIC_PRINTED, "printed"), (DocumentRoute.ARABIC_HANDWRITTEN, "handwritten")])
def test_a_document_read_by_deepseek_is_published_as_such(tmp_path, route, style):
    pdf = tmp_path / "a.pdf"
    with fitz.open() as document:
        document.new_page()
        document.save(pdf)
    client, _ = reader([answer(section(1))])
    decision = ClassificationDecision(
        route=route, language="arabic", writing_style=style, text_direction="rtl", confidence=1.0,
        classifier_model="test")

    result = extract_arabic_document(
        pdf_path=pdf, output_dir=tmp_path / "out", classification=decision, gemini_client=client,
        gemma_client=None, settings=config())

    assert result.extractor == "deepseek_arabic"
    assert not mineru_repairs_apply(result.extractor)
    assert [page.provider for page in result.pages] == ["deepseek_arabic"]


def test_compose_passes_the_settings_to_the_services_that_read():
    from pathlib import Path
    for name in ("docker-compose.yml", "docker-compose.prod.yml"):
        compose = (Path(__file__).parents[1] / name).read_text()
        for setting in ("DEEPSEEK_API_KEY", "ARABIC_DEEPSEEK_MODEL", "ARABIC_DEEPSEEK_BASE_URL"):
            assert compose.count(f" {setting}: ${{{setting}:-") == 2, (name, setting)
