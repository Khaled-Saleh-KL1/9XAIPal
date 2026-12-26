"""Limits that stop crafted or abusive input. Every input here is small."""
import asyncio
import gzip
from contextlib import nullcontext
from uuid import uuid4

import fitz
import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import text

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
    monkeypatch.setattr(settings, "ai_daily_total", 4)         # three of them open to new accounts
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
    from app.api.deps import AskBusy, ai_slot, ask_slot

    monkeypatch.setattr(settings, "ai_daily_per_user", 1)
    user = uuid4()
    for _ in range(3):
        async with ask_slot(user):        # holding a slot alone costs nothing
            pass
    async with ai_slot(user):
        pass
    with pytest.raises(AskBusy):
        async with ai_slot(user):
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


# ── charged once, only for real work, and never all of it to new accounts ────

@pytest.fixture
async def client():
    from app.main import app

    async for key in get_redis().scan_iter("authrl:*"):   # these tests sign up more often than a sender may
        await get_redis().delete(key)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def signed_in(client, db_session):
    email = f"{uuid4()}@example.com"
    answer = await client.post("/api/v1/auth/signup", json={"email": email, "password": "correct horse battery"})
    assert answer.status_code == 201
    return (await db_session.execute(text("SELECT id FROM users WHERE email=:e"), {"e": email})).scalar_one()


async def used(kind):
    keys, _ = quota.keys_and_limits(kind, "x")
    return int(await get_redis().get(keys[1]) or 0)


async def a_paper(db_session, user_id, status="complete"):
    paper = uuid4()
    await db_session.execute(text(
        "INSERT INTO documents (id, user_id, filename, original_filename, status, page_count) "
        "VALUES (:id, :u, :f, :f, :s, 42)"), {"id": paper, "u": user_id, "f": f"{paper}.pdf", "s": status})
    await db_session.commit()
    return paper


async def test_part_of_the_total_is_kept_for_accounts_that_are_not_new(db_session, monkeypatch):
    monkeypatch.setattr(settings, "ai_daily_total", 3)
    old = uuid4()
    await db_session.execute(text(
        "INSERT INTO users (id, email, password_hash, created_at) VALUES (:i, :e, 'x', now() - interval '30 days')"),
        {"i": old, "e": f"{old}@example.com"})
    await db_session.commit()
    made = await db_session.scalar(text("SELECT created_at FROM users WHERE id=:i"), {"i": old})
    await quota.spend("ai", uuid4())
    await quota.spend("ai", uuid4())
    with pytest.raises(HTTPException):
        await quota.spend("ai", uuid4())
    await quota.spend("ai", old, created_at=made)


async def test_a_question_about_no_paper_costs_nothing(client, db_session):
    await signed_in(client, db_session)
    for route in ("ask", "ask/stream"):
        answer = await client.post(f"/api/v1/papers/{uuid4()}/{route}", json={"query": "why?"})
        assert answer.status_code == 404
    assert await used("ai") == 0


async def test_rechunk_is_charged_before_anything_is_destroyed(client, db_session, monkeypatch, tmp_path):
    from app.api.v1.endpoints import documents

    paper = await a_paper(db_session, await signed_in(client, db_session))
    monkeypatch.setattr(documents, "extracted_dir", lambda: tmp_path)
    assert (await client.post(f"/api/v1/papers/{paper}/rechunk")).status_code == 409
    assert await used("ai") == 0                    # nothing to rebuild from, nothing charged
    (tmp_path / str(paper)).mkdir()
    monkeypatch.setattr(settings, "ai_daily_per_user", 1)
    await quota.spend("ai", "someone-else")
    monkeypatch.setattr(settings, "ai_daily_total", 1)
    for _ in range(2):                              # the second answer shows the mark was let go
        answer = await client.post(f"/api/v1/papers/{paper}/rechunk")
        assert "daily limit" in answer.json()["detail"]


