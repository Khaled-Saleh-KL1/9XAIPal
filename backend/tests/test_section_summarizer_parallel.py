"""Section summaries run a few at a time: same calls, same order, one bound for the whole worker, and the paper is
readable while they run."""
import threading
import time
from uuid import uuid4

import pytest
from sqlalchemy import text

import app.summarization.section_summarizer_sync as summarizer
import app.workers.tasks as tasks
from app.api.errors import ModelUnavailable
from app.chat.overview_context import build_overview_context
from app.core.config import settings
from app.database.connection import sync_session
from app.database.repositories import section_summaries as summary_repo

MODEL = "parallel-test-model"


def _document(session, sections=8, job="embedding"):
    document_id = uuid4()
    session.execute(
        text("INSERT INTO documents (id, filename, original_filename, status) "
             "VALUES (:id, 'p.pdf', 'p.pdf', 'processing')"),
        {"id": document_id},
    )
    session.execute(
        text("INSERT INTO ingestion_jobs (id, document_id, status) VALUES (:id, :doc, :status)"),
        {"id": uuid4(), "doc": document_id, "status": job},
    )
    for n in range(sections):
        session.execute(
            text("INSERT INTO chunks (id, document_id, sequence_id, chunk_type, heading_path, markdown, plain_text) "
                 "VALUES (:h, :doc, :hs, 'heading', ARRAY[:name], :md, :name), "
                 "(:b, :doc, :bs, 'text', ARRAY[:name], :body, :body)"),
            {"h": uuid4(), "b": uuid4(), "doc": document_id, "hs": 2 * n, "bs": 2 * n + 1,
             "name": f"S{n}", "md": f"# S{n}", "body": f"body of S{n}"},
        )
    session.commit()
    return document_id


class Model:
    """A fake model: later sections answer sooner, so completion order is not reading order."""

    def __init__(self, delay=0.04):
        self.delay, self.calls, self.running, self.peak = delay, [], 0, 0
        self.lock = threading.Lock()

    def __call__(self, messages, **_kwargs):
        user = messages[-1]["content"]
        with self.lock:
            self.calls.append(user)
            self.running += 1
            self.peak = max(self.peak, self.running)
        overview = user.startswith("## ")
        number = 0 if overview else int(user.split()[1].lstrip("S"))
        time.sleep(self.delay * (1 + (7 - number) % 3))
        with self.lock:
            self.running -= 1
        return {"content": "overview" if overview else f"summary of S{number}"}


def _rows(session, document_id):
    session.rollback()
    return session.execute(
        text("SELECT section_id, level, sequence_start, summary_markdown, prompt_hash FROM section_summaries "
             "WHERE document_id = :d ORDER BY created_at, sequence_start"),
        {"d": document_id},
    ).mappings().all()


def _run(session, document_id, **kwargs):
    return summarizer.generate_and_store_section_summaries_sync(session, document_id, model=MODEL, **kwargs)


def test_parallel_calls_keep_the_count_and_the_order(db_session_sync, monkeypatch):
    model = Model()
    monkeypatch.setattr(summarizer, "chat_sync", model)
    document_id = _document(db_session_sync)

    result = _run(db_session_sync, document_id)

    assert result["created"] == 9 and len(model.calls) == 9
    assert model.peak == settings.summary_max_concurrency == 3
    rows = _rows(db_session_sync, document_id)
    assert [r["summary_markdown"] for r in rows] == [f"summary of S{n}" for n in range(8)] + ["overview"]
    assert not any(r["prompt_hash"].endswith(":building") for r in rows)
    overview_input = model.calls[-1]
    assert [overview_input.index(f"summary of S{n}") for n in range(8)] == sorted(
        overview_input.index(f"summary of S{n}") for n in range(8))


def test_the_bound_is_for_the_whole_worker_not_per_document(db_session_sync, monkeypatch):
    model = Model()
    monkeypatch.setattr(summarizer, "chat_sync", model)
    documents = [_document(db_session_sync, 5), _document(db_session_sync, 5)]

    def one(document_id):
        with sync_session() as session:
            _run(session, document_id)

    threads = [threading.Thread(target=one, args=(d,)) for d in documents]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert len(model.calls) == 12
    assert model.peak == 3


