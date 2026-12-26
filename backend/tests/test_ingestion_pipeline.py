from contextlib import contextmanager

import pytest
from unittest.mock import MagicMock, patch
from pathlib import Path
from uuid import uuid4

from app.database.connection import sync_session
from app.workers.tasks import _publish_if_waiting

from sqlalchemy import text
from app.extraction.pipeline_sync import run_pipeline_sync
from app.extraction.mineru_client import MinerUError
from app.extraction.jobs import JobStatus


@pytest.fixture(autouse=True)
def countable_pages(monkeypatch):
    """These runs use stand-in files with the reader mocked; the page cap has its own tests."""
    monkeypatch.setattr("app.extraction.pipeline_sync.check_page_count", lambda path: None)


@pytest.fixture(autouse=True)
def _keep_legacy_pipeline_tests_on_explicit_flag_off(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "arabic_ocr_enabled", False)


def test_run_pipeline_success(
    db_session_sync,
    tmp_path,
    monkeypatch,
):
    # Setup document and job IDs
    doc_id = uuid4()
    job_id = uuid4()
    pdf_path = tmp_path / "test.pdf"
    pdf_path.write_text("fake pdf content")

    # Insert initial document and job
    db_session_sync.execute(
        text(
            "INSERT INTO documents (id, filename, original_filename, status) "
            "VALUES (:id, 'test.pdf', 'original.pdf', 'queued')"
        ),
        {"id": doc_id},
    )
    db_session_sync.execute(
        text(
            "INSERT INTO ingestion_jobs (id, document_id, status) "
            "VALUES (:id, :doc_id, 'queued')"
        ),
        {"id": job_id, "doc_id": doc_id},
    )
    db_session_sync.commit()

    # Configure mocks
    fake_extracted_dir = tmp_path / "extracted"
    fake_extracted_dir.mkdir()

    fake_md = fake_extracted_dir / "output.md"
    fake_md.write_text(
        "# Introduction\nThis is a test research paper.\n\n"
        "## Method\nHere is a formula:\n$$\nx = y + 1\n$$\n\n"
        "Here is a figure:\n![A diagram](images/fig1.png)\n\n"
        "And a table:\n| A | B |\n|---|---|\n| 1 | 2 |\n"
    )

    img_path = fake_extracted_dir / "images" / "fig1.png"
    img_path.parent.mkdir(parents=True, exist_ok=True)
    img_path.write_text("fake image data")

    monkeypatch.setattr("app.core.config.settings.generate_figure_descriptions", True)

    with patch("app.extraction.pipeline_sync.extract_pdf_sync", return_value=(fake_extracted_dir, "mineru")) as mock_extract, \
         patch("app.extraction.pipeline_sync.find_markdown_output", return_value=fake_md) as mock_find_md, \
         patch("app.extraction.pipeline_sync.find_images", return_value=[img_path]) as mock_find_images, \
         patch("app.extraction.pipeline_sync.move_asset_to_storage", return_value={
             "asset_type": "image",
             "file_path": f"{doc_id}/moved_fig1.png",
             "mime_type": "image/png",
             "original_name": "fig1.png",
         }) as mock_move_asset, \
         patch("app.workers.tasks.embed_document.delay") as mock_embed_delay, \
         patch("app.workers.tasks.generate_figure_descriptions.delay") as mock_figure_delay:

        # Run the pipeline
        run_pipeline_sync(
            db_session_sync,
            document_id=doc_id,
            job_id=job_id,
            pdf_path=pdf_path,
        )

        # run_pipeline_sync also passes an on_progress callback (a closure over
        # this call's session/job_id — not something we can compare by
        # identity), so check the positional args and that the kwarg exists
        # rather than the exact call signature.
        mock_extract.assert_called_once()
        assert mock_extract.call_args.args == (pdf_path, str(doc_id))
        assert callable(mock_extract.call_args.kwargs.get("on_progress"))
        mock_find_md.assert_called_once_with(fake_extracted_dir)
        mock_find_images.assert_called_once_with(fake_extracted_dir)
        mock_move_asset.assert_called_once_with(img_path, document_id=str(doc_id))
        # Fast profile: whole-document embeddings are still skipped, but the
        # optional retrieval-only figure index is dispatched in the background.
        mock_embed_delay.assert_not_called()
        mock_figure_delay.assert_called_once_with(str(doc_id))

    # 1. Under the fast profile extraction IS the readiness pipeline, so the
    # document is complete the moment its chunks are persisted. The optional
    # figure task enriches retrieval later without changing readiness.
    res = db_session_sync.execute(
        text("SELECT status FROM documents WHERE id = :id"), {"id": doc_id}
    )
    assert res.scalar_one() == "complete"

    res = db_session_sync.execute(
        text("SELECT status FROM ingestion_jobs WHERE id = :id"), {"id": job_id}
    )
    assert res.scalar_one() == "complete"

    # The skip is recorded for auditability, the same way paper-only mode does.
    res = db_session_sync.execute(
        text("SELECT embedding_mode, embedding_skip_reason FROM documents WHERE id = :id"),
        {"id": doc_id},
    )
    row = res.mappings().one()
    assert row["embedding_mode"] == "skipped"
    assert row["embedding_skip_reason"] == "fast_ingest"

    # 2. Verify chunks were persisted
    res = db_session_sync.execute(
        text("SELECT * FROM chunks WHERE document_id = :doc_id ORDER BY sequence_id"),
        {"doc_id": doc_id}
    )
    chunks = [dict(r) for r in res.mappings().all()]
    # Introduction heading, intro text, Method heading, formula lead-in text,
    # math, figure, table — headings are now preserved as their own chunks and
    # no glued-on prose is dropped.
    assert len(chunks) == 7

    # Let's inspect the chunk structures
    types = [c["chunk_type"] for c in chunks]
    assert "heading" in types
    assert "math" in types
    assert "figure" in types
    assert "table" in types

    # Check heading path propagation
    intro_chunk = chunks[0]  # first chunk starting with # Introduction
    assert intro_chunk["heading_path"] == ["Introduction"]

    # 3. Verify chunk assets were linked
    assets = db_session_sync.execute(
        text("SELECT * FROM chunk_assets")
    )
    asset_rows = list(assets.mappings().all())
    assert len(asset_rows) == 1
    assert asset_rows[0]["file_path"] == f"{doc_id}/moved_fig1.png"
    assert asset_rows[0]["asset_type"] == "image"