async def test_a_forced_summary_run_is_not_swallowed_by_an_earlier_plain_one(client, db_session, monkeypatch):
    from app.api.v1.endpoints import documents

    paper = await a_paper(db_session, await signed_in(client, db_session))
    sent = []
    monkeypatch.setattr(documents.generate_section_summaries, "delay", lambda *a, **k: sent.append(k))
    await client.post(f"/api/v1/papers/{paper}/regenerate-summaries")
    await client.post(f"/api/v1/papers/{paper}/regenerate-summaries?force=true")
    assert sent == [{"force": False}, {"force": True}]
    assert await used("ai") == 10                   # 42 pages cost 5 a run


def test_a_long_book_costs_more_than_a_paper_and_stays_affordable():
    assert quota.cost_of(None) == 1 and quota.cost_of(42) == 5
    assert quota.cost_of(800) == 81 and quota.cost_of(10_000) == 100


async def test_every_requeue_is_counted_and_refused_over_the_limit(client, db_session, monkeypatch):
    from app.api.v1.endpoints import documents

    user = await signed_in(client, db_session)
    paper, job = await a_paper(db_session, user, "failed"), uuid4()
    await db_session.execute(text(
        "INSERT INTO ingestion_jobs (id, document_id, status, error_code) "
        "VALUES (:j, :d, 'failed', 'arabic_style_confirmation_required')"), {"j": job, "d": paper})
    await db_session.commit()
    monkeypatch.setattr(documents.settings, "arabic_ocr_enabled", True)
    monkeypatch.setattr(settings, "imports_daily_per_user", 1)
    assert await quota.take("imports", user)
    answer = await client.post(f"/api/v1/papers/{paper}/arabic-writing-style", json={"writing_style": "printed"})
    assert answer.status_code == 429 and answer.json()["code"] == "daily_limit"
    state = (await db_session.execute(text("SELECT status FROM ingestion_jobs WHERE id=:j"), {"j": job})).scalar_one()
    assert state == "failed"


async def test_an_upload_over_the_daily_limit_is_refused_before_the_file_is_read(client, db_session, monkeypatch):
    user = await signed_in(client, db_session)
    monkeypatch.setattr(settings, "imports_daily_per_user", 1)
    assert await quota.take("imports", user)
    read = []

    async def body():
        read.append(1)
        yield b"--x--\r\n"

    answer = await client.post("/api/v1/papers/upload", content=body(),
                               headers={"content-type": "multipart/form-data; boundary=x"})
    assert answer.status_code == 429 and answer.json()["code"] == "daily_limit" and not read


# ── bodies ───────────────────────────────────────────────────────────────────

async def test_a_question_with_pictures_fits_but_only_for_a_signed_in_reader(client, db_session):
    big = {"query": "what is this?", "images_b64": ["A" * 3_000_000]}
    route = f"/api/v1/papers/{uuid4()}/ask"
    assert (await client.post(route, json=big)).status_code == 401
    await signed_in(client, db_session)
    assert (await client.post(route, json=big)).status_code == 404      # read, then: no such paper


async def test_a_body_that_never_finishes_is_given_up():
    sent = []
    app = BodyLimitMiddleware(None, limit=10, seconds=0.05)

    async def receive():
        await asyncio.sleep(1)

    async def send(message):
        sent.append(message)

    await app({"type": "http", "method": "POST", "path": "/api/v1/x", "headers": []}, receive, send)
    assert sent[0]["status"] == 408


def test_the_request_limit_runs_before_a_body_is_read():
    from app.core.security import RateLimitMiddleware
    from app.main import app

    order = [m.cls for m in app.user_middleware]          # outermost first
    assert order.index(RateLimitMiddleware) < order.index(BodyLimitMiddleware)


