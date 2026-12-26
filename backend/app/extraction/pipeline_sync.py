"""Synchronous extraction pipeline: PDF -> MinerU -> structural chunks -> assets -> bulk db injection."""

import hashlib
import fcntl
import os
import tempfile
import json
from functools import wraps
import uuid
from pathlib import Path
from uuid import UUID
from typing import Callable, Optional

import re
import shutil

from sqlalchemy import event, text, Table, MetaData, Column, String, Integer, JSON, insert
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY, UUID as PG_UUID
from sqlalchemy.orm import Session

from app.core import tracing
from app.core.config import settings
from app.core.logging import get_logger
from app.core.paths import assets_dir, documents_dir, ensure_storage_dirs, extracted_dir, images_dir
from app.extraction.tracing_hooks import extractor_output
from app.extraction.mineru_client import (
    extract_pdf_sync,
    find_markdown_output,
    find_content_list,
    find_images,
    get_page_count,
    ExtractionAborted,
    MinerUError,
)
from app.extraction.chunker import (
    create_chunks_from_content_list,
    create_chunks_from_markdown,
    crop_code_blocks,
    clean_arabic_plain_text_chunks,
)
from app.extraction.assets import move_asset_to_storage
from app.extraction.glyph_repair import repair_chunks
from app.extraction.jobs import JobStatus
from app.extraction.vlm_client import extract_via_vlm
from app.extraction.arabic_classifier import (
    ArabicClassifierInputError,
    ArabicClassifierResponseInvalid,
    ArabicClassifierUnavailable,
    classify_document,
    inspect_text_layers,
)
from app.extraction.arabic_fallback import GemmaArabicFallback
from app.extraction.arabic_ocr import extract_arabic_document
from app.extraction.arabic_types import (
    ArabicClassifierUnavailableError,
    ArabicProcessingPaused,
    ArabicRoutingError,
    ArabicStyleConfirmationRequired,
    ClassificationDecision,
    DocumentRoute,
    HandwrittenArabicUnavailable,
    mineru_repairs_apply,
)
from app.extraction.deepseek_ocr import deepseek_first
from app.extraction.gemini_ocr_client import GeminiOcrClient

logger = get_logger(__name__)


def _sanitize_error_for_user(exc: Exception) -> str:
    """Turn ugly internal errors into a short, actionable message for the end user."""
    from app.api.errors import UploadAdmissionError
    from app.services.article_extraction import ArticleExtractionError
    if isinstance(exc, ArabicRoutingError):
        return exc.public_message
    if isinstance(exc, UploadAdmissionError):
        return exc.detail
    if isinstance(exc, ArticleExtractionError):
        # Already written to be shown directly — "couldn't fetch", "requires
        # a login", "too large" — not an internal detail to hide.
        return str(exc)

    msg = str(exc).lower()

    if "undefinedcolumn" in msg or "does not exist" in msg:
        return (
            "Database schema is out of date (missing column on chunks or documents table). "
            "Please restart the backend so the migrations can finish applying the latest columns."
        )
    if "too many" in msg or "parameter" in msg or "f405" in msg:
        return (
            "Extraction produced too many fragments for the database to handle in one go. "
            "This commonly happens with the PyMuPDF fallback on dense academic papers. "
            "Install MinerU (magic-pdf) for much better results, or try a different PDF."
        )
    if "magic-pdf" in msg or "mineru" in msg:
        return str(exc)  # already user-friendly from mineru_client
    return "Processing failed during extraction or chunking. Restart the backend and try again."


# Declare metadata and table models for bulk inserts
metadata = MetaData()

chunks_table = Table(
    "chunks",
    metadata,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column("document_id", PG_UUID(as_uuid=True)),
    Column("sequence_id", Integer),
    Column("parent_sequence_id", Integer),
    Column("chunk_type", String),
    Column("heading_path", PG_ARRAY(String)),
    Column("markdown", String),
    Column("plain_text", String),
    Column("page_start", Integer),
    Column("page_end", Integer),
    Column("bbox_json", JSON),
    Column("token_count", Integer),
    Column("table_json", JSON),   # Rich structured table data (headers + rows) for table chunks
)

chunk_assets_table = Table(
    "chunk_assets",
    metadata,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column("chunk_id", PG_UUID(as_uuid=True)),
    Column("asset_type", String),
    Column("file_path", String),
    Column("mime_type", String),
    Column("width", Integer),
    Column("height", Integer),
    Column("caption", String),
)


def update_job_status_sync(
    session: Session,
    job_id: UUID,
    status: str,
    error_message: Optional[str] = None,
    error_code: Optional[str] = None,
) -> None:
    """Update ingestion job status synchronously."""
    # progress_fraction only means something within the CURRENT status (e.g.
    # pages extracted / total while status='extracting') — clear it on every
    # transition so a stale fraction from the previous stage never leaks in.
    sets = ["status = :status", "progress_fraction = NULL", "progress_updated_at = clock_timestamp()"]
    params = {"id": job_id, "status": status}

    if status in ("extracting", "chunking", "embedding") and error_message is None:
        sets.append("started_at = COALESCE(started_at, NOW())")
    if status in ("complete", "failed"):
        sets.append("completed_at = NOW()")
    if error_message:
        sets.append("error_message = :error")
        params["error"] = error_message
    # Only a typed Arabic failure names the column; every other update is the
    # statement main issues, so it never depends on the Arabic migration.
    if error_code:
        sets.append("error_code = :error_code")
        params["error_code"] = error_code

    session.execute(
        text(f"UPDATE ingestion_jobs SET {', '.join(sets)} WHERE id = :id"),
        params,
    )


def update_job_progress_sync(session: Session, job_id: UUID, fraction: float) -> None:
    """Report real incremental progress within the current job status.

    Distinct from update_job_status_sync: this never touches status, only the
    fraction, so it's safe to call repeatedly mid-stage (e.g. once per
    extraction page-batch) without disturbing anything else.
    """
    session.execute(
        text("UPDATE ingestion_jobs SET progress_fraction = :f, progress_updated_at = clock_timestamp() WHERE id = :id"),
        {"id": job_id, "f": max(0.0, min(1.0, fraction))},
    )


def set_embedding_mode_sync(
    session: Session,
    document_id: UUID,
    mode: str,
    reason: str,
) -> None:
    """Record whether this document was embedded or skipped, and why.

    Stored once at ingestion and never recomputed: the mode is a fact about
    what was done, not a policy to be re-evaluated. That is what keeps a later
    change to PAPER_ONLY_MAX_TOKENS from silently reclassifying an existing
    library.
    """
    session.execute(
        text(
            "UPDATE documents SET embedding_mode = :mode, "
            "embedding_skip_reason = :reason, updated_at = NOW() WHERE id = :id"
        ),
        {"mode": mode, "reason": reason, "id": document_id},
    )


def _is_fast_ingest(session: Session, document_id: UUID) -> bool:
    """True when this document is DONE as soon as it is extracted and chunked.

    Two gates, both required:

    1. INGEST_PROFILE is "fast" (the default).
    2. The document is not a book. A book cannot be stuffed into a context
       window, so it still needs the embedding pass to be answerable; a paper
       is served at question time by app.chat.paper_agent instead.

    ⚠ Unlike _should_skip_embeddings this does NOT gate on token count. A
    survey too large to stuff is still readable immediately, and the agent's
    SEARCH/READ path covers it — there is nothing an embedding would buy that
    full-text search over the same chunks does not.
    """
    from app.core.config import settings

    if not settings.fast_ingest:
        return False

    row = session.execute(
        text("SELECT doc_kind FROM documents WHERE id = :id"),
        {"id": document_id},
    ).mappings().first()
    return not (row and row.get("doc_kind") == "book")