@pytest.mark.parametrize(
    ("embedding_mode", "should_queue_vector_task"),
    [("skipped", True), ("embedded", False)],
)
def test_pdf_ingestion_queues_vector_only_work_when_chunk_embedding_is_skipped(
    monkeypatch, tmp_path, embedding_mode, should_queue_vector_task,
):
    from app.workers import tasks

    document_id, job_id = uuid4(), uuid4()
    filename = "paper.pdf"
    (tmp_path / filename).write_bytes(b"test PDF")

    class QueryResult:
        def scalar_one_or_none(self):
            return embedding_mode

    class Session:
        def execute(self, *_args, **_kwargs):
            return QueryResult()

    @contextmanager
    def fake_session():
        yield Session()

    vector_task = MagicMock()
    monkeypatch.setattr(tasks, "documents_dir", lambda: tmp_path)
    monkeypatch.setattr(tasks, "check_disk_headroom", lambda: None)
    monkeypatch.setattr(tasks, "sync_session", fake_session)
    monkeypatch.setattr(tasks, "run_pipeline_sync", MagicMock())
    monkeypatch.setattr(
        tasks, "embed_document_search_vector", vector_task, raising=False
    )

    ingestion_body = getattr(tasks.process_ingestion.run, "__wrapped__", None)
    assert callable(ingestion_body), "the ingestion task must expose its wrapped body"
    result = ingestion_body(
        tasks.process_ingestion, str(document_id), str(job_id), filename
    )

    assert result["status"] == "complete"
    if should_queue_vector_task:
        vector_task.delay.assert_called_once_with(str(document_id))
    else:
        vector_task.delay.assert_not_called()


def test_article_ingestion_queues_vector_only_work_when_embeddings_are_skipped(
    monkeypatch,
):
    from app.workers import tasks

    document_id, job_id = uuid4(), uuid4()

    class QueryResult:
        def scalar_one_or_none(self):
            return "skipped"

    class Session:
        def execute(self, *_args, **_kwargs):
            return QueryResult()

    @contextmanager
    def fake_session():
        yield Session()

    vector_task = MagicMock()
    monkeypatch.setattr(tasks.sync_engine, "dispose", lambda: None)
    monkeypatch.setattr(tasks, "sync_session", fake_session)
    monkeypatch.setattr(tasks, "run_article_pipeline_sync", MagicMock())
    monkeypatch.setattr(
        tasks, "embed_document_search_vector", vector_task, raising=False
    )

    result = tasks.process_article_ingestion.apply(
        args=(str(document_id), str(job_id), "https://example.test/article"),
        throw=True,
    ).get()

    assert result["status"] == "complete"
    vector_task.delay.assert_called_once_with(str(document_id))