def test_a_cut_off_compressed_body_is_an_error_and_a_two_part_one_is_whole():
    packed = {"content-encoding": "gzip"}
    with pytest.raises(httpx.DecodingError):
        read_capped(response(gzip.compress(b"page" * 100)[:-12], **packed), 1000)
    assert read_capped(response(gzip.compress(b"one ") + gzip.compress(b"two"), **packed), 100) == b"one two"


def test_a_scraping_provider_cannot_hand_back_an_endless_answer():
    from app.core.net_safety import CappedTransport

    inner = httpx.MockTransport(lambda request: httpx.Response(200, stream=httpx.ByteStream(b"a" * 101)))
    with httpx.Client(transport=CappedTransport(100, inner)) as client, pytest.raises(BodyTooLarge):
        client.post("https://example.com/scrape", json={})


# ── page pictures are drawn as needed ────────────────────────────────────────

def test_the_vision_reader_draws_only_the_pages_it_will_send(tmp_path):
    from app.extraction import vlm_client

    assert len(vlm_client.render_pages(pdf_with_pages(tmp_path / "a.pdf", 3), 50, 2)) == 2


def test_arabic_pages_are_drawn_when_they_are_used(tmp_path, monkeypatch):
    from app.extraction import arabic_ocr

    drawn = []
    real = fitz.Page.get_pixmap
    monkeypatch.setattr(fitz.Page, "get_pixmap", lambda self, **kw: drawn.append(1) or real(self, **kw))
    pages, texts = arabic_ocr._render_document(pdf_with_pages(tmp_path / "a.pdf", 3), 50)
    assert len(pages) == len(texts) == 3 and not drawn
    assert pages[1].png.startswith(b"\x89PNG") and pages[1].page_number == 2 and len(drawn) == 1


async def test_document_rebuilds_take_turns():
    import time

    from app.api.v1.endpoints import documents

    running, most = 0, 0

    def rebuild():
        nonlocal running, most
        running += 1
        most = max(most, running)
        time.sleep(0.05)
        running -= 1

    await asyncio.gather(*(documents._rebuild_in_turn(rebuild) for _ in range(3)))
    assert most == 1


# ── nothing holds a database connection while it waits ──────────────────────

async def until(condition, seconds=3):
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.01)


async def rechunkable(client, db_session, monkeypatch, tmp_path):
    from app.api.v1.endpoints import documents

    paper = await a_paper(db_session, await signed_in(client, db_session))
    await db_session.commit()
    (tmp_path / str(paper)).mkdir()
    (tmp_path / str(paper) / "a.md").write_text("# Title\n\nSome words to cut into pieces.\n")
    monkeypatch.setattr(documents, "extracted_dir", lambda: tmp_path)
    monkeypatch.setattr(documents.embed_document, "delay", lambda *a, **k: None)
    lock = asyncio.Lock()
    monkeypatch.setattr(documents, "_one_rebuild", lock)
    await lock.acquire()
    return documents, paper, lock


async def test_a_waiting_rechunk_holds_no_database_connection(client, db_session, monkeypatch, tmp_path):
    from app.database.connection import engine

    documents, paper, lock = await rechunkable(client, db_session, monkeypatch, tmp_path)
    request = asyncio.create_task(client.post(f"/api/v1/papers/{paper}/rechunk"))
    await until(lambda: lock._waiters)
    assert engine.pool.checkedout() == 0
    lock.release()
    assert (await request).status_code == 200


async def test_a_rechunk_that_cannot_get_a_turn_is_refused_and_costs_nothing(client, db_session, monkeypatch, tmp_path):
    documents, paper, lock = await rechunkable(client, db_session, monkeypatch, tmp_path)
    monkeypatch.setattr(documents, "_REBUILD_WAIT_SECONDS", 0.05)
    answer = await client.post(f"/api/v1/papers/{paper}/rechunk")
    assert answer.status_code == 503 and answer.headers["Retry-After"]
    assert await used("ai") == 0
    lock.release()
    assert (await client.post(f"/api/v1/papers/{paper}/rechunk")).status_code == 200      # the mark was let go