def _should_skip_embeddings(session: Session, document_id: UUID) -> tuple[bool, str]:
    """Decide whether the embedding pass can be skipped for this document.

    Gates, in order — every one of them must pass:

    1. The feature is on (PAPER_ONLY_MODE, default False).
    2. The document is not a book. ⚠ doc_kind is a *guard*, never the gate:
       it defaults to 'paper' (schema + upload fallback), so every document
       predating the book/paper chooser is already labelled 'paper'. Gating on
       it alone would sweep in the entire existing library.
    3. The measured token count fits the budget. This is the real test —
       "paper" is not a size, and a 90-page survey is a paper by every UI
       meaning while being far too large to stuff.

    Returns (skip, reason); the reason is stored for auditability either way.
    """
    from app.core.config import settings

    if not settings.paper_only_mode:
        return False, "feature_disabled"

    row = session.execute(
        text("SELECT doc_kind FROM documents WHERE id = :id"),
        {"id": document_id},
    ).mappings().first()
    if row and row.get("doc_kind") == "book":
        return False, "doc_kind=book"

    total = session.execute(
        text("SELECT COALESCE(SUM(token_count), 0) FROM chunks WHERE document_id = :id"),
        {"id": document_id},
    ).scalar_one()
    total = int(total or 0)

    if total == 0:
        # No chunks, or token_count never populated — cannot prove it fits, so
        # take the safe branch and embed.
        return False, "no_token_count"
    if total > settings.paper_only_max_tokens:
        return False, f"too_large({total}>{settings.paper_only_max_tokens})"
    return True, f"fits({total}<={settings.paper_only_max_tokens})"


def update_document_status_sync(
    session: Session,
    document_id: UUID,
    status: str,
    error_message: Optional[str] = None,
    page_count: Optional[int] = None,
) -> None:
    """Update document status synchronously."""
    sets = ["status = :status", "updated_at = NOW()"]
    params = {"id": document_id, "status": status}

    if error_message is not None:
        sets.append("error_message = :error_message")
        params["error_message"] = error_message
    if page_count is not None:
        sets.append("page_count = :page_count")
        params["page_count"] = page_count

    session.execute(
        text(f"UPDATE documents SET {', '.join(sets)} WHERE id = :id"),
        params,
    )


def clean_slate_sync(session: Session, document_id: UUID) -> None:
    """Delete existing summaries, chunks, assets, and embeddings before extraction."""
    logger.info(f"Cleaning slate for document {document_id}")
    # 1. Delete summaries before the chunks they reference.
    session.execute(
        text("DELETE FROM section_summaries WHERE document_id = :doc_id"),
        {"doc_id": document_id},
    )
    # 2. Delete associated embeddings
    session.execute(
        text("""
            DELETE FROM chunk_embeddings 
            WHERE chunk_id IN (SELECT id FROM chunks WHERE document_id = :doc_id)
        """),
        {"doc_id": document_id}
    )
    # 3. Delete associated assets
    session.execute(
        text("""
            DELETE FROM chunk_assets 
            WHERE chunk_id IN (SELECT id FROM chunks WHERE document_id = :doc_id)
        """),
        {"doc_id": document_id}
    )
    # 4. Delete chunks
    session.execute(
        text("DELETE FROM chunks WHERE document_id = :doc_id"),
        {"doc_id": document_id}
    )


