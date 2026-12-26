"""Limits that stop crafted or abusive input. Every input here is small."""
import gzip
from contextlib import nullcontext
from uuid import uuid4

import fitz
import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from pydantic import ValidationError

from app.core import quota
from app.core.body_limit import BodyLimitMiddleware
from app.core.config import settings
from app.core.net_safety import BodyTooLarge, read_capped
from app.core.redis import get_redis


def small_app(limit=1000):
    app = FastAPI()
    app.add_middleware(BodyLimitMiddleware, limit=limit, exempt=("/api/v1/papers/upload",))

    @app.post("/api/v1/x")
    @app.post("/api/v1/papers/upload")
    async def echo(request: Request):
        return {"size": len(await request.body())}

    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_an_oversized_request_body_is_refused_with_or_without_a_length():
    async with small_app() as client:
        assert (await client.post("/api/v1/x", content=b"a" * 1000)).json() == {"size": 1000}
        assert (await client.post("/api/v1/x", content=b"a" * 1001)).status_code == 413

        async def chunks():
            for _ in range(3):
                yield b"a" * 600

        assert (await client.post("/api/v1/x", content=chunks())).status_code == 413
        # The upload routes keep their own, larger cap (app/core/upload_guard.py).
        assert (await client.post("/api/v1/papers/upload", content=b"a" * 5000)).status_code == 200


def test_the_app_installs_the_body_limit():
    from app.main import app

    assert any(m.cls is BodyLimitMiddleware for m in app.user_middleware)


async def test_daily_quota_counts_per_user_and_in_total(monkeypatch):
    monkeypatch.setattr(settings, "ai_daily_per_user", 2)
    monkeypatch.setattr(settings, "ai_daily_total", 3)
    one, two = uuid4(), uuid4()
    await quota.spend("ai", one)
    await quota.spend("ai", one)
    with pytest.raises(HTTPException) as refused:
        await quota.spend("ai", one)
    assert refused.value.status_code == 429 and int(refused.value.headers["Retry-After"]) > 0
    await quota.spend("ai", two)          # the refused call was not counted against the total
    with pytest.raises(HTTPException):
        await quota.spend("ai", two)      # the total is full, although this user is under their own limit


async def test_an_ai_answer_over_the_daily_limit_is_refused(monkeypatch):
    from app.api.deps import AskBusy, ask_slot

    monkeypatch.setattr(settings, "ai_daily_per_user", 1)
    user = uuid4()
    async with ask_slot(user):
        pass
    with pytest.raises(AskBusy):
        async with ask_slot(user):
            pass


def response(body: bytes, **headers):
    return httpx.Response(200, headers=headers, stream=httpx.ByteStream(body))


def test_a_compressed_body_is_measured_after_it_is_unpacked():
    page = b"<p>hello</p>" * 10
    assert read_capped(response(gzip.compress(page), **{"content-encoding": "gzip"}), 1000) == page
    assert read_capped(response(page), 1000) == page
    with pytest.raises(BodyTooLarge):
        read_capped(response(gzip.compress(b"a" * 100_000), **{"content-encoding": "gzip"}), 1000)
    with pytest.raises(BodyTooLarge):
        read_capped(response(b"a" * 1001), 1000)
    with pytest.raises(httpx.DecodingError):
        read_capped(response(b"xx", **{"content-encoding": "br"}), 1000)