async def test_a_paper_deleted_while_its_rechunk_waited_stays_deleted(client, db_session, monkeypatch, tmp_path):
    documents, paper, lock = await rechunkable(client, db_session, monkeypatch, tmp_path)
    request = asyncio.create_task(client.post(f"/api/v1/papers/{paper}/rechunk"))
    await until(lambda: lock._waiters)
    await db_session.execute(text("DELETE FROM documents WHERE id=:id"), {"id": paper})
    await db_session.commit()
    lock.release()
    assert (await request).status_code == 404


@pytest.mark.parametrize("route", ["ask", "ask/stream"])
async def test_a_question_waiting_for_the_model_holds_no_database_connection(client, db_session, monkeypatch, route):
    from app.api import deps
    from app.database.connection import engine

    paper = await a_paper(db_session, await signed_in(client, db_session))
    await db_session.commit()
    full = asyncio.Semaphore(0)
    monkeypatch.setattr(deps, "_ask_semaphore", full)
    monkeypatch.setattr(settings, "ask_acquire_timeout_s", 0.5)
    request = asyncio.create_task(client.post(f"/api/v1/papers/{paper}/{route}", json={"query": "why?"}))
    await until(lambda: full._waiters)
    assert engine.pool.checkedout() == 0
    await request


# ── the daily limit needs no second database connection ─────────────────────

async def test_counting_opens_no_database_connection(monkeypatch):
    from app.database.connection import engine
    from datetime import datetime, timedelta, timezone

    monkeypatch.setattr(settings, "ai_daily_per_user", 1)
    monkeypatch.setattr(settings, "ai_daily_total", 3)
    opened = []
    monkeypatch.setattr(quota, "async_session_factory", lambda: opened.append(1), raising=False)
    old = datetime.now(timezone.utc) - timedelta(days=30)
    one = uuid4()
    assert await quota.take("ai", one)
    assert not await quota.take("ai", one, created_at=old)          # per user
    assert await quota.take("ai", uuid4())
    assert not await quota.take("ai", uuid4())                      # the kept third
    assert await quota.take("ai", uuid4(), created_at=old)
    assert not opened and engine.pool.checkedout() == 0


# ── large bodies: one per reader, no endless waiting, no trickling ──────────

def chat_app(monkeypatch, downstream, user=None):
    from app.core import body_limit

    async def signed_in_as(scope):
        return user or {"id": "one"}

    monkeypatch.setattr(body_limit, "_admitted", signed_in_as)
    app = BodyLimitMiddleware(downstream, limit=1000)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


ASK = "/api/v1/papers/x/ask"


async def echo_app(scope, receive, send):
    from starlette.responses import JSONResponse

    total, more = 0, True
    while more:
        message = await receive()
        total, more = total + len(message.get("body", b"")), message.get("more_body", False)
    await JSONResponse({"size": total})(scope, receive, send)


async def test_one_reader_has_one_large_body_at_a_time(monkeypatch):
    started, finish = asyncio.Event(), asyncio.Event()

    async def slow(scope, receive, send):
        started.set()
        await finish.wait()
        await echo_app(scope, receive, send)

    async with chat_app(monkeypatch, slow) as client:
        first = asyncio.create_task(client.post(ASK, content=b"a" * 2000))
        await asyncio.wait_for(started.wait(), 3)
        second = await client.post(ASK, content=b"a" * 2000)
        finish.set()
        assert second.status_code == 429 and (await first).status_code == 200
        assert (await client.post(ASK, content=b"a" * 2000)).status_code == 200


async def test_waiting_for_the_large_body_slot_ends(monkeypatch):
    from app.core import body_limit

    monkeypatch.setattr(body_limit, "_large", asyncio.Semaphore(0))
    monkeypatch.setattr(body_limit, "SLOT_WAIT_SECONDS", 0.05)
    async with chat_app(monkeypatch, echo_app) as client:
        assert (await client.post(ASK, content=b"a" * 2000)).status_code == 503