def test_a_429_is_waited_out_and_retried(db_session_sync, monkeypatch):
    waits, refused = [], []
    model = Model(delay=0)

    def limited(messages, **kwargs):
        if "body of S1" in messages[-1]["content"] and len(refused) < 2:
            refused.append(1)
            raise ModelUnavailable("limited", status_code=429, retry_after=7.0 if len(refused) == 1 else None)
        return model(messages, **kwargs)

    monkeypatch.setattr(summarizer, "chat_sync", limited)
    monkeypatch.setattr(summarizer, "_sleep", waits.append)
    result = _run(db_session_sync, _document(db_session_sync, 3))

    assert result == {**result, "created": 4, "failed": 0}
    assert waits == [7.0, 10.0]


@pytest.mark.parametrize("status,calls", [(429, 1 + summarizer._RATE_LIMIT_RETRIES), (500, 1)])
def test_retries_are_bounded_and_only_for_429(db_session_sync, monkeypatch, status, calls):
    seen = []

    def down(messages, **_kwargs):
        seen.append(1)
        raise ModelUnavailable("no", status_code=status)

    monkeypatch.setattr(summarizer, "chat_sync", down)
    monkeypatch.setattr(summarizer, "_sleep", lambda _s: None)
    result = _run(db_session_sync, _document(db_session_sync, 1))

    assert result["failed"] == 1 and len(seen) == calls


async def test_readers_do_not_see_a_set_that_is_still_being_written(db_session_sync, db_session, monkeypatch):
    document_id = _document(db_session_sync, 4)
    between, release = threading.Event(), threading.Event()
    model = Model(delay=0)

    def held(messages, **kwargs):
        if "body of S3" in messages[-1]["content"]:
            between.set()
            assert release.wait(30)
        return model(messages, **kwargs)

    monkeypatch.setattr(summarizer, "chat_sync", held)

    def one():
        with sync_session() as session:
            _run(session, document_id)

    worker = threading.Thread(target=one)
    worker.start()
    try:
        assert between.wait(30)
        deadline = time.monotonic() + 10
        while len(_rows(db_session_sync, document_id)) < 3 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(_rows(db_session_sync, document_id)) == 3
        assert (await build_overview_context(db_session, document_id=document_id))["total"] == 0
        assert await summary_repo.get_gists_for_documents(db_session, [document_id]) == {}
        await db_session.rollback()
    finally:
        release.set()
        worker.join(timeout=60)

    assert (await build_overview_context(db_session, document_id=document_id))["total"] == 5


def test_a_run_that_died_half_way_is_done_again(db_session_sync, monkeypatch):
    model = Model(delay=0)
    monkeypatch.setattr(summarizer, "chat_sync", model)
    document_id = _document(db_session_sync, 2)
    _run(db_session_sync, document_id)
    db_session_sync.execute(text("UPDATE section_summaries SET prompt_hash = prompt_hash || :mark"), {"mark": summarizer.BUILDING})
    db_session_sync.commit()

    assert _run(db_session_sync, document_id).get("skipped") is not True
    assert len(model.calls) == 6


def test_a_paper_extracted_again_meanwhile_stops_the_run(db_session_sync, monkeypatch):
    model = Model(delay=0.2)   # slow enough that the run notices before the rest are sent
    document_id = _document(db_session_sync, 8)

    def replaced(messages, **kwargs):
        with sync_session() as other:
            other.execute(text("DELETE FROM chunks WHERE document_id = :d"), {"d": document_id})
            other.commit()
        return model(messages, **kwargs)

    monkeypatch.setattr(summarizer, "chat_sync", replaced)
    result = _run(db_session_sync, document_id)

    assert result == {"skipped": True, "reason": "chunks_replaced"}
    assert len(model.calls) <= 2 * settings.summary_max_concurrency   # the rest were never sent
    assert not _rows(db_session_sync, document_id)