def test_a_body_that_trickles_in_is_given_up(monkeypatch):
    from app.core import net_safety

    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(net_safety.time, "monotonic", lambda: next(clock))

    class Drip(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(50):
                yield b"a"

    with pytest.raises(httpx.ReadTimeout):
        read_capped(httpx.Response(200, stream=Drip()), 1000, seconds=300)


def test_bytes_after_the_end_of_a_compressed_body_are_not_kept():
    class Junk(httpx.SyncByteStream):
        def __iter__(self):
            yield gzip.compress(b"page")
            for _ in range(3):
                yield b"j" * 1000

    assert read_capped(httpx.Response(200, headers={"content-encoding": "gzip"}, stream=Junk()), 100) == b"page"


def test_text_sent_to_the_model_has_a_length_limit():
    from app.api.v1.endpoints.ask import AskPayload
    from app.api.v1.endpoints.notes import NoteRequest
    from app.api.v1.endpoints.studies import ChatRequest

    assert AskPayload(query="q" * 20_000).query
    for build in (
        lambda: AskPayload(query="q" * 20_001),
        lambda: ChatRequest(question="q" * 20_001),
        lambda: NoteRequest(question="q" * 20_001, anchor={"sequence_id": 1}),
        lambda: NoteRequest(question="q", anchor={"sequence_id": 1, "quote": "q" * 100_001}),
    ):
        with pytest.raises(ValidationError):
            build()


def pdf_with_pages(path, pages):
    doc = fitz.open()
    for _ in range(pages):
        doc.new_page(width=200, height=200)
    doc.save(path)
    doc.close()
    return path


def test_a_pdf_with_too_many_pages_is_stopped_before_extraction(tmp_path, monkeypatch):
    from app.extraction import pipeline_sync

    monkeypatch.setattr(settings, "max_pdf_pages", 3)
    pipeline_sync.check_page_count(pdf_with_pages(tmp_path / "ok.pdf", 3))
    with pytest.raises(pipeline_sync.PdfTooLong) as refused:
        pipeline_sync.check_page_count(pdf_with_pages(tmp_path / "long.pdf", 4))
    assert "3 pages" in refused.value.public_message
    from app.services.failures import classify_failure

    assert classify_failure(refused.value)[0] == "user_input"


def test_a_pdf_whose_pages_cannot_be_counted_is_not_let_through(tmp_path):
    from app.extraction import pipeline_sync

    (tmp_path / "broken.pdf").write_bytes(b"not a pdf")
    with pytest.raises(pipeline_sync.PdfUnreadable):
        pipeline_sync.check_page_count(tmp_path / "broken.pdf")


async def test_a_heavy_rerun_is_not_queued_twice():
    await get_redis().delete("rerun:summaries:doc")
    assert await quota.first_request("summaries", "doc", 60)
    assert not await quota.first_request("summaries", "doc", 60)
    await get_redis().delete("rerun:summaries:doc")


def test_the_request_limit_counts_an_ipv6_network_as_one_sender():
    from app.core.security import RateLimitMiddleware
    from starlette.testclient import TestClient

    app = FastAPI()

    @app.get("/api/x")
    async def x():
        return {}

    app.add_middleware(RateLimitMiddleware, limit_per_minute=1)
    one = TestClient(app, client=("2001:db8::1", 1))
    assert one.get("/api/x").status_code == 200
    assert TestClient(one.app, client=("2001:db8::2", 1)).get("/api/x").status_code == 429


async def test_work_that_keeps_killing_the_worker_is_given_up(db_session):
    from sqlalchemy import text

    from app.workers.execution_claims import ExecutionClaim, GivenUp

    user = (await db_session.execute(text(
        "INSERT INTO users (email, password_hash) VALUES ('poison@example.test', 'x') RETURNING id"))).scalar_one()
    document = (await db_session.execute(text(
        "INSERT INTO documents (user_id, filename, original_filename, status) "
        "VALUES (:u, 'a.pdf', 'a.pdf', 'processing') RETURNING id"), {"u": user})).scalar_one()
    job = (await db_session.execute(text(
        "INSERT INTO ingestion_jobs (document_id, status, execution_state, claim_expires_at) "
        "VALUES (:d, 'extracting', 'running', clock_timestamp() - interval '1 second') RETURNING id"),
        {"d": document})).scalar_one()
    await db_session.commit()

    for run in range(1, ExecutionClaim.max_interrupted + 1):
        claim = ExecutionClaim("ingestion", job, "delivery", 0)
        with pytest.raises(GivenUp) if run == ExecutionClaim.max_interrupted else nullcontext():
            claim.__enter__()
            try:
                claim.check_not_poisonous()
            finally:
                claim.abandon()           # the worker dies here: no outcome, the claim stays behind
        assert claim.interrupted == run
        await db_session.execute(text(
            "UPDATE ingestion_jobs SET claim_expires_at = clock_timestamp() - interval '1 second' WHERE id=:j"), {"j": job})
        await db_session.commit()
    status = (await db_session.execute(text("SELECT status FROM documents WHERE id=:d"), {"d": document})).scalar_one()
    assert status == "failed"


async def test_new_extraction_jobs_stop_at_the_daily_limit(db_session, monkeypatch):
    from sqlalchemy import text

    from app.api.errors import UploadAdmissionError
    from app.services.ingestion import create_ingestion_job

    monkeypatch.setattr(settings, "imports_daily_per_user", 1)
    user = (await db_session.execute(text(
        "INSERT INTO users (email, password_hash) VALUES ('daily@example.test', 'x') RETURNING id"))).scalar_one()
    documents = [(await db_session.execute(text(
        "INSERT INTO documents (user_id, filename, original_filename, status) "
        "VALUES (:u, :n, :n, 'processing') RETURNING id"), {"u": user, "n": f"{n}.pdf"})).scalar_one() for n in range(2)]
    await create_ingestion_job(db_session, documents[0])
    with pytest.raises(UploadAdmissionError) as refused:
        await create_ingestion_job(db_session, documents[1])
    assert refused.value.code == "daily_limit"