@pytest.mark.parametrize("name,value", [("IDLE_SECONDS", 0.05), ("GRACE_SECONDS", 0.2)])
async def test_a_stalled_or_trickling_body_is_given_up(monkeypatch, name, value):
    from app.core import body_limit

    monkeypatch.setattr(body_limit, name, value)

    async def body():
        for _ in range(100):
            yield b"a" * 30
            await asyncio.sleep(10 if name == "IDLE_SECONDS" else 0.02)

    async with chat_app(monkeypatch, echo_app) as client:
        async with asyncio.timeout(3):
            sent = [{"type": "http.request", "body": b"a", "more_body": True}]

            async def receive():
                if name == "IDLE_SECONDS":
                    if sent:
                        return sent.pop()
                    await asyncio.sleep(10)
                await asyncio.sleep(0.02)
                return {"type": "http.request", "body": b"a", "more_body": True}

            answers = []

            async def send(message):
                answers.append(message)

            await BodyLimitMiddleware(echo_app, limit=1000)(
                {"type": "http", "method": "POST", "path": "/api/v1/x", "headers": []}, receive, send)
    assert answers[0]["status"] == 408


async def test_request_bodies_held_at_once_are_bounded(monkeypatch):
    from app.core import body_limit

    monkeypatch.setattr(body_limit, "HELD_LIMIT", 3000)
    monkeypatch.setattr(body_limit, "SMALL_BODY", 100)
    started, finish = asyncio.Event(), asyncio.Event()

    async def slow(scope, receive, send):
        started.set()
        await finish.wait()
        await echo_app(scope, receive, send)

    app = BodyLimitMiddleware(slow, limit=2500)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        first = asyncio.create_task(client.post("/api/v1/x", content=b"a" * 2000))
        await asyncio.wait_for(started.wait(), 3)
        assert (await client.post("/api/v1/x", content=b"a" * 2000)).status_code == 503
        small = asyncio.create_task(client.post("/api/v1/x", content=b"a" * 50))      # ordinary requests still pass
        finish.set()
        assert (await small).status_code == 200 and (await first).status_code == 200
        assert body_limit._held == 0


async def test_a_large_question_needs_the_same_admission_as_any_request(client, db_session, monkeypatch):
    from app.core import capacity

    paper = await a_paper(db_session, await signed_in(client, db_session))

    async def full(user_id):
        return False, 3

    monkeypatch.setattr(capacity, "touch_and_check_admission", full)
    big = {"query": "q", "images_b64": ["a" * (3 * 1024 * 1024)]}
    assert (await client.post(f"/api/v1/papers/{paper}/ask", json=big)).status_code == 423


# ── tiny compressed members ─────────────────────────────────────────────────

def gzipped(body):
    return response(body, **{"content-encoding": "gzip"})


def test_many_tiny_compressed_members_are_refused():
    with pytest.raises(BodyTooLarge):
        read_capped(gzipped(gzip.compress(b"") * 2000), 10_000_000)
    with pytest.raises(BodyTooLarge):
        read_capped(gzipped(gzip.compress(b"") * 20_000), 1000)        # the bytes as sent have a ceiling too
    assert read_capped(gzipped(gzip.compress(b"a") * 50), 1000) == b"a" * 50
    big = bytes(range(256)) * 4000
    assert read_capped(gzipped(gzip.compress(big) + gzip.compress(big)), len(big) * 2) == big * 2


def test_the_deadline_holds_inside_one_chunk(monkeypatch):
    from app.core import net_safety

    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(net_safety.time, "monotonic", lambda: next(clock))
    with pytest.raises(httpx.ReadTimeout):
        read_capped(gzipped(gzip.compress(b"a") * 500), 10_000, seconds=300)


# ── Arabic search's model calls are counted ─────────────────────────────────