def test_an_overview_that_returns_after_the_paper_was_extracted_again_is_not_stored(db_session_sync, monkeypatch):
    """The paper is readable while its summaries are written, so it can be extracted again during the overview call."""
    model = Model(delay=0)
    document_id = _document(db_session_sync, 3)

    def replaced_during_overview(messages, **kwargs):
        if messages[-1]["content"].startswith("## "):
            with sync_session() as other:
                other.execute(text("DELETE FROM section_summaries WHERE document_id = :d"), {"d": document_id})
                other.execute(text("DELETE FROM chunks WHERE document_id = :d"), {"d": document_id})
                other.commit()
        return model(messages, **kwargs)

    monkeypatch.setattr(summarizer, "chat_sync", replaced_during_overview)
    result = _run(db_session_sync, document_id)

    assert result == {"skipped": True, "reason": "chunks_replaced"}
    assert not _rows(db_session_sync, document_id)


def _task(monkeypatch, summarize):
    monkeypatch.setattr(tasks.sync_engine, "dispose", lambda: None)
    monkeypatch.setattr(tasks, "generate_and_store_section_summaries_sync", summarize)
    monkeypatch.setattr(settings, "generate_figure_descriptions", False)


def _status(document_id):
    with sync_session() as session:
        return tuple(session.execute(
            text("SELECT d.status, j.status FROM documents d JOIN ingestion_jobs j ON j.document_id = d.id "
                 "WHERE d.id = :d ORDER BY j.created_at DESC LIMIT 1"), {"d": document_id}).first())


@pytest.mark.parametrize("job", ["embedding", "summarizing"])
def test_the_paper_is_readable_before_its_summaries(db_session_sync, monkeypatch, job):
    document_id = _document(db_session_sync, 1, job=job)
    seen = []
    _task(monkeypatch, lambda *_a, **_k: seen.append(_status(document_id)) or {"created": 1})

    tasks.generate_section_summaries.run(str(document_id))

    assert seen == [("complete", "complete")]
    assert _status(document_id) == ("complete", "complete")


def test_late_summaries_do_not_close_a_newer_extraction(db_session_sync, monkeypatch):
    document_id = _document(db_session_sync, 1)

    def reextract(*_a, **_k):
        with sync_session() as other:
            other.execute(text("UPDATE documents SET status = 'processing' WHERE id = :d"), {"d": document_id})
            other.execute(text("INSERT INTO ingestion_jobs (id, document_id, status, created_at) "
                               "VALUES (:id, :d, 'queued', now() + interval '1 second')"),
                          {"id": uuid4(), "d": document_id})
            other.commit()
        return {"created": 1}

    _task(monkeypatch, reextract)
    tasks.generate_section_summaries.run(str(document_id))
    assert _status(document_id) == ("processing", "queued")

    _task(monkeypatch, lambda *_a, **_k: {"created": 0})         # a redelivery of the old task
    tasks.generate_section_summaries.run(str(document_id))
    assert _status(document_id) == ("processing", "queued")


def test_a_run_lifts_the_mark_only_from_its_own_rows(db_session_sync, monkeypatch):
    document_id = _document(db_session_sync, 2)
    model = Model(delay=0)

    def with_another_run(messages, **kwargs):
        if messages[-1]["content"].startswith("## "):
            with sync_session() as other:        # a second run has stored a section meanwhile
                other.execute(text("UPDATE section_summaries SET prompt_hash = 'x:other:building' "
                                   "WHERE document_id = :d AND sequence_start = 2"), {"d": document_id})
                other.commit()
        return model(messages, **kwargs)

    monkeypatch.setattr(summarizer, "chat_sync", with_another_run)
    _run(db_session_sync, document_id)

    hashes = [r["prompt_hash"] for r in _rows(db_session_sync, document_id)]
    assert [h for h in hashes if h.endswith("building")] == ["x:other:building"]


def test_the_paper_is_readable_when_its_vectors_are_stored_not_when_summaries_get_a_turn(db_session_sync, monkeypatch):
    document_id = _document(db_session_sync, 1)
    at_dispatch = []
    monkeypatch.setattr(tasks.sync_engine, "dispose", lambda: None)
    monkeypatch.setattr(tasks, "embed_document_chunks_sync", lambda *_a, **_k: 2)
    monkeypatch.setattr(tasks, "embed_document_search_vector_sync", lambda *_a: False)
    monkeypatch.setattr(tasks.generate_section_summaries, "delay",
                        lambda *_a: at_dispatch.append(_status(document_id)))

    tasks.embed_document.apply(args=(str(document_id),), throw=True).get()

    assert at_dispatch == [("complete", "complete")]