def test_run_pipeline_failure_cleans_up(
    db_session_sync,
    tmp_path,
):
    # Setup document and job IDs
    doc_id = uuid4()
    job_id = uuid4()
    pdf_path = tmp_path / "test.pdf"
    pdf_path.write_text("fake pdf content")

    # Insert initial document and job
    db_session_sync.execute(
        text(
            "INSERT INTO documents (id, filename, original_filename, status) "
            "VALUES (:id, 'test.pdf', 'original.pdf', 'queued')"
        ),
        {"id": doc_id},
    )
    db_session_sync.execute(
        text(
            "INSERT INTO ingestion_jobs (id, document_id, status) "
            "VALUES (:id, :doc_id, 'queued')"
        ),
        {"id": job_id, "doc_id": doc_id},
    )
    db_session_sync.commit()

    with patch("app.extraction.pipeline_sync.extract_pdf_sync", return_value=(tmp_path, "mineru")), \
         patch("app.extraction.pipeline_sync.find_markdown_output", side_effect=Exception("Failed during parsing")):

        # Run pipeline - should raise exception
        with pytest.raises(Exception, match="Failed during parsing"):
            run_pipeline_sync(
                db_session_sync,
                document_id=doc_id,
                job_id=job_id,
                pdf_path=pdf_path,
            )

    # 1. Verify job and document statuses are failed
    res = db_session_sync.execute(
        text("SELECT status FROM documents WHERE id = :id"), {"id": doc_id}
    )
    assert res.scalar_one() == "failed"

    res = db_session_sync.execute(
        text("SELECT status, error_message FROM ingestion_jobs WHERE id = :id"), {"id": job_id}
    )
    job_row = res.mappings().one()
    assert job_row["status"] == "failed"
    # The raw exception still propagates (asserted via pytest.raises above), but
    # the message persisted for the user is sanitized to avoid leaking internals.
    assert "Processing failed during extraction or chunking" in job_row["error_message"]

    # 2. Verify no chunks or assets are left in database
    res = db_session_sync.execute(
        text("SELECT COUNT(*) AS count FROM chunks WHERE document_id = :doc_id"),
        {"doc_id": doc_id}
    )
    assert res.scalar_one() == 0

    assets = db_session_sync.execute(
        text("SELECT * FROM chunk_assets")
    )
    assert len(assets.all()) == 0


def test_run_pipeline_failure_after_commit_cleans_up(
    db_session_sync,
    tmp_path,
):
    # Setup document and job IDs
    doc_id = uuid4()
    job_id = uuid4()
    pdf_path = tmp_path / "test.pdf"
    pdf_path.write_text("fake pdf content")

    # Insert initial document and job
    db_session_sync.execute(
        text(
            "INSERT INTO documents (id, filename, original_filename, status) "
            "VALUES (:id, 'test.pdf', 'original.pdf', 'queued')"
        ),
        {"id": doc_id},
    )
    db_session_sync.execute(
        text(
            "INSERT INTO ingestion_jobs (id, document_id, status) "
            "VALUES (:id, :doc_id, 'queued')"
        ),
        {"id": job_id, "doc_id": doc_id},
    )
    db_session_sync.commit()

    # Configure mocks
    fake_extracted_dir = tmp_path / "extracted"
    fake_extracted_dir.mkdir()

    fake_md = fake_extracted_dir / "output.md"
    fake_md.write_text(
        "# Introduction\nThis is a test research paper.\n\n"
        "## Method\nHere is a formula:\n$$\nx = y + 1\n$$\n\n"
        "Here is a figure:\n![A diagram](images/fig1.png)\n\n"
        "And a table:\n| A | B |\n|---|---|\n| 1 | 2 |\n"
    )

    img_path = fake_extracted_dir / "images" / "fig1.png"
    img_path.parent.mkdir(parents=True, exist_ok=True)
    img_path.write_text("fake image data")

    with patch("app.extraction.pipeline_sync.extract_pdf_sync", return_value=(fake_extracted_dir, "mineru")), \
         patch("app.extraction.pipeline_sync.find_markdown_output", return_value=fake_md), \
         patch("app.extraction.pipeline_sync.find_images", return_value=[img_path]), \
         patch("app.extraction.pipeline_sync.move_asset_to_storage", side_effect=Exception("Storage error during asset moving")):

        # Run pipeline - should raise exception
        with pytest.raises(Exception, match="Storage error during asset moving"):
            run_pipeline_sync(
                db_session_sync,
                document_id=doc_id,
                job_id=job_id,
                pdf_path=pdf_path,
            )

    # 1. Verify job and document statuses are failed
    res = db_session_sync.execute(
        text("SELECT status FROM documents WHERE id = :id"), {"id": doc_id}
    )
    assert res.scalar_one() == "failed"

    res = db_session_sync.execute(
        text("SELECT status, error_message FROM ingestion_jobs WHERE id = :id"), {"id": job_id}
    )
    job_row = res.mappings().one()
    assert job_row["status"] == "failed"
    # Raw exception propagates (pytest.raises above); persisted message is sanitized.
    assert "Processing failed during extraction or chunking" in job_row["error_message"]

    # 2. Verify no chunks or assets are left in database
    res = db_session_sync.execute(
        text("SELECT COUNT(*) AS count FROM chunks WHERE document_id = :doc_id"),
        {"doc_id": doc_id}
    )
    assert res.scalar_one() == 0

    assets = db_session_sync.execute(
        text("SELECT * FROM chunk_assets")
    )
    assert len(assets.all()) == 0