@pytest.mark.parametrize("call", ["understand", "translate"])
async def test_search_model_calls_are_counted_and_fall_back_when_used_up(monkeypatch, call):
    from app.llm import client as llm_client
    from app.services import arabic_query_understanding, query_translation

    asked = []

    async def chat(*a, **k):
        asked.append(1)
        return {"content": '{"msa": "ما هو", "keywords": ["ما", "هو", "ذا"], "english": "what"}'}

    monkeypatch.setattr(llm_client, "chat", chat)
    monkeypatch.setattr(settings, "ai_daily_per_user", 1)
    quota.reader.set((str(uuid4()), None))
    run = (arabic_query_understanding.understand_arabic_query if call == "understand"
           else lambda q: query_translation.translated_query(q, "english"))
    assert await run(f"سؤال {uuid4()}") is not None
    assert await run(f"سؤال {uuid4()}") is None
    assert len(asked) == 1


# ── a task that kills its worker ────────────────────────────────────────────

def test_a_redelivered_task_is_given_up():
    from app.workers.redelivery import MAX_RUNS, give_up_after_deaths

    runs, given_up = [], []

    class Task:
        name = "t"

        class request:
            id = str(uuid4())

    @give_up_after_deaths(lambda args, kwargs: given_up.append(args))
    def work(task, document_id):
        runs.append(1)
        raise SystemExit                  # the worker dies: no chance to tidy up

    for _ in range(MAX_RUNS):
        with pytest.raises(SystemExit):
            work(Task(), "doc")
    assert work(Task(), "doc")["status"] == "failed"
    assert len(runs) == MAX_RUNS and given_up == [("doc",)]

    @give_up_after_deaths(lambda a, k: None)
    def fine(task, document_id):
        return {"status": "complete"}

    for _ in range(MAX_RUNS + 2):
        assert fine(Task(), "doc")["status"] == "complete"


def test_article_tasks_give_up():
    from app.workers import tasks

    for task in (tasks.process_article_ingestion, tasks.generate_article_thumbnail):
        assert getattr(task.run, "gives_up", False) or getattr(task.run.__wrapped__, "gives_up", False)


# ── storage ─────────────────────────────────────────────────────────────────

async def test_a_reader_has_a_storage_quota(db_session, monkeypatch):
    from app.api.errors import UploadAdmissionError
    from app.services.upload_admission import accept_identity

    monkeypatch.setattr(settings, "user_storage_max_mb", 2)
    user = uuid4()
    await db_session.execute(text("INSERT INTO users(id,email,password_hash) VALUES (:i,:e,'x')"),
                             {"i": user, "e": f"{user}@example.com"})
    await db_session.commit()

    async def add(identity, size):
        await accept_identity(db_session, user_id=user, identity=identity, filename=identity + ".pdf",
                              original_filename="a.pdf", file_size_bytes=size, doc_kind="paper")
        await db_session.commit()

    await add("a" * 64, 1024 * 1024)
    with pytest.raises(UploadAdmissionError) as refused:
        await add("b" * 64, 2 * 1024 * 1024)
    assert refused.value.status_code == 413
    await db_session.rollback()
    await add("a" * 64, 1024 * 1024)          # the same file again is not new storage


def test_uploads_stop_at_the_free_disk_floor(monkeypatch):
    from collections import namedtuple
    from app.api.errors import InsufficientStorage
    from app.services import ingestion

    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(ingestion.shutil, "disk_usage", lambda p: usage(1000 * 1024**3, 100 * 1024**3, 1 * 1024**3))
    with pytest.raises(InsufficientStorage):
        ingestion.check_disk_headroom()