@tracing.traced("extract", tracing.CHAIN, output=extractor_output)
def resolve_extractor(
    pdf_path: Path,
    output_dir: Path,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> tuple[Path, str]:
    """Route extraction by EXTRACTOR_PROVIDER; returns ``(output_dir, extractor_name)``.

    ``extractor_name`` is persisted to ``documents.extractor`` by the caller so
    the UI can label the document (e.g. "Processed by MinerU" vs "Processed by
    PyMuPDF (fallback)" vs "Processed by VLM").

    "mineru"/"pymupdf" (the default) keep the existing MinerU-client path — it
    already honors ALLOW_PYMUPDF_FALLBACK and reports which of the two it
    actually used. extract_pdf_sync derives its own output dir from a
    document_id string (``extracted_dir() / document_id``), so we recover that
    id from ``output_dir.name`` — the caller builds ``output_dir`` the same way.
    ``on_progress`` is forwarded to it (see its docstring) — real incremental
    progress during extraction, not available on any other path.

    "vlm" routes to the Qwen3-VL extractor instead, which takes the output dir
    directly; there is no fallback distinction there, so the extractor name is
    always "vlm". It has no progress callback — ``on_progress`` is unused here.
    """
    provider = (settings.extractor_provider or "mineru").lower()
    if provider == "vlm":
        return extract_via_vlm(pdf_path, output_dir), "vlm"
    return extract_pdf_sync(pdf_path, output_dir.name, on_progress=on_progress)


def _classification_from_user_confirmation(row) -> ClassificationDecision | None:
    """Rebuild a saved user-confirmed route without another classifier call."""
    if not row or row.get("classification_source") != "user_confirmed":
        return None

    language = str(row.get("detected_language") or "unknown").strip().lower()
    writing_style = str(row.get("detected_writing_style") or "unknown").strip().lower()
    if language == "english":
        route = DocumentRoute.ENGLISH
        direction = "ltr"
    elif language in {"arabic", "mixed"} and writing_style == "printed":
        route = DocumentRoute.ARABIC_PRINTED
        direction = "rtl"
    elif language in {"arabic", "mixed"} and writing_style == "handwritten":
        route = DocumentRoute.ARABIC_HANDWRITTEN
        direction = "rtl"
    else:
        language = language if language in {"arabic", "mixed", "unknown"} else "unknown"
        writing_style = (
            writing_style
            if writing_style in {"printed", "handwritten", "mixed", "unknown"}
            else "unknown"
        )
        route = DocumentRoute.ARABIC_STYLE_UNCERTAIN
        direction = "rtl" if language in {"arabic", "mixed"} else "auto"

    try:
        confidence = float(row.get("classification_confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    if not 0.0 <= confidence <= 1.0:
        confidence = 0.0

    return ClassificationDecision(
        route=route,
        language=language,
        writing_style=writing_style,
        text_direction=direction,
        confidence=confidence,
        # This is a human confirmation, not an inference from a model.
        classifier_model="",
    )


@tracing.traced("classify", tracing.CHAIN)
def _get_arabic_classification(
    session: Session, document_id: UUID, pdf_path: Path
) -> ClassificationDecision:
    row = session.execute(
        text(
            "SELECT detected_language, detected_writing_style, text_direction, "
            "classifier_model, classification_confidence, classification_source "
            "FROM documents WHERE id = :id"
        ),
        {"id": document_id},
    ).mappings().first()
    confirmed = _classification_from_user_confirmation(row)
    # SELECT opens a transaction. Release the connection before local vision
    # inference, which can take many seconds or fail while Ollama is down.
    session.commit()
    if confirmed is not None:
        return confirmed
    try:
        return classify_document(pdf_path)
    except (
        ArabicClassifierUnavailable,
        ArabicClassifierResponseInvalid,
        ArabicClassifierInputError,
    ) as exc:
        # A readable English text layer remains authoritative even when the
        # local vision classifier fails. Do not log the exception text: model
        # responses may contain document content.
        try:
            evidence = inspect_text_layers(pdf_path)
        except ArabicClassifierInputError:
            evidence = None
        if evidence is not None and evidence.is_english_without_vision:
            logger.warning("Local document classifier failed; using clear English text layer (%s)", type(exc).__name__)
            return ClassificationDecision(
                route=DocumentRoute.ENGLISH,
                language="english",
                writing_style="unknown",
                text_direction="ltr",
                confidence=1.0,
                classifier_model="text_layer",
            )
        logger.warning("Local document classifier failed for a document requiring vision (%s)", type(exc).__name__)
        raise ArabicClassifierUnavailableError() from exc


def _persist_arabic_classification(
    session: Session,
    document_id: UUID,
    classification: ClassificationDecision,
) -> None:
    row = session.execute(
        text("SELECT classification_source FROM documents WHERE id = :id"),
        {"id": document_id},
    ).mappings().first()
    source = "user_confirmed" if row and row.get("classification_source") == "user_confirmed" else "automatic"
    session.execute(
        text(
            "UPDATE documents SET detected_language = :language, "
            "detected_writing_style = :writing_style, text_direction = :direction, "
            "classifier_model = :classifier_model, "
            "classification_confidence = :confidence, classification_source = :source, "
            "updated_at = NOW() WHERE id = :id"
        ),
        {
            "language": classification.language,
            "writing_style": classification.writing_style,
            "direction": classification.text_direction,
            "classifier_model": classification.classifier_model or None,
            "confidence": None if source == "user_confirmed" else classification.confidence,
            "source": source,
            "id": document_id,
        },
    )
    session.commit()


class PdfTooLong(ValueError):
    def __init__(self, pages: int, limit: int):
        self.public_message = f"This PDF has {pages:,} pages. The most that can be read is {limit:,} pages."
        super().__init__(f"PDF too large: {pages} pages (limit {limit})")


class PdfUnreadable(ValueError):
    public_message = "This PDF could not be opened. Try a repaired or re-saved copy."

    def __init__(self):
        super().__init__("unsupported file: the PDF's pages could not be counted")


def check_page_count(pdf_path: Path) -> None:
    """Stop a PDF with an absurd number of tiny pages before anything works through them one by one. A file whose
    pages cannot be counted is stopped too, or the limit could be passed by breaking the count."""
    pages = get_page_count(pdf_path)
    if pages is None:
        raise PdfUnreadable()
    if pages > settings.max_pdf_pages:
        raise PdfTooLong(pages, settings.max_pdf_pages)


class DocumentDeleted(ExtractionAborted):
    """The document row vanished mid-pipeline: the reader deleted the paper.
    DELETE /{paper_id} removed the rows (the job too, by cascade) and what
    was on disk at that moment; the task's one remaining duty is to stop and
    leave nothing behind. Subclasses ExtractionAborted so it can cut an
    extraction short between page-batches."""


def _assert_document_exists(session: Session, document_id: UUID) -> None:
    row = session.execute(text("SELECT 1 FROM documents WHERE id = :id"), {"id": document_id}).first()
    if row is None:
        raise DocumentDeleted(str(document_id))


@tracing.traced("ingest.pdf", tracing.CHAIN, attributes=lambda session, **kw: {"document.id": str(kw.get("document_id")), "job.id": str(kw.get("job_id"))})
def run_pipeline_sync(
    session: Session,
    *,
    document_id: UUID,
    job_id: UUID,
    pdf_path: Path,
) -> None:
    """Full extraction pipeline executed synchronously within a single transaction wrapper."""
    try:
        # Deleted while it sat in the queue: nothing to do at all.
        _assert_document_exists(session, document_id)

        # Step 1: Extract with the configured extractor (EXTRACTOR_PROVIDER)
        update_job_status_sync(session, job_id, JobStatus.EXTRACTING)
        session.commit()
        check_page_count(pdf_path)

        def _report_extraction_progress(pages_done: int, total_pages: Optional[int]) -> None:
            # Once per page-batch (~40 s): a paper deleted mid-extraction
            # stops here instead of running to the end for nobody.
            _assert_document_exists(session, document_id)
            if not total_pages:
                return
            update_job_progress_sync(session, job_id, pages_done / total_pages)
            session.commit()

        output_dir = extracted_dir() / str(document_id)
        classification = None
        provider_summary = None
        if settings.arabic_ocr_enabled or settings.arabic_processing_paused:
            classification = _get_arabic_classification(session, document_id, pdf_path)
            _persist_arabic_classification(session, document_id, classification)

            if settings.arabic_processing_paused and classification.language in {"arabic", "mixed"}:
                raise ArabicProcessingPaused(ArabicProcessingPaused.public_message)

            if classification.route == DocumentRoute.ENGLISH:
                output_dir, extractor = resolve_extractor(
                    pdf_path, output_dir, on_progress=_report_extraction_progress
                )
            elif classification.route == DocumentRoute.ARABIC_PRINTED:
                if (
                    classification.language not in {"arabic", "mixed"}
                    or classification.writing_style != "printed"
                ):
                    raise ArabicStyleConfirmationRequired()
                extraction = extract_arabic_document(
                    pdf_path=pdf_path,
                    output_dir=output_dir,
                    classification=classification,
                    gemini_client=deepseek_first(GeminiOcrClient(writing_style="printed")),
                    gemma_client=GemmaArabicFallback(),
                    settings=settings,
                    progress_callback=_report_extraction_progress,
                )
                output_dir = extraction.output_dir
                extractor = extraction.extractor
                provider_summary = extraction.provider_summary
            elif classification.route == DocumentRoute.ARABIC_HANDWRITTEN:
                if not settings.arabic_handwritten_ocr_enabled:
                    raise HandwrittenArabicUnavailable()
                if (
                    classification.language not in {"arabic", "mixed"}
                    or classification.writing_style != "handwritten"
                ):
                    raise ArabicStyleConfirmationRequired()
                extraction = extract_arabic_document(
                    pdf_path=pdf_path,
                    output_dir=output_dir,
                    classification=classification,
                    gemini_client=deepseek_first(GeminiOcrClient(writing_style="handwritten")),
                    gemma_client=GemmaArabicFallback(),
                    settings=settings,
                    progress_callback=_report_extraction_progress,
                )
                output_dir = extraction.output_dir
                extractor = extraction.extractor
                provider_summary = extraction.provider_summary
            else:
                raise ArabicStyleConfirmationRequired()
        else:
            # Keep the existing English/MinerU/VLM behavior byte-for-byte on
            # the default, feature-disabled path.
            output_dir, extractor = resolve_extractor(
                pdf_path, output_dir, on_progress=_report_extraction_progress
            )
        # Persist which extractor produced the artifacts so the UI can label
        # the document (e.g. "Processed by MinerU" vs "Processed by PyMuPDF (fallback)").
        try:
            session.execute(
                text("UPDATE documents SET extractor = :ex WHERE id = :id"),
                {"ex": extractor, "id": document_id},
            )
            if provider_summary is not None:
                session.execute(
                    text(
                        "UPDATE documents SET ocr_provider_summary = "
                        "CAST(:summary AS JSONB) WHERE id = :id"
                    ),
                    {
                        "summary": json.dumps(provider_summary, ensure_ascii=True),
                        "id": document_id,
                    },
                )
            session.commit()
        except Exception as e:
            logger.warning(f"Could not persist extractor='{extractor}' for {document_id}: {e}")

        # Step 2: Parse into structural chunks (prefer content_list.json for page numbers + types)
        update_job_status_sync(session, job_id, JobStatus.CHUNKING)
        session.commit()

        content_list = find_content_list(output_dir)
        if content_list is not None:
            chunks = create_chunks_from_content_list(content_list)
            logger.info(f"[sync] Chunked from content_list.json: {len(chunks)} chunks")
        else:
            md_file = find_markdown_output(output_dir)
            if not md_file:
                raise MinerUError("MinerU extraction produced no markdown output")
            markdown_content = md_file.read_text(encoding="utf-8")
            chunks = create_chunks_from_markdown(markdown_content)
            logger.info(f"[sync] Chunked from markdown fallback: {len(chunks)} chunks")

        if not chunks:
            raise MinerUError("No structural chunks extracted from document")

        # Step 2b: Undo MinerU's mangling of inline math variables. It writes
        # U+FFFD wherever the paper used a Mathematical Alphanumeric Symbol
        # (𝑛, 𝑚, 𝑇 …); the PDF still knows, so we read it back.
        # See app/extraction/glyph_repair.py.
        if mineru_repairs_apply(extractor):
            try:
                repair_chunks(chunks, pdf_path)
            except Exception:
                logger.exception("[glyph-repair] failed (non-fatal, chunks kept as-is)")

        # Step 2b': headings — MinerU flattens levels and marks a few things
        # that are not headings; the PDF's own outline is the ground truth
        # when there is one. See app/extraction/heading_repair.py. Runs on
        # re-chunk too, so an existing book is repaired without MinerU.
        # Arabic OCR output keeps the headings the model wrote (spec §2.8).
        if mineru_repairs_apply(extractor):
            try:
                from app.extraction.heading_repair import repair_headings
                from app.services.book_outline import read_pdf_outline
                report = repair_headings(chunks, read_pdf_outline(pdf_path))
                logger.info(f"[heading-repair] {document_id}: {report.as_dict()}")
            except Exception:
                logger.exception("[heading-repair] failed (non-fatal, chunks kept as-is)")

        # Step 2c: A literal code/schema listing's exact whitespace and layout
        # is part of what it is showing, and MinerU never crops one the way
        # it does a table or figure — code_body is OCR text alone. Generate
        # the crop from the PDF while it is still open, before Step 3 scans
        # output_dir for images to register (crop_code_blocks writes into
        # that same tree, so it must run first). Only meaningful for the
        # content_list.json path — see crop_code_blocks's docstring.
        if content_list is not None:
            try:
                crop_code_blocks(chunks, pdf_path, content_list.parent / "images")
            except Exception:
                logger.exception("[code-crop] failed (non-fatal, chunks kept as-is)")

        # Step 3: Handle physical image assets
        images = find_images(output_dir)
        asset_map = {}
        if images:
            for img_path in images:
                meta = move_asset_to_storage(img_path, document_id=str(document_id))
                asset_map[meta["original_name"]] = meta["file_path"]

        page_count = get_page_count(pdf_path)

        # A pasted arXiv link arrives as "1512.03385.pdf"; the library would
        # show that until someone renamed it. MinerU's first heading is the
        # paper's title nearly every time — use it, but only when the
        # filename is an identifier and no title has been set (a title the
        # resolver or the reader already gave the row wins).
        try:
            row = session.execute(
                text("SELECT title, original_filename FROM documents WHERE id = :id"), {"id": document_id}
            ).mappings().first()
            if row and not (row.get("title") or "").strip():
                inferred = infer_pdf_title(chunks, row.get("original_filename") or "")
                if inferred:
                    session.execute(
                        text("UPDATE documents SET title = :t WHERE id = :id AND title IS NULL"),
                        {"t": inferred, "id": document_id},
                    )
                    logger.info(f"[pipeline] titled {document_id} from its first heading: {inferred!r}")
        except Exception:
            logger.exception("[pipeline] title inference failed (non-fatal)")

        # Last look before writing rows for a paper that may be gone.
        _assert_document_exists(session, document_id)
        if (
            classification is not None
            and classification.route == DocumentRoute.ARABIC_PRINTED
        ):
            clean_arabic_plain_text_chunks(chunks)
        _finish_ingestion(
            session,
            document_id=document_id,
            job_id=job_id,
            chunks=chunks,
            asset_map=asset_map,
            page_count=page_count,
        )

    except ArabicProcessingPaused as exc:
        update_job_status_sync(
            session, job_id, JobStatus.FAILED,
            error_code=exc.error_code, error_message=exc.public_message,
        )
        update_document_status_sync(session, document_id, "failed", error_message=exc.public_message)
        session.commit()
        raise
    except DocumentDeleted:
        # Nothing to mark failed — the rows are gone. Remove what this run
        # produced after the delete endpoint did its own cleanup.
        session.rollback()
        for leftover in (extracted_dir() / str(document_id), images_dir() / str(document_id)):
            shutil.rmtree(leftover, ignore_errors=True)
        logger.info(f"[pipeline] {document_id} was deleted mid-ingestion — stopped and removed its output")
        return
    except Exception as e:
        _handle_ingestion_failure(session, document_id, job_id, e)
        raise e


_ARABIC_SCRIPT_RANGES = (
    (0x0600, 0x06FF),
    (0x0750, 0x077F),
    (0x08A0, 0x08FF),
    (0xFB50, 0xFDFF),
    (0xFE70, 0xFEFF),
)


def _mark_rtl_if_arabic(session: Session, document_id: UUID, texts: list[str]) -> None:
    """Flip a document's reading direction to RTL when its extracted text is
    predominantly Arabic-script.

    With the Arabic OCR route switched off (see arabic_classifier.py /
    arabic_ocr.py), `documents.text_direction` stays NULL for every
    document — including one that legitimately is Arabic prose extracted
    through the ordinary, non-Arabic-aware path — and the reader defaults
    to left-to-right. This is a cheap, extraction-path-agnostic backstop:
    it looks only at the plain text every pipeline already produces, not at
    which route produced it, and it never overwrites a direction someone
    (or the Arabic route) already set.
    """
    total_letters = 0
    arabic_letters = 0
    for t in texts:
        if not t:
            continue
        for ch in t:
            if not ch.isalpha():
                continue
            total_letters += 1
            cp = ord(ch)
            if any(lo <= cp <= hi for lo, hi in _ARABIC_SCRIPT_RANGES):
                arabic_letters += 1

    if total_letters < 50 or (arabic_letters / total_letters) < 0.30:
        return

    session.execute(
        text("UPDATE documents SET text_direction = 'rtl' WHERE id = :id AND text_direction IS NULL"),
        {"id": document_id},
    )


@tracing.traced("persist", tracing.CHAIN, input=lambda session, **kw: {k: kw.get(k) for k in ("document_id", "job_id", "page_count")} | {"chunks": len(kw.get("chunks") or []), "assets": len(kw.get("asset_map") or {})})
def _finish_ingestion(
    session: Session,
    *,
    document_id: UUID,
    job_id: UUID,
    chunks: list[dict],
    asset_map: dict,
    page_count: Optional[int],
) -> None:
    """Persist chunks/assets and dispatch whatever comes next (embeddings,
    summaries, or neither) — the tail run_pipeline_sync (PDF) and
    run_article_pipeline_sync (a web article) share.

    ``asset_map`` is ``{basename: where the bytes live}`` — a local
    images_dir()-relative path for the PDF pipeline, a full external URL for
    an imported article (see article_extraction.py and
    repositories/assets.py's resolve_asset_url, the one place that
    distinction is resolved into a servable URL).

    Not wrapped in its own try/except: callers wrap their whole body
    (extraction + this) in one, via _handle_ingestion_failure, so a failure
    anywhere rolls back and marks failed the same way regardless of which
    pipeline it came from.
    """
    # Step 4: Clean slate and bulk insert chunks + assets inside a single atomic transaction
    clean_slate_sync(session, document_id)

    # Prepare bulk records
    chunk_payloads = []
    asset_payloads = []

    for chunk in chunks:
        chunk_id = uuid.uuid4()
        chunk_payloads.append({
            "id": chunk_id,                     # native UUID for asyncpg + correct PG_UUID column
            "document_id": document_id,         # already UUID
            "sequence_id": chunk["sequence_id"],
            "parent_sequence_id": chunk.get("parent_sequence_id"),
            "chunk_type": chunk["chunk_type"],
            "heading_path": chunk.get("heading_path"),
            "markdown": chunk["markdown"],
            "plain_text": chunk["plain_text"],
            "page_start": chunk.get("page_start"),
            "page_end": chunk.get("page_end"),
            "bbox_json": chunk.get("bbox_json"),
            "token_count": chunk["token_count"],
            "table_json": chunk.get("table_json"),
        })

        # Match and link assets to this chunk
        for img_ref in chunk.get("image_refs", []):
            if img_ref in asset_map:
                asset_payloads.append({
                    "id": uuid.uuid4(),          # native UUID
                    "chunk_id": chunk_id,        # native UUID
                    "asset_type": "image",
                    "file_path": asset_map[img_ref],
                    "mime_type": "image/png",
                    "width": None,
                    "height": None,
                    "caption": None,
                })

    # Insert in batches to avoid "too many parameters" errors on papers that
    # produce hundreds/thousands of chunks (especially with PyMuPDF fallback).
    def _batched_insert(rows: list[dict], tbl: Table, bsize: int = 80):
        for i in range(0, len(rows), bsize):
            batch = rows[i : i + bsize]
            if batch:
                session.execute(insert(tbl).values(batch))

    _batched_insert(chunk_payloads, chunks_table)
    if asset_payloads:
        _batched_insert(asset_payloads, chunk_assets_table)

    # Commit the transaction atomically
    session.commit()
    logger.info(f"Synchronously persisted {len(chunks)} chunks and {len(asset_payloads)} assets for document {document_id}")

    # Best-effort direction flip — see _mark_rtl_if_arabic's docstring for why
    # this is needed even with the Arabic OCR route off. Shared by both PDF
    # (run_pipeline_sync) and article (run_article_pipeline_sync) ingestion,
    # since both funnel through this one persistence tail.
    _mark_rtl_if_arabic(session, document_id, [c.get("plain_text") or "" for c in chunks])
    session.commit()

    # Step 5a: Fast profile — extraction is the document pipeline. Mark the
    # document complete right here, then optionally build the small,
    # retrieval-only figure index in the background.
    #
    # ⚠ This is the ONE place other than generate_section_summaries that
    # sets status='complete'. That is deliberate and safe precisely because
    # nothing required for document readiness is dispatched afterwards. The
    # optional figure-only task does not change readiness; it only adds private
    # descriptions and figure vectors later.
    if _is_fast_ingest(session, document_id):
        set_embedding_mode_sync(
            session, document_id, "skipped", "fast_ingest"
        )
        update_document_status_sync(
            session, document_id, "complete", page_count=page_count
        )
        update_job_status_sync(session, job_id, JobStatus.COMPLETE)
        session.commit()
        if settings.generate_figure_descriptions:
            try:
                from app.workers.tasks import generate_figure_descriptions
                generate_figure_descriptions.delay(str(document_id))  # type: ignore[attr-defined]
            except Exception:
                # The paper remains usable without the optional retrieval index.
                logger.exception(
                    f"[fast-ingest] Failed to dispatch figure description task for {document_id}"
                )
        logger.info(
            f"[fast-ingest] Document {document_id} complete after extraction: "
            f"{len(chunks)} chunks, {len(asset_payloads)} assets, {page_count} pages "
            "— whole-document embeddings skipped; figure descriptions/index dispatched"
        )
        return

    # Step 5b: Full profile — decide whether this document needs embeddings,
    # then dispatch the right downstream task.
    #
    # ⚠ The dispatcher is conditional; the CHAIN IS NOT. Completion is only
    # ever set by generate_section_summaries (see workers/tasks.py), which
    # is normally reached via embed_document. If the skip path simply
    # dropped embed_document, nothing would ever mark the document
    # complete — it would sit at 'processing' forever with the frontend
    # overlay spinning and no error. So the skip path dispatches
    # generate_section_summaries directly, re-attaching the chain.
    skip, reason = _should_skip_embeddings(session, document_id)
    set_embedding_mode_sync(
        session, document_id, "skipped" if skip else "embedded", reason
    )
    session.commit()

    if skip:
        logger.info(
            f"[paper-only] Skipping embeddings for document {document_id} ({reason}); "
            "dispatching summaries directly"
        )
        update_job_status_sync(session, job_id, JobStatus.SUMMARIZING)
        session.commit()
        from app.workers.tasks import generate_section_summaries
        generate_section_summaries.delay(str(document_id))  # type: ignore[attr-defined]
    else:
        update_job_status_sync(session, job_id, JobStatus.EMBEDDING)
        session.commit()
        from app.workers.tasks import embed_document
        embed_document.delay(str(document_id))  # type: ignore[attr-defined]

    # Step 6: Record page count, but DO NOT mark complete yet.
    #
    # Embeddings, section summaries, and figure descriptions all run in
    # downstream Celery tasks (embed_document → generate_section_summaries).
    # The document only becomes "complete" when that final task finishes.
    # Marking it complete here was the bug that made the UI report "done"
    # while the worker was still embedding and describing figures.
    update_document_status_sync(session, document_id, "processing", page_count=page_count)
    session.commit()

    logger.info(
        f"Pipeline sync extraction+chunking done for document {document_id}: "
        f"{len(chunks)} chunks, {page_count} pages — embedding/summarizing continues"
    )


def _handle_ingestion_failure(session: Session, document_id: UUID, job_id: UUID, exc: Exception) -> None:
    """Roll back, clean up any partial chunks, and mark the document/job
    failed with a message safe to show the reader. Shared by every pipeline
    (PDF and article) so a failure looks and behaves identically regardless
    of which one it came from.
    """
    session.rollback()
    # Ensure we delete any dirty/partial chunks for this document in a new rollback cleanup block
    try:
        clean_slate_sync(session, document_id)
        session.commit()
    except Exception as clean_err:
        logger.error(f"Failed to cleanup database after failure: {clean_err}")

    # Never leak raw SQLAlchemy / DB parameter dumps to the user.
    safe_error = _sanitize_error_for_user(exc)
    try:
        update_job_status_sync(
            session,
            job_id,
            JobStatus.FAILED,
            error_message=safe_error,
            error_code=exc.error_code if isinstance(exc, ArabicRoutingError) else None,
        )
        update_document_status_sync(session, document_id, "failed", error_message=safe_error)
        session.commit()
    except Exception as status_err:
        logger.error(f"Failed to record failure status: {status_err}")

    logger.exception(f"Pipeline sync error for {document_id}: {exc}")


# Filenames that identify a paper to a filesystem and to nobody else: an
# arXiv id (with or without a version), a DOI-ish or all-digit name, a hex
# blob. For these, the first heading MinerU found is a better name.
_IDENTIFIER_NAME_RE = re.compile(
    r"^(?:\d{4}\.\d{4,5}(?:v\d+)?|[a-z\-]+/\d{7}(?:v\d+)?|[0-9a-f]{16,}|[\d._\-]+|10\.\d{4,}[^\s]*)$",
    re.IGNORECASE,
)
# Headings that are section names, never a paper's title.
_SECTION_WORDS = {
    "abstract", "introduction", "contents", "table of contents", "references", "acknowledgements",
    "acknowledgments", "appendix", "keywords", "index", "preface", "summary", "overview",
    "الملخص", "ملخص", "المقدمة", "مقدمة", "الخلاصة", "الخاتمة", "المراجع", "الفهرس", "المحتويات",
}


def looks_like_identifier_name(original_filename: str) -> bool:
    stem = re.sub(r"\.pdf$", "", (original_filename or "").strip(), flags=re.IGNORECASE)
    return bool(stem) and bool(_IDENTIFIER_NAME_RE.match(stem))


def infer_pdf_title(chunks: list[dict], original_filename: str) -> Optional[str]:
    """A display title for a PDF whose filename says nothing — "1512.03385.pdf"
    from a pasted arXiv link, "2506.23115v2.pdf" from a download — taken from
    the first level-1 heading MinerU extracted, when that heading reads like
    a title rather than a section name. None when the filename is already a
    name (the reader's own "Attention Is All You Need.pdf" stays as it is)
    or nothing title-shaped was found; the caller leaves the title NULL then
    and the UI falls back to the filename as before.
    """
    if not looks_like_identifier_name(original_filename):
        return None
    for chunk in chunks[:12]:
        if chunk.get("chunk_type") != "heading":
            continue
        md = (chunk.get("markdown") or "").strip()
        if not md.startswith("# "):        # level 1 only
            continue
        text_ = " ".join((chunk.get("plain_text") or md.lstrip("# ")).split()).strip(" .:")
        if not 4 <= len(text_) <= 200:
            continue
        if text_.lower() in _SECTION_WORDS or re.match(r"^\d+(\.\d+)*\s", text_):
            continue
        return text_
    return None


def _pdf_name_from_url(url: str) -> str:
    """A human-readable original_filename for a PDF that arrived as a link.

    The last path segment is what a person would call the file
    ("1706.03762.pdf"); a URL with nothing useful there falls back to the
    host so the library never shows a blank row.
    """
    from urllib.parse import urlparse

    parsed = urlparse(url)
    name = (parsed.path.rsplit("/", 1)[-1] or "").strip()
    if not name:
        name = parsed.netloc or "document"
    if not name.lower().endswith(".pdf"):
        name = f"{name}.pdf"
    return name[:500]


def _adopt_pdf_from_url(
    session: Session, *, document_id: UUID, url: str, pdf: bytes, kind: Optional[str] = None,
) -> None:
    """Turn the placeholder article row into a real PDF document on disk.

    /import-url creates every row as doc_kind='article' with a .html
    placeholder filename, because what a link points at isn't known until it
    is fetched. Once it turns out to be a PDF, the row has to become what
    /upload would have created: the bytes in documents_dir() under the
    canonical name, a raw copy in assets_dir() so /raw and the PDF viewer
    work, and a doc_kind the reader treats as a real document rather than an
    article.

    ``kind`` is "book" or "paper" when the link was pasted through that
    picker, and None for the generic "Article by URL" one — which keeps its
    pre-existing behavior by defaulting to "paper" here, exactly as before
    this parameter existed.
    """
    # Stage without holding filesystem/row locks. A stalled source may lose
    # its connection while writing; it must recheck ownership before publish.
    ensure_storage_dirs()
    fd, temporary = tempfile.mkstemp(prefix=".url-pdf-", dir=documents_dir())
    os.close(fd)
    staged = Path(temporary)
    try:
        staged.write_bytes(pdf)
        with staged.open("rb") as stored:
            os.fsync(stored.fileno())
        # This lock survives DB connection loss until publication has stopped.
        # A successor cannot commit adoption while a stale source is replacing
        # legacy residue. Keep the stable lock inode; never unlink it.
        with (documents_dir() / f".url-pdf-{document_id}.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            _commit_url_pdf(session, document_id=document_id, url=url, staged=staged, pdf=pdf, kind=kind)
    finally:
        staged.unlink(missing_ok=True)


def _reserve_url_pdf_storage(session, document_id, size):
    """A link is added before its size is known. Count the real bytes against the reader's storage before they are
    published, and commit at once so that no upload waits on the storage lock while the file is being written."""
    from celery.exceptions import Ignore
    from app.services.documents import STORAGE_LOCK_SQL, STORAGE_USED_SQL, check_storage_room

    if not settings.user_storage_max_mb:
        return
    # The row, not its user_id, says whether it still exists: old rows may have no owner.
    row = session.execute(text("SELECT user_id FROM documents WHERE id=:id"), {"id": document_id}).first()
    if row is None:
        raise Ignore("document was removed during the import")
    user_id = row.user_id
    session.execute(STORAGE_LOCK_SQL, {"key": f"storage:{user_id}"})
    used = session.execute(text(STORAGE_USED_SQL + " AND id != :id"), {"user": user_id, "id": document_id}).scalar()
    check_storage_room(used, size)
    session.execute(text("UPDATE documents SET file_size_bytes=:size WHERE id=:id"), {"size": size, "id": document_id})
    session.commit()
    if session.execute(text("SELECT id FROM documents WHERE id=:id FOR UPDATE"), {"id": document_id}).first() is None:
        raise Ignore("document was removed during the import")


def _commit_url_pdf(session, *, document_id, url, staged, pdf, kind):
    from celery.exceptions import Ignore
    from app.services import original_pdfs

    # Concurrent source deliveries may both finish their fetch before the
    # first adoption commits. Serialize the row transition and check again.
    existing = session.execute(
        text("SELECT filename, doc_kind FROM documents WHERE id=:id FOR UPDATE"),
        {"id": document_id},
    ).mappings().first()
    if existing is None:
        raise Ignore("document was removed during the import")
    if (existing["doc_kind"] in ("book", "paper") and existing["filename"] == f"{document_id}.pdf"
            and ((documents_dir() / existing["filename"]).is_file() or original_pdfs.remote_exists(document_id))):
        session.commit()
        return

    _reserve_url_pdf_storage(session, document_id, len(pdf))

    # documents_dir() name is derived from the id (not a fresh uuid) so the
    # path stays reconstructible from the row alone, the way assets_dir()
    # already keys the raw copy by document id.
    # An article row has never committed adoption. Old direct writers could
    # leave either file truncated; replace both with the complete fetched
    # bytes. The filesystem lock fences publication even if the DB lock dies.
    if original_pdfs.enabled():
        original_pdfs.store(document_id, staged)
    else:
        os.replace(staged, documents_dir() / f"{document_id}.pdf")
    if not original_pdfs.enabled() and assets_dir() != documents_dir():
        fd, temporary = tempfile.mkstemp(prefix=".url-pdf-", dir=assets_dir())
        os.close(fd)
        raw = Path(temporary)
        try:
            raw.write_bytes(pdf)
            with raw.open("rb") as stored:
                os.fsync(stored.fileno())
            os.replace(raw, assets_dir() / f"{document_id}.pdf")
        finally:
            raw.unlink(missing_ok=True)

    # Clamped, not just defaulted. Every other doc_kind write is filtered
    # through a whitelist (repositories/documents.py's create_document, and
    # /upload's own `kind if kind in (...)`), but this one is raw SQL with
    # nothing downstream to catch a bad value — and a row labelled 'article'
    # holding a real PDF on disk would read as a hotlinked web article to the
    # reader, RawFilesPanel, and paper_agent alike. The Pydantic Literal at
    # the HTTP boundary is otherwise the only guard, and the Celery task this
    # arrives through annotates it as a bare `str | None`. Not
    # VALID_DOC_KINDS: that admits 'article', which is exactly the value this
    # branch exists to move the row away from.
    resolved_kind = kind if kind in ("book", "paper") else "paper"
    updated = session.execute(
        text(
            "UPDATE documents SET doc_kind = :kind, filename = :fn, "
            "original_filename = :orig, file_size_bytes = :size WHERE id = :id"
        ),
        {
            "kind": resolved_kind,
            "fn": f"{document_id}.pdf",
            "orig": _pdf_name_from_url(url),
            "size": len(pdf),
            "id": document_id,
        },
    )
    if not updated.rowcount:
        original_pdfs.delete(document_id)
        for folder in (documents_dir(), assets_dir()):
            (folder / f"{document_id}.pdf").unlink(missing_ok=True)
        raise Ignore("document was removed during the import")
    session.commit()
    logger.info(
        "[sync] %s is a PDF (%d bytes) — routed to the PDF pipeline as doc_kind=%r",
        url, len(pdf), resolved_kind,
    )


def _publish_adopted_pdf(document_id: UUID, job_id: UUID, filename: str) -> None:
    """An ambiguous publish must retain the article's late-ack delivery.

    Adoption is durable. A repeated publication is safe at the consumer and
    must not mark a job failed while its first heavy delivery is extracting.
    """
    from celery.exceptions import Reject
    from app.workers.tasks import process_ingestion

    try:
        process_ingestion.apply_async(
            args=[str(document_id), str(job_id), filename], queue="ingest",
        )
    except Exception as exc:
        raise Reject(str(exc), requeue=True) from exc


def _serialized_url_import(function):
    """Pin article writes to the session that owns the advisory lock.

    Commits retain a session lock. A dead connection cannot silently reconnect
    and write as a stale source: every SQL statement verifies lock ownership on
    that same physical connection, including failure cleanup after rollback.
    """
    @wraps(function)
    def run(session, *, document_id, **kwargs):
        from celery.exceptions import Reject
        key = int.from_bytes(hashlib.sha256(f"article:{document_id}".encode()).digest()[:8], "big", signed=True)
        connection = None
        check = None
        try:
            session.commit()
            try:
                connection = session.get_bind().connect()
                connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": key})
                connection.commit()
            except Exception as exc:
                raise Reject(f"article ownership failed: {exc}", requeue=True) from exc

            def check(conn, *unused):
                try:
                    owned = conn.exec_driver_sql(
                        "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype='advisory' "
                        "AND pid=pg_backend_pid() AND classid=%s AND objid=%s AND granted)",
                        ((key >> 32) & 0xffffffff, key & 0xffffffff),
                    ).scalar_one()
                    if not owned:
                        raise RuntimeError("article advisory lock lost")
                except Exception as exc:
                    raise Reject(f"article ownership lost: {exc}", requeue=True) from exc

            event.listen(connection, "before_execute", check)
            with Session(bind=connection) as owned_session:
                job_id = kwargs.get('job_id')
                eligible = owned_session.execute(text("""SELECT j.id FROM ingestion_jobs j
                    JOIN documents d ON d.id=j.document_id WHERE j.id=:job AND d.status!='complete' AND j.execution_generation=:generation
                    AND j.id=(SELECT id FROM ingestion_jobs WHERE document_id=d.id ORDER BY created_at DESC,id DESC LIMIT 1)"""), {'job':job_id,'generation':kwargs.get('execution_generation',0)}).first()
                owned_session.commit()
                if not eligible:
                    return False
                owned_session.info["article_owner_check"] = lambda: owned_session.execute(text("SELECT 1"))
                return function(owned_session, document_id=document_id, **kwargs)
        finally:
            if connection is not None:
                if check is not None:
                    event.remove(connection, "before_execute", check)
                connection.invalidate()
                connection.close()
    return run


def _check_article_owner(session):
    session.info["article_owner_check"]()


def _fail_article(session, document_id, job_id, error):
    """Never let an adopted source clean the heavy consumer's document."""
    from celery.exceptions import Reject
    # Article failure is one transaction under the row/ownership locks.
    # Unlike the PDF failure path, inability to persist is a recovery signal,
    # never a best-effort log followed by an ACK of the original fetch error.
    try:
        session.rollback()
        _check_article_owner(session)
        row = session.execute(text("SELECT doc_kind FROM documents WHERE id=:id FOR UPDATE"), {"id": document_id}).first()
        if row is None or row.doc_kind != "article":
            raise Reject("article already adopted or removed", requeue=True) from error
        clean_slate_sync(session, document_id)
        safe_error = _sanitize_error_for_user(error)
        update_job_status_sync(session, job_id, JobStatus.FAILED, error_message=safe_error,
                               error_code=error.error_code if isinstance(error, ArabicRoutingError) else None)
        update_document_status_sync(session, document_id, "failed", error_message=safe_error)
        session.commit()
    except Exception as exc:
        try:
            session.rollback()
        except Exception:
            pass  # A dead rollback connection must not replace the requeue.
        raise Reject(f"article failure transition not persisted: {exc}", requeue=True) from exc


@tracing.traced("ingest.article", tracing.CHAIN)
@_serialized_url_import
def run_article_pipeline_sync(
    session: Session,
    *,
    document_id: UUID,
    job_id: UUID,
    url: str,
    kind: Optional[str] = None,
    pdf_handoff: Optional[Callable] = None,
    execution_generation: int = 0,
) -> bool:
    """Fetch and extract a web article, then hand off to the same
    chunk/asset/dispatch tail the PDF pipeline uses (_finish_ingestion).

    The fetch+extract step itself lives in services/article_extraction.py —
    SSRF-guarded, hard-timeout network calls, no local storage. Everything
    from there on (chunking, embedding/summary dispatch, failure handling)
    is the exact same code path a PDF goes through, just without a pdf_path,
    a page count, or glyph repair (none of those apply to an article).

    ⚠ Despite the name, this is the entry point for every URL import, and a
    URL that turns out to be a PDF is published to the ingest worker instead —
    see _adopt_pdf_from_url.

    ``kind`` ("book"/"paper") is the intent behind a link pasted through
    that picker rather than the generic "Article by URL" one. It is used
    only in the PDF branch (_adopt_pdf_from_url) — a link that turns out not
    to be a PDF becomes a normal article regardless of ``kind``, since there
    is no PDF-based pipeline to honor the hint with.

    Returns True if this ended up as a real web article (doc_kind stayed
    'article'), False if the URL turned out to be a PDF and got adopted into
    the PDF pipeline instead — a PDF already has its own real raw file, no
    separate raw-HTML snapshot needed.
    """
    from app.services.article_extraction import (
        ArticleExtractionError,
        extract_article_from_html,
        fetch_resource,
        try_tavily_extract_fallback,
    )

    from app.services import original_pdfs

    handoff = pdf_handoff or _publish_adopted_pdf

    # A source late-ack redelivery can arrive while ingest is reading the
    # adopted PDF. Reuse the committed row/file before any fetch or status
    # write. The job's execution claim makes repeated publication harmless.
    adopted = session.execute(
        text("SELECT d.filename, d.doc_kind, j.execution_state "
             "FROM documents d JOIN ingestion_jobs j ON j.document_id=d.id "
             "WHERE d.id=:document_id AND j.id=:job_id"),
        {"document_id": document_id, "job_id": job_id},
    ).mappings().first()
    session.commit()
    if adopted and adopted["doc_kind"] in ("book", "paper") and adopted["filename"].endswith(".pdf"):
        if (documents_dir() / adopted["filename"]).is_file() or original_pdfs.remote_exists(document_id):
            handoff(document_id, job_id, adopted["filename"])
            return False
        if adopted["execution_state"] == "running":
            from celery.exceptions import Reject
            raise Reject("adopted PDF missing during heavy execution", requeue=True)

    # What the link turned out to be decides which pipeline runs. A PDF URL
    # (an arXiv link, a journal's "Download PDF") is one of the most natural
    # ways to add a paper, and this app already extracts PDFs far better than
    # any HTML reader could — before this branch existed those bytes went to
    # a static-HTML extractor, produced nothing, and failed with a message
    # blaming a login or JavaScript.
    #
    # Deciding is its own guarded step because failure ownership changes at
    # the handoff: a fetch failure is this function's to report, but once
    # run_pipeline_sync takes over it runs _handle_ingestion_failure itself,
    # and calling that from both would double-log the traceback and re-clean
    # the row.
    resource = None
    tavily_article = None
    try:
        update_job_status_sync(session, job_id, JobStatus.EXTRACTING)
        session.commit()
        try:
            resource = fetch_resource(url)
        except ArticleExtractionError as fetch_exc:
            _check_article_owner(session)
            # Absolute last resort: every HTML-capable provider — Firecrawl,
            # CRW, and this box's own free direct fetch, in that order (see
            # article_extraction.fetch_resource) — has already failed.
            # Tavily Extract returns already-extracted text, never HTML, so
            # there's no `resource` at all past this point: no PDF check to
            # run, and nothing to hand the raw-snapshot crawler for this
            # particular fetch — the article can still be read and chatted
            # with, it just won't have a raw copy.
            tavily_article = try_tavily_extract_fallback(url)
            if tavily_article is None:
                raise fetch_exc  # the original, more informative failure
        _check_article_owner(session)
        if resource is not None and resource.is_pdf:
            # final_url, not url: after a redirect the pasted link is no
            # longer where the bytes came from, and _pdf_name_from_url reads
            # the filename off it. A DOI link (https://doi.org/10.1234/abc)
            # landing on the publisher's own .../paper.pdf would otherwise
            # name the row abc.pdf. source_url on the row still records what
            # the reader actually pasted; this is only about the bytes.
            _adopt_pdf_from_url(
                session,
                document_id=document_id,
                url=resource.final_url,
                pdf=resource.content,
                kind=kind,
            )
    except Exception as e:
        from celery.exceptions import Ignore, Reject
        if isinstance(e, (Ignore, Reject)):
            raise
        _fail_article(session, document_id, job_id, e)
        raise

    if resource is not None and resource.is_pdf:
        handoff(document_id, job_id, f"{document_id}.pdf")
        return False

    try:
        if tavily_article is not None:
            article = tavily_article
            extractor = "tavily-extract"
        else:
            # final_url is what trafilatura resolves every relative link and
            # <img src> against, so it has to be where the HTML actually came
            # from. Handing it the pre-redirect link (a doi.org or news
            # shortener) resolves each relative image onto the wrong host, and
            # _is_worth_keeping then drops every figure in the article as
            # unreachable — a silent, whole-document failure.
            article = extract_article_from_html(resource.text, resource.final_url)
            extractor = "trafilatura"

        # Persist the real page title and which extractor produced this —
        # both are only knowable once extraction has actually run, same
        # reason the PDF path persists `extractor` mid-pipeline rather than
        # up front. original_filename, not title: title is the reader's own
        # rename override, and this isn't one.
        try:
            session.execute(
                text(
                    "UPDATE documents SET original_filename = :title, "
                    "extractor = :extractor WHERE id = :id"
                ),
                {"title": article.title[:500], "extractor": extractor, "id": document_id},
            )
            session.commit()
        except Exception as e:
            logger.warning(f"Could not persist article metadata for {document_id}: {e}")

        # Raw HTML snapshot (see services/article_crawl.py) — the sanitized
        # page this app actually fetched, saved so a reader unsure whether
        # the extraction above caught everything can open the real HTML and
        # check. Only possible when `resource` carries real HTML: the Tavily
        # Extract fallback (tavily_article is not None) never does, so there
        # is nothing to snapshot for that path — raw_snapshot_status simply
        # stays at its 'none' default. Cheap now (no extra network round
        # trip — resource.text is already in hand) and, like the metadata
        # persist above, never allowed to fail the article itself.
        if resource is not None:
            try:
                from app.services.article_crawl import save_crawled_pages, snapshot_article_page
                pages = snapshot_article_page(resource.final_url, resource.text)
                saved = save_crawled_pages(session, document_id, pages)
                session.execute(
                    text("UPDATE documents SET raw_snapshot_status = :status WHERE id = :id"),
                    {"status": "complete" if saved else "failed", "id": document_id},
                )
                session.commit()
            except Exception as e:
                logger.warning(f"Raw snapshot save failed for {document_id} (non-fatal): {e}")
                try:
                    session.execute(
                        text("UPDATE documents SET raw_snapshot_status = 'failed' WHERE id = :id"),
                        {"id": document_id},
                    )
                    session.commit()
                except Exception:
                    logger.error(f"Failed to mark raw_snapshot_status='failed' for {document_id}")

        update_job_status_sync(session, job_id, JobStatus.CHUNKING)
        session.commit()

        chunks = create_chunks_from_markdown(article.markdown)
        if not chunks:
            raise MinerUError("No structural chunks extracted from article")
        logger.info(
            f"[sync] Article chunked: {len(chunks)} chunks, {len(article.asset_map)} images"
        )

        _finish_ingestion(
            session,
            document_id=document_id,
            job_id=job_id,
            chunks=chunks,
            asset_map=article.asset_map,
            page_count=None,
        )
        return True

    except Exception as e:
        from celery.exceptions import Ignore, Reject
        if isinstance(e, (Ignore, Reject)):
            raise
        _fail_article(session, document_id, job_id, e)
        raise