def test_run_pipeline_book_still_runs_full_chain(
    db_session_sync,
    tmp_path,
):
    """A book must keep the embed → summarize chain even under the fast profile.

    The fast path exists because a paper can be read whole at question time.
    That is not true of a book, so doc_kind='book' is the one gate that pulls
    ingestion back onto the full pipeline — and the document must NOT be marked
    complete here, because downstream tasks are still to run.
    """
    doc_id = uuid4()
    job_id = uuid4()
    pdf_path = tmp_path / "book.pdf"
    pdf_path.write_text("fake pdf content")

    db_session_sync.execute(
        text(
            "INSERT INTO documents (id, filename, original_filename, status, doc_kind) "
            "VALUES (:id, 'book.pdf', 'book.pdf', 'queued', 'book')"
        ),
        {"id": doc_id},
    )
    db_session_sync.execute(
        text(
            "INSERT INTO ingestion_jobs (id, document_id, status) "
            "VALUES (:id, :doc_id, 'queued')"
        ),
        {"id": job_id, "doc_id": doc_id},
    )
    db_session_sync.commit()

    fake_extracted_dir = tmp_path / "extracted"
    fake_extracted_dir.mkdir()
    fake_md = fake_extracted_dir / "output.md"
    fake_md.write_text("# Chapter One\nSome prose in the first chapter.\n")

    with patch("app.extraction.pipeline_sync.extract_pdf_sync", return_value=(fake_extracted_dir, "mineru")), \
         patch("app.extraction.pipeline_sync.find_markdown_output", return_value=fake_md), \
         patch("app.extraction.pipeline_sync.find_images", return_value=[]), \
         patch("app.workers.tasks.embed_document.delay") as mock_embed_delay:

        run_pipeline_sync(
            db_session_sync,
            document_id=doc_id,
            job_id=job_id,
            pdf_path=pdf_path,
        )

        mock_embed_delay.assert_called_once_with(str(doc_id))

    res = db_session_sync.execute(
        text("SELECT status FROM documents WHERE id = :id"), {"id": doc_id}
    )
    assert res.scalar_one() == "processing"

    res = db_session_sync.execute(
        text("SELECT status FROM ingestion_jobs WHERE id = :id"), {"id": job_id}
    )
    assert res.scalar_one() == "embedding"


def test_a_downstream_task_that_finishes_at_once_is_not_undone(
    db_session_sync,
    tmp_path,
):
    """The next task can run before this one returns; nothing written after the hand-off may close the paper."""
    doc_id = uuid4()
    job_id = uuid4()
    pdf_path = tmp_path / "book.pdf"
    pdf_path.write_text("fake pdf content")

    db_session_sync.execute(
        text(
            "INSERT INTO documents (id, filename, original_filename, status, doc_kind) "
            "VALUES (:id, 'book.pdf', 'book.pdf', 'queued', 'book')"
        ),
        {"id": doc_id},
    )
    db_session_sync.execute(
        text(
            "INSERT INTO ingestion_jobs (id, document_id, status) "
            "VALUES (:id, :doc_id, 'queued')"
        ),
        {"id": job_id, "doc_id": doc_id},
    )
    db_session_sync.commit()

    fake_extracted_dir = tmp_path / "extracted"
    fake_extracted_dir.mkdir()
    fake_md = fake_extracted_dir / "output.md"
    fake_md.write_text("# Chapter One\nSome prose in the first chapter.\n")

    with patch("app.extraction.pipeline_sync.extract_pdf_sync", return_value=(fake_extracted_dir, "mineru")), \
         patch("app.extraction.pipeline_sync.find_markdown_output", return_value=fake_md), \
         patch("app.extraction.pipeline_sync.find_images", return_value=[]), \
         patch("app.workers.tasks.embed_document.delay") as mock_embed_delay:

        def next_task(_document_id):
            with sync_session() as other:
                _publish_if_waiting(other, doc_id)

        mock_embed_delay.side_effect = next_task

        run_pipeline_sync(
            db_session_sync,
            document_id=doc_id,
            job_id=job_id,
            pdf_path=pdf_path,
        )

        mock_embed_delay.assert_called_once_with(str(doc_id))

    res = db_session_sync.execute(
        text("SELECT status FROM documents WHERE id = :id"), {"id": doc_id}
    )
    assert res.scalar_one() == "complete"

    res = db_session_sync.execute(
        text("SELECT status FROM ingestion_jobs WHERE id = :id"), {"id": job_id}
    )
    assert res.scalar_one() == "complete"