async def test_uploads_queue_beyond_a_few_at_a_time(monkeypatch):
    from app.core import upload_guard

    monkeypatch.setattr(upload_guard, "_uploads", asyncio.Semaphore(3))
    running, most = 0, 0

    async def downstream(scope, receive, send):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.05)
        running -= 1

    async def admission(scope):
        return None

    async def who(scope):
        return uuid4()

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        pass

    guard = upload_guard.UploadGuardMiddleware(downstream, admission=admission, who=who)
    scope = {"type": "http", "method": "POST", "path": "/api/v1/papers/upload", "headers": []}
    await asyncio.gather(*(guard(dict(scope), receive, send) for _ in range(6)))
    assert most == 3 and running == 0 and not upload_guard._user_turns

    one = uuid4()

    async def same(scope):
        return one

    most = 0
    guard = upload_guard.UploadGuardMiddleware(downstream, admission=admission, who=same)
    await asyncio.gather(*(guard(dict(scope), receive, send) for _ in range(4)))
    assert most == 2


# ── export ──────────────────────────────────────────────────────────────────

async def test_an_export_too_large_to_build_in_memory_is_refused(client, db_session, monkeypatch):
    from app.api.v1.endpoints import export

    user = await signed_in(client, db_session)
    big, small = await a_paper(db_session, user), await a_paper(db_session, user)
    for paper, size in ((big, 5000), (small, 10)):
        await db_session.execute(text(
            "INSERT INTO personal_notes (document_id, anchor_sequence_id, body) VALUES (:d, 1, :b)"),
            {"d": paper, "b": "x" * size})
    await db_session.commit()
    monkeypatch.setattr(export, "MAX_EXPORT_NOTE_BYTES", 3000)
    body = {"format": "markdown", "document_ids": [str(small)]}
    assert (await client.post("/api/v1/export", json=body)).status_code == 200        # only what is asked for counts
    assert (await client.post("/api/v1/export", json={"format": "markdown"})).status_code == 413
    assert (await client.get("/api/v1/export/notes.zip")).status_code == 413


async def test_reranking_is_counted_and_skipped_when_used_up(monkeypatch):
    from app.llm import client as llm_client
    from app.services import retrieval_reranking

    async def chat(*a, **k):
        raise AssertionError("no model call over the limit")

    async def headings(session, candidates):
        return {}

    monkeypatch.setattr(llm_client, "chat", chat)
    monkeypatch.setattr(retrieval_reranking, "_candidate_headings", headings)
    monkeypatch.setattr(retrieval_reranking, "_messages", lambda *a: [])
    monkeypatch.setattr(settings, "ai_daily_per_user", 1)
    user = str(uuid4())
    quota.reader.set((user, None))
    assert await quota.take("ai", user)
    assert await retrieval_reranking._rerank_and_cache(None, "q", [{"id": 1}], "k", 1) is None


async def test_a_given_up_article_is_marked_failed(db_session):
    from app.workers import tasks

    user = uuid4()
    await db_session.execute(text("INSERT INTO users(id,email,password_hash) VALUES (:i,:e,'x')"),
                             {"i": user, "e": f"{user}@example.com"})
    paper, job = await a_paper(db_session, user, "processing"), uuid4()
    await db_session.execute(text("INSERT INTO ingestion_jobs(id,document_id,status) VALUES (:j,:d,'extracting')"),
                             {"j": job, "d": paper})
    await db_session.commit()
    await asyncio.to_thread(tasks._fail_article, (str(paper), str(job), "https://example.test/a"), {})
    for table, row in (("documents", paper), ("ingestion_jobs", job)):
        assert await db_session.scalar(text(f"SELECT status FROM {table} WHERE id=:i"), {"i": row}) == "failed"


async def _reader(db_session):
    user = uuid4()
    await db_session.execute(text("INSERT INTO users(id,email,password_hash) VALUES (:i,:e,'x')"),
                             {"i": user, "e": f"{user}@example.com"})
    await db_session.commit()
    return user


async def test_adding_a_reference_counts_against_storage(db_session, monkeypatch):
    from app.api.errors import UploadAdmissionError
    from app.api.v1.endpoints import chunks

    monkeypatch.setattr(settings, "user_storage_max_mb", 1)
    user = await _reader(db_session)
    await db_session.execute(text("""INSERT INTO documents(user_id,filename,original_filename,file_size_bytes)
        VALUES (:u,'a.pdf','a.pdf',:s)"""), {"u": user, "s": 1024 * 1024})
    await db_session.commit()

    with pytest.raises(UploadAdmissionError) as refused:
        await chunks._import_reference(db_session, uuid4(), 1,
                                       {"resolved_pdf_url": "https://example.test/a.pdf"}, {"id": user})
    assert refused.value.code == "user_storage_full"


async def test_a_url_pdf_counts_its_real_size(db_session, db_session_sync, tmp_path, monkeypatch):
    from app.api.errors import UploadAdmissionError
    from app.extraction import pipeline_sync as ps

    monkeypatch.setattr(settings, "user_storage_max_mb", 1)
    monkeypatch.setattr(ps, "documents_dir", lambda: tmp_path)
    monkeypatch.setattr(ps, "assets_dir", lambda: tmp_path)
    monkeypatch.setattr(ps, "ensure_storage_dirs", lambda: None)
    user = await _reader(db_session)
    doc = uuid4()
    await db_session.execute(text("""INSERT INTO documents(id,user_id,filename,original_filename,doc_kind)
        VALUES (:i,:u,'a.html','a','article')"""), {"i": doc, "u": user})
    await db_session.commit()

    def adopt(size):
        ps._adopt_pdf_from_url(db_session_sync, document_id=doc, url="https://example.test/a.pdf", pdf=b"x" * size)

    with pytest.raises(UploadAdmissionError) as refused:
        adopt(1024 * 1024 + 1)
    assert ps._sanitize_error_for_user(refused.value) == refused.value.detail
    assert not (tmp_path / f"{doc}.pdf").exists()
    db_session_sync.rollback()

    adopt(1024 * 1024)                      # exactly the limit fits
    assert (tmp_path / f"{doc}.pdf").stat().st_size == 1024 * 1024


@pytest.mark.parametrize("limit,when", [(0, "before"), (1, "before"), (1, "after_reserving"), (0, "while_publishing")])
async def test_a_url_pdf_whose_row_was_deleted_leaves_no_file(db_session, db_session_sync, tmp_path, monkeypatch,
                                                             limit, when):
    from celery.exceptions import Ignore
    from app.extraction import pipeline_sync as ps

    monkeypatch.setattr(settings, "user_storage_max_mb", limit)
    monkeypatch.setattr(ps, "documents_dir", lambda: tmp_path)
    monkeypatch.setattr(ps, "assets_dir", lambda: tmp_path / "assets")
    monkeypatch.setattr(ps, "ensure_storage_dirs", lambda: None)
    (tmp_path / "assets").mkdir()
    doc = uuid4()
    if when != "before":
        user = await _reader(db_session)
        await db_session.execute(text("""INSERT INTO documents(id,user_id,filename,original_filename,doc_kind)
            VALUES (:i,:u,'a.html','a','article')"""), {"i": doc, "u": user})
        await db_session.commit()

    def delete_row():
        db_session_sync.execute(text("DELETE FROM documents WHERE id=:i"), {"i": doc})

    if when == "after_reserving":
        commit = db_session_sync.commit

        def commit_then_lose_the_row():
            monkeypatch.setattr(db_session_sync, "commit", commit)
            delete_row()
            commit()

        monkeypatch.setattr(db_session_sync, "commit", commit_then_lose_the_row)
    if when == "while_publishing":
        replace = ps.os.replace

        def replace_then_lose_the_row(source, target):
            replace(source, target)
            delete_row()

        monkeypatch.setattr(ps.os, "replace", replace_then_lose_the_row)

    with pytest.raises(Ignore):
        ps._adopt_pdf_from_url(db_session_sync, document_id=doc, url="https://example.test/a.pdf", pdf=b"%PDF-x")
    assert not list(tmp_path.rglob("*.pdf"))
