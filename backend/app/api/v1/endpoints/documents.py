"""Paper endpoints: upload, list, detail, progress, delete."""

import os
import hashlib
import re
import shutil
import traceback
from contextlib import closing
from pathlib import Path
from urllib.parse import quote
from uuid import UUID, uuid4

import aiofiles
import asyncio
from fastapi import APIRouter, Depends, UploadFile, File, Form, HTTPException, Response, Header, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import quota
from app.api.deps import get_db, get_settings, get_current_user
from app.api.arabic_status import document_error_fields
from app.api.errors import UploadAdmissionError
from app.api.errors import DocumentNotFound, TooManyQueuedJobs
from app.core.config import Settings, settings
from app.core.logging import get_logger
from app.core.paths import documents_dir, assets_dir, extracted_dir, images_dir, raw_snapshots_dir, ensure_storage_dirs
from app.schemas.documents import (
    DocumentResponse,
    DocumentListResponse,
    DocumentUploadResponse,
    ImportArticleRequest,
    RenameDocumentRequest,
    RenameDoneFolderRequest,
    SetDoneRequest,
    ArabicWritingStyleConfirmation,
)
from app.services.upload_admission import accept_identity, cache_idempotency, normalize_url, reserve_upload, release_upload, verify_upload
from app.services import covers as cover_service
from app.services import documents as doc_service
from app.services import library_search
from app.services import original_pdfs
from app.services.reference_finder import canonical_pdf_url
from app.services.ingestion import (
    check_queue_capacity,
    create_ingestion_job,
    persist_arabic_writing_style_confirmation,
    requeue_failed_job,
    update_job_status as update_job_status_svc,
)
from app.database.repositories.documents import update_document_status as update_doc_status_repo
from app.extraction.arabic_types import (
    ARABIC_OCR_EXTRACTORS,
    ArabicProcessingPaused,
    HandwrittenArabicUnavailable,
    mineru_repairs_apply,
)
from app.workers.tasks import (
    process_ingestion,
    process_article_ingestion,
    embed_document,
    generate_section_summaries,
    reconstruct_reading_order,
)

logger = get_logger(__name__)
router = APIRouter()

_UPLOAD_CHUNK_BYTES = 1024 * 1024


def _article_cover_version(document: dict) -> int | None:
    if document.get("doc_kind") != "article":
        return None
    try:
        path = cover_service.cover_path(document["id"])
        if path.is_file() and path.stat().st_size > 0:
            return int(path.stat().st_mtime)
    except (KeyError, OSError):
        pass
    return None


async def _stream_pdf_upload(file: UploadFile, destination, max_bytes: int, hasher=None, reservation_token=None) -> int:
    """Write an upload with a hard byte limit and without materializing it.

    ``UploadFile`` may already have spooled part of the multipart body to
    disk, but calling ``read()`` without a size would still allocate the full
    body in the API worker. Keep only the first PDF-header window in memory.
    """
    total = 0
    header = bytearray()
    try:
        async with aiofiles.open(destination, "wb") as output:
            while True:
                await verify_upload(reservation_token)
                chunk = await file.read(_UPLOAD_CHUNK_BYTES)
                await verify_upload(reservation_token)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=(
                            f"File too large (more than {max_bytes / (1024 * 1024):.1f} MB). "
                            "Maximum allowed size exceeded."
                        ),
                    )
                if len(header) < 1024:
                    header.extend(chunk[: 1024 - len(header)])
                if hasher is not None:
                    hasher.update(chunk)
                await output.write(chunk)

        if b"%PDF-" not in header:
            raise HTTPException(
                status_code=415,
                detail="Only PDF files are accepted (the uploaded file has no PDF header).",
            )
        return total
    except Exception:
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    finally:
        await file.close()


async def _dispatch_upload(db, doc, job, *, url=None, kind=None):
    if job is None:
        return
    try:
        generation = job.get('execution_generation', 0)
        delivery_kwargs = {'execution_generation': generation} if generation else {}
        if url is not None:
            result = process_article_ingestion.delay(str(doc['id']), str(job['id']), url, kind, **delivery_kwargs)
        else:
            result = process_ingestion.delay(str(doc['id']), str(job['id']), doc['filename'], **delivery_kwargs)
        task_id = getattr(result, 'id', None)
        if isinstance(task_id, str):
            await db.execute(text('UPDATE ingestion_jobs SET celery_task_id=:task WHERE id=:id'), {'task':task_id,'id':job['id']})
            await db.commit()
    except Exception as exc:
        from app.services.failures import record_failure
        await db.rollback()
        await run_in_threadpool(record_failure,
            '9xaipal.process_article_ingestion' if url is not None else '9xaipal.process_ingestion',
            f"dispatch:{job['id']}", exc, document_id=doc['id'], job_id=job['id'], execution_generation=generation)
        from app.api.errors import UploadAdmissionError
        raise UploadAdmissionError('service_unavailable',503,120) from None


def _upload_response(doc, duplicate):
    return DocumentUploadResponse(id=doc['id'],filename=doc['filename'],status=doc['status'],
        duplicate=duplicate, message='This file is already in your library' if duplicate else 'Document uploaded and queued for processing')


async def _endpoint_reservation(request, db, user_id, *, is_url=False, idem_key=None):
    token = getattr(request.state, 'upload_reservation', None)
    if token is None:
        # Also protect direct router consumers without the main ASGI stack.
        token = await reserve_upload(db, user_id, is_url=is_url, idem_key=idem_key)
    db.info['upload_reservation'] = token
    return token


@router.post('/upload', response_model=DocumentUploadResponse, status_code=201)
async def upload_paper(
    response: Response, request: Request,
    file: UploadFile = File(...), kind: str = Form('paper'),
    idempotency_key: str | None = Header(None, alias='Idempotency-Key'),
    db: AsyncSession = Depends(get_db), settings: Settings = Depends(get_settings),
    current_user: dict = Depends(get_current_user),
):
    token = await _endpoint_reservation(request, db, current_user['id'], idem_key=idempotency_key)
    ensure_storage_dirs()
    filename = f'{uuid4().hex}.pdf'
    dest = documents_dir() / filename
    hasher = hashlib.sha256()
    raw_path = None
    accepted = False
    try:
        size = await _stream_pdf_upload(file,dest,settings.max_upload_size_mb * 1024 * 1024,hasher=hasher, reservation_token=token)
        sha = hasher.hexdigest()
        doc, job, duplicate = await accept_identity(db,user_id=current_user['id'],identity=sha,
            idem_key=idempotency_key,filename=filename,original_filename=file.filename or 'unknown.pdf',
            file_size_bytes=size,doc_kind=kind if kind in ('book','paper') else 'paper')
        use_r2 = original_pdfs.enabled()
        if use_r2:
            if not duplicate or job is not None:
                # Save the validated original before committing the intake and dispatching work.
                await run_in_threadpool(original_pdfs.store, doc['id'], dest)
        elif not duplicate:
            raw_path = assets_dir() / f"{doc['id']}.pdf"
            await run_in_threadpool(shutil.copyfile,dest,raw_path)
        else:
            if job is not None:
                # A failed retry owns the document lock and passed the live
                # execution fence. Restore its exact original if it was lost.
                original = documents_dir() / doc['filename']
                if not original.exists():
                    os.replace(dest, original)
                archived = assets_dir() / f"{doc['id']}.pdf"
                if not archived.exists():
                    raw_path = archived
                    await run_in_threadpool(shutil.copyfile, original, archived)
            dest.unlink(missing_ok=True)
        await db.commit()
        accepted = True
        if use_r2:
            dest.unlink(missing_ok=True)
        await cache_idempotency(current_user['id'],idempotency_key,sha,doc['id'])
        await _dispatch_upload(db,doc,job)
        response.status_code = 200 if duplicate else 201
        return _upload_response(doc,duplicate)
    except Exception:
        await db.rollback()
        if not accepted:
            dest.unlink(missing_ok=True)
            if raw_path:
                raw_path.unlink(missing_ok=True)
        raise
    finally:
        await release_upload(token)


@router.post('/import-url', response_model=DocumentUploadResponse, status_code=201)
async def import_article(
    payload: ImportArticleRequest, response: Response, request: Request,
    idempotency_key: str | None = Header(None, alias='Idempotency-Key'),
    db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user),
):
    token = await _endpoint_reservation(request, db, current_user['id'], is_url=True, idem_key=idempotency_key)
    try:
        url = normalize_url(payload.url)
        if payload.kind in ('book','paper'):
            url = normalize_url(canonical_pdf_url(url))
        doc,job,duplicate = await accept_identity(db,user_id=current_user['id'],identity=url,is_url=True,
            idem_key=idempotency_key,filename=f'{uuid4().hex}.html',original_filename=url,
            doc_kind='article',source_url=url)
        await db.commit()
        await cache_idempotency(current_user['id'],idempotency_key,url,doc['id'])
        await _dispatch_upload(db,doc,job,url=url,kind=payload.kind)
        response.status_code = 200 if duplicate else 201
        return _upload_response(doc,duplicate)
    except Exception:
        await db.rollback()
        raise
    finally:
        await release_upload(token)


def _raw_html_headers() -> dict:
    """Response headers for any raw-snapshot HTML this app serves.

    Content-Security-Policy is the load-bearing one: the HTML underneath was
    fetched from a third party (see services/article_crawl.py) and, despite
    having its <script> tags/event-handler attributes stripped at save time,
    this is defense in depth for that same guarantee at serve time — a
    belt-and-suspenders pair, not a single point of failure. script-src
    'none' means even a sanitizer bug can't turn into script execution
    against this authenticated origin. X-Content-Type-Options is also set
    globally (SecurityHeadersMiddleware, via setdefault), so this is
    additive there, not a conflict.
    """
    return {
        "Content-Security-Policy": "script-src 'none'; object-src 'none'",
        "X-Content-Type-Options": "nosniff",
    }


def _raw_response_kind(doc_kind: str | None, pages: list) -> str:
    """Pure decision behind GET /{paper_id}/raw, pulled out of the endpoint
    so it's unit-testable without a DB or the FastAPI/ASGI stack — same
    reasoning as _to_storage_path (notes.py) and _pdf_name_from_url
    (pipeline_sync.py). Returns one of:
      'pdf'         — anything that isn't doc_kind='article' (unchanged today).
      'unavailable' — an article with no saved snapshot (the save failed, or
                      never ran — see extraction/pipeline_sync.py, which
                      saves this inline as part of the import itself, so
                      there's no meaningful "still saving" state to report:
                      by the time the article is readable at all, its raw
                      snapshot has already either saved or failed).
      'single'      — the one snapshot page for this article: serve it.
    """
    if doc_kind != "article":
        return "pdf"
    return "single" if pages else "unavailable"


@router.get("/{paper_id}/raw")
async def download_raw_paper(
    paper_id: UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """The raw copy of this document: the original PDF for a paper/book, or
    a sanitized raw HTML snapshot of the imported page for an article (see
    services/article_crawl.py).
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    pages: list = []
    if doc.get("doc_kind") == "article":
        rows = await db.execute(
            text(
                "SELECT id, url, title, depth, storage_filename FROM raw_snapshot_pages "
                "WHERE document_id = :id ORDER BY created_at"
            ),
            {"id": paper_id},
        )
        pages = [dict(r) for r in rows.mappings().all()]

    kind = _raw_response_kind(doc.get("doc_kind"), pages)

    if kind == "unavailable":
        # Opened directly in a browser tab, not fetched by frontend JS —
        # a small readable message, not a bare JSON 404.
        return HTMLResponse(
            "<!DOCTYPE html><html><body style='font-family:-apple-system,sans-serif;"
            "max-width:32rem;margin:4rem auto;padding:0 1.5rem;color:#444'>"
            "No raw copy is available for this article.</body></html>",
            headers=_raw_html_headers(),
        )

    if kind == "single":
        page = pages[0]
        html_path = raw_snapshots_dir(paper_id) / page["storage_filename"]
        if not html_path.exists():
            raise DocumentNotFound(str(paper_id))
        # A blocking read here stalls this worker's whole event loop for as
        # long as the file takes to read — every other request it's holding
        # (including this same user's own document-list polling) stalls with
        # it, which is what made a big snapshot look like "the app went
        # blank" rather than just "this one tab is slow".
        async with aiofiles.open(html_path, mode="r", encoding="utf-8") as f:
            html = await f.read()
        return HTMLResponse(html, headers=_raw_html_headers())

    raw_path = assets_dir() / f"{paper_id}.pdf"
    if not raw_path.exists():
        # Fallback: try from documents dir
        raw_path = documents_dir() / doc["filename"]
    # ⚠ Only the SUGGESTED save name changes here. `filename`/`original_filename`
    # on the row are untouched (see rename_paper's docstring) — this is just the
    # Content-Disposition header, so a rename can win here too without touching
    # the on-disk key or losing the as-uploaded name from the database.
    title = (doc.get("title") or "").strip()
    download_name = f"{title}.pdf" if title else doc["original_filename"]

    if not raw_path.is_file():
        requested = request.headers.get("range", "")
        byte_range = requested if re.fullmatch(r"bytes=(?:[0-9]+-[0-9]*|-[0-9]+)", requested) else None
        try:
            remote = await run_in_threadpool(original_pdfs.download, paper_id, byte_range)
        except original_pdfs.InvalidRange:
            raise HTTPException(status_code=416, detail="Invalid PDF byte range") from None
        if remote is None:
            raise DocumentNotFound(str(paper_id))

        body = remote["Body"]
        headers = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, no-store",
            "Content-Disposition": f"attachment; filename*=utf-8''{quote(download_name, safe='')}",
            "Content-Length": str(remote["ContentLength"]),
        }
        content_range = remote.get("ContentRange")
        if content_range:
            headers["Content-Range"] = content_range

        def _stream_body():
            with closing(body):
                yield from body.iter_chunks(chunk_size=1024 * 1024)

        return StreamingResponse(
            _stream_body(), status_code=206 if content_range else 200,
            headers=headers, media_type="application/pdf", background=BackgroundTask(body.close),
        )

    return FileResponse(
        path=str(raw_path),
        filename=download_name,
        media_type="application/pdf",
    )


@router.get("/{paper_id}/raw/{page_id}")
async def get_raw_snapshot_page(
    paper_id: UUID,
    page_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """One specific crawled page from a multi-page raw snapshot. Ownership-
    checked the same way every other resource in this app is (see
    docs/02-architecture/auth.md's per-user isolation section): the parent
    document is loaded scoped to current_user first, and the page must
    belong to it — a page id that exists but belongs to someone else's
    document 404s exactly like a nonexistent one, never 403.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    row = await db.execute(
        text(
            "SELECT storage_filename FROM raw_snapshot_pages "
            "WHERE id = :page_id AND document_id = :document_id"
        ),
        {"page_id": page_id, "document_id": paper_id},
    )
    page = row.mappings().first()
    if not page:
        raise DocumentNotFound(str(paper_id))

    html_path = raw_snapshots_dir(paper_id) / page["storage_filename"]
    if not html_path.exists():
        raise DocumentNotFound(str(paper_id))

    async with aiofiles.open(html_path, mode="r", encoding="utf-8") as f:
        html = await f.read()
    return HTMLResponse(html, headers=_raw_html_headers())


@router.get("", response_model=DocumentListResponse)
async def list_papers(
    limit: int = 50,
    offset: int = 0,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """List all papers this user owns."""
    docs = await doc_service.list_documents(db, current_user["id"], limit=limit, offset=offset)
    total = await doc_service.count_documents(db, current_user["id"])
    return DocumentListResponse(
        documents=[
            DocumentResponse(
                **{
                    **d,
                    **document_error_fields(d),
                    "cover_version": _article_cover_version(d),
                }
            )
            for d in docs
        ],
        total=total,
    )


@router.get("/search")
async def search_papers(
    q: str,
    limit: int = 20,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Semantic search over this user's own library (title + lead excerpt),
    complementing the library UI's own keyword filter rather than replacing
    it — see services/library_search.py. Registered before /{paper_id} so
    "search" is never swallowed as a paper id.
    """
    results = await library_search.semantic_search_documents(db, current_user["id"], q, limit=limit)
    return {"results": [{"id": str(r["id"]), "similarity": r["similarity"]} for r in results]}


@router.get("/{paper_id}", response_model=DocumentResponse)
async def get_paper(
    paper_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Get paper metadata and status."""
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))
    return DocumentResponse(**{**doc, **document_error_fields(doc)})


@router.get("/{paper_id}/progress")
async def get_paper_progress(
    paper_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Get current processing status for frontend polling."""
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    # Also fetch latest job status so the frontend can show accurate
    # "Extracting" / "Chunking" / "Embedding" steps while processing.
    job_status = None
    progress_fraction = None
    queue_position = None
    job_error_code = doc.get("job_error_code")
    job_error_message = doc.get("job_error_message")
    try:
        job_row = await db.execute(
            text("""
                SELECT status, progress_fraction, created_at, error_code, error_message
                FROM ingestion_jobs
                WHERE document_id = :doc_id
                ORDER BY created_at DESC, id DESC
                LIMIT 1
            """),
            {"doc_id": paper_id},
        )
        job = job_row.mappings().first()
        if job:
            job_status = job["status"]
            progress_fraction = job["progress_fraction"]
            job_error_code = job["error_code"]
            job_error_message = job["error_message"]
            # Celery runs this box's pipeline at --concurrency=1, so while
            # still 'queued' this job's actual position is just how many
            # other still-queued jobs got there first — same table the
            # capacity ceiling in ingestion.py::check_queue_capacity counts.
            if job_status == "queued":
                pos_row = await db.execute(
                    text("""
                        SELECT COUNT(*) FROM ingestion_jobs
                        WHERE status = 'queued' AND created_at < :created_at
                    """),
                    {"created_at": job["created_at"]},
                )
                queue_position = pos_row.scalar_one() + 1
    except Exception:
        pass

    raw_page_count = None
    if doc.get("doc_kind") == "article":
        count_row = await db.execute(
            text("SELECT COUNT(*) FROM raw_snapshot_pages WHERE document_id = :id"),
            {"id": paper_id},
        )
        raw_page_count = count_row.scalar_one()

    error_fields = document_error_fields(
        {
            **doc,
            "job_error_code": job_error_code,
            "job_error_message": job_error_message,
        }
    )
    return {
        "paper_id": str(paper_id),
        "status": doc["status"],
        "job_status": job_status or doc["status"],
        **error_fields,
        # Real progress *within* job_status (e.g. pages extracted / total
        # while extracting) — None when there's nothing finer than the status.
        "progress_fraction": progress_fraction,
        # 1-based position among still-queued jobs, only while job_status is
        # 'queued' — None once it starts extracting (nothing left to wait on).
        "queue_position": queue_position,
        "page_count": doc.get("page_count"),
        "extractor": doc.get("extractor"),
        "detected_language": doc.get("detected_language"),
        "detected_writing_style": doc.get("detected_writing_style"),
        "text_direction": doc.get("text_direction"),
        "classifier_model": doc.get("classifier_model"),
        "classification_confidence": doc.get("classification_confidence"),
        "classification_source": doc.get("classification_source"),
        "ocr_provider_summary": doc.get("ocr_provider_summary"),
        # Raw-HTML snapshot crawl (see services/article_crawl.py) — 'none'
        # for anything that isn't doc_kind='article'. Independent of the
        # fields above: a 'failed' or still-'pending' snapshot never means
        # the article itself failed to import.
        "raw_snapshot_status": doc.get("raw_snapshot_status"),
        "raw_page_count": raw_page_count,
    }


@router.patch("/done-folders")
async def rename_done_folder(
    payload: RenameDoneFolderRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Rename a folder in the library's Done area.

    Folders are implicit — a folder is the set of this user's done documents
    whose ``done_folder`` names it (schema.sql) — so the rename is one UPDATE
    over those rows and returns how many moved. 404 when nothing was in a
    folder of that name: the client has a stale view, not a wrong request.

    ⚠ Declared BEFORE the ``/{paper_id}`` routes on purpose. FastAPI matches
    in declaration order and ``/done-folders`` is one path segment, exactly
    like ``/{paper_id}``; declared after it, this would be swallowed by the
    UUID parser and answer 422 for every call.
    """
    moved = await doc_service.rename_done_folder(
        db, current_user["id"], payload.from_name, payload.to
    )
    if moved == 0:
        raise HTTPException(status_code=404, detail="No such folder")
    await db.commit()
    return {"moved": moved, "folder": payload.to.strip()}


@router.patch("/{paper_id}", response_model=DocumentResponse)
async def rename_paper(
    paper_id: UUID,
    payload: RenameDocumentRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Rename a paper.

    Sets a display title that overrides the uploaded filename everywhere the
    library and reader show a name. A blank title clears the override.

    ⚠ Renames the ROW, never the file. ``filename`` is the on-disk key that
    documents/, extracted/, images/ and every chunk asset path are built from;
    touching it to satisfy a rename would break all of them. ``/raw``'s
    download name follows the rename instead (see download_raw_paper) —
    that only changes the response header, not this row's stored
    ``original_filename``, which stays the as-uploaded name.
    """
    doc = await doc_service.rename_document(db, paper_id, current_user["id"], payload.title)
    if not doc:
        raise DocumentNotFound(str(paper_id))
    await db.commit()
    return DocumentResponse(**{**doc, **document_error_fields(doc)})


@router.patch("/{paper_id}/done", response_model=DocumentResponse)
async def set_done(
    paper_id: UUID,
    payload: SetDoneRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Shelve a paper as "done reading" (optionally into a folder), or bring
    it back to the reading shelf.

    This is the whole backend of the library's Done area: two columns on the
    row (documents.done_at / done_folder, see schema.sql). Nothing is moved on
    disk or in the vector store — a done document is still fully readable,
    searchable and available to the Desk; only where the library shows it
    changes.
    """
    doc = await doc_service.set_document_done(
        db, paper_id, current_user["id"], payload.done, payload.folder
    )
    if not doc:
        raise DocumentNotFound(str(paper_id))
    await db.commit()
    return DocumentResponse(**{**doc, **document_error_fields(doc)})




@router.get("/{paper_id}/cover")
async def get_paper_cover(
    paper_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """The paper's first page as a JPEG thumbnail, rendered on first request.

    Returns 204 rather than 404 when no cover can be produced (no source PDF,
    an unrenderable first page). The library asks for a cover for every card it
    draws, and a wall of 404s in the console makes a working library look
    broken; "there is nothing here" is the honest answer and the <img> falls
    back to its placeholder either way.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    # ⚠ Off the event loop. Rasterising a page is 50-200ms of CPU inside a
    # native extension, and the library asks for every card's cover at once —
    # inline, a twelve-paper grid would stall every other request for a second.
    path = await run_in_threadpool(
        cover_service.render_cover, paper_id, doc.get("filename")
    )
    if not path:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    return FileResponse(
        path=str(path),
        media_type="image/jpeg",
        # A cover is immutable for the life of the document — the first page of
        # a PDF cannot change — so let the browser keep it for a day and stop
        # re-fetching one image per card on every library poll.
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.delete("/{paper_id}", status_code=204)
async def delete_paper(
    paper_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Delete a paper, its DB rows (cascade), and every on-disk artefact.

    Disk cleanup is best-effort: a missing file does NOT prevent the database
    row from being removed.
    """
    deleted = await doc_service.delete_document(db, paper_id, current_user["id"])
    if not deleted:
        raise DocumentNotFound(str(paper_id))
    await db.commit()

    # ── Physical cleanup ──────────────────────────────────────────────
    # ⚠ Off the event loop, for the same reason render_cover is (see its
    # comment above). A book's extraction directory holds one image per
    # figure plus a full-page snapshot per page — thousands of files — and
    # unlinking them one at a time is a syscall each. Inline, deleting a big
    # paper freezes every other request in the process for the duration,
    # including other people's reading.
    def _remove_artefacts() -> None:
        try:
            original_pdfs.delete(paper_id)
        except original_pdfs.StorageUnavailable:
            logger.exception("Could not remove R2 original for document %s", paper_id)

        # 1. Raw upload under documents/<filename>
        raw_upload = documents_dir() / deleted["filename"]
        try:
            os.remove(raw_upload)
        except FileNotFoundError:
            pass
        except OSError as e:  # permission errors, etc. — log and continue
            logger.warning(f"could not remove {raw_upload}: {e}")

        # 2. Raw asset copy under assets/<paper_id>.pdf
        raw_asset = assets_dir() / f"{paper_id}.pdf"
        try:
            os.remove(raw_asset)
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.warning(f"could not remove {raw_asset}: {e}")

        # 3. MinerU extraction directory: extracted/<paper_id>/
        extract_path = extracted_dir() / str(paper_id)
        try:
            shutil.rmtree(extract_path)
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.warning(f"could not rmtree {extract_path}: {e}")

        # 4. Image asset directory: images/<paper_id>/
        image_path = images_dir() / str(paper_id)
        try:
            shutil.rmtree(image_path)
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.warning(f"could not rmtree {image_path}: {e}")

        # 5. Cached first-page cover: covers/<paper_id>.jpg
        cover_service.delete_cover(paper_id)

    await run_in_threadpool(_remove_artefacts)


_one_rebuild = asyncio.Lock()
_REBUILD_WAIT_SECONDS = 15.0


class _RebuildBusy(HTTPException):
    def __init__(self):
        super().__init__(503, "The server is busy rebuilding another paper. Try again in a moment.",
                         headers={"Retry-After": "30"})


async def _rebuild_in_turn(rebuild):
    """A rebuild holds a whole book in this process's memory, so they wait for each other, for a short while. Call it
    with no database connection held."""
    try:
        async with asyncio.timeout(_REBUILD_WAIT_SECONDS):
            await _one_rebuild.acquire()
    except TimeoutError:
        raise _RebuildBusy() from None
    try:
        return await run_in_threadpool(rebuild)
    finally:
        _one_rebuild.release()


@router.post("/{paper_id}/rechunk", status_code=200)
async def rechunk_paper(
    paper_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Re-run the chunker on the existing extracted markdown without re-running MinerU.

    Useful after improving the chunker (equation stitching, footnote detection,
    Unicode math normalization, …) to apply the new logic to papers already on disk.
    Clears existing chunks / embeddings / assets for this doc and rebuilds them
    from the cached MinerU output in storage/extracted/<paper_id>/.
    """
    import uuid as _uuid
    from sqlalchemy import insert
    from app.extraction.mineru_client import find_content_list, find_markdown_output
    from app.extraction.chunker import (
        create_chunks_from_content_list,
        create_chunks_from_markdown,
        clean_arabic_plain_text_chunks,
    )
    from app.extraction.assets import move_asset_to_storage
    from app.extraction.pipeline_sync import (
        chunks_table, chunk_assets_table,
    )

    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    extract_path = extracted_dir() / str(paper_id)
    if not extract_path.exists():
        raise HTTPException(
            status_code=409,
            detail=(
                "No cached extraction on disk for this paper — "
                "delete and re-upload to extract the original PDF again "
                "with an automatically chosen pipeline."
            ),
        )

    # Re-chunking runs here in the API process and queues embedding and figure work: once per paper in five minutes,
    # paid for before anything is replaced.
    if not await quota.first_request("rechunk", paper_id, 300):
        raise HTTPException(status_code=429, detail="This paper was just re-chunked. Try again in a few minutes.",
                            headers={"Retry-After": "300"})
    cost = quota.cost_of(doc.get("page_count"))
    charged, _ = quota.keys_and_limits("ai", current_user["id"])
    try:
        await quota.spend("ai", current_user["id"], cost)
    except HTTPException:
        await quota.forget_request("rechunk", paper_id)
        raise
    await db.commit()       # waiting for a turn and rebuilding need no database connection

    from app.extraction.chunker import crop_code_blocks
    from app.extraction.glyph_repair import repair_chunks

    # ⚠ All of it off the event loop, for the same reason render_cover is
    # (see its comment above) — and far more so. This walks the extraction
    # directory, parses a content_list.json that runs to megabytes on a book,
    # puts every one of its thousands of blocks through the chunker, then
    # reopens the PDF twice to extract the text of every page (glyph repair)
    # and rasterise crops (code blocks). That is seconds of solid CPU and
    # disk inside native extensions, none of it yielding. Inline it froze the
    # entire process for the whole re-chunk: every other request, everyone
    # else's reading, the library's own polling.
    def _rebuild_chunks() -> tuple[list[dict], str, int, int, dict]:
        # Prefer content_list.json (typed + page-indexed); fall back to markdown.
        content_list = find_content_list(extract_path)
        if content_list is not None:
            chunks = create_chunks_from_content_list(content_list)
            source = "content_list.json"
        else:
            md_file = find_markdown_output(extract_path)
            if not md_file:
                raise HTTPException(
                    status_code=409,
                    detail="Cached extraction has no markdown — delete and re-upload.",
                )
            chunks = create_chunks_from_markdown(md_file.read_text(encoding="utf-8"))
            source = "markdown"

        if not chunks:
            raise HTTPException(status_code=500, detail="Re-chunking produced zero chunks.")

        # Repair the inline math variables MinerU turned into U+FFFD. Runs here
        # too (not only in the pipeline) so a paper already on disk can be fixed
        # with a re-chunk instead of a full re-extraction.
        glyphs_repaired = 0
        code_blocks_cropped = 0
        headings_report: dict = {}
        legacy = documents_dir() / (doc.get("filename") or "")
        with original_pdfs.local_copy(paper_id, legacy) as source_pdf:
            # Arabic OCR output is never put through the MinerU repairs — the
            # same rule the ingestion pipeline applies (spec §2.8).
            if source_pdf is not None and mineru_repairs_apply(doc.get("extractor")):
                try:
                    glyphs_repaired = repair_chunks(chunks, source_pdf)
                except Exception:
                    logger.exception("[glyph-repair] failed during rechunk (non-fatal)")
                # Headings: levels from the PDF's outline, non-headings demoted —
                # see extraction/heading_repair.py. Here as well as in the
                # pipeline so a book already on disk is repaired by a re-chunk.
                try:
                    from app.extraction.heading_repair import repair_headings
                    from app.services.book_outline import read_pdf_outline
                    headings_report = repair_headings(chunks, read_pdf_outline(source_pdf)).as_dict()
                except Exception:
                    logger.exception("[heading-repair] failed during rechunk (non-fatal)")
                # Only meaningful for the content_list.json path — MinerU never
                # crops literal code/schema listings itself, so bbox_json is what
                # crop_code_blocks needs, and only create_chunks_from_content_list
                # (not the markdown fallback) stashes it (see chunker.py).
                if content_list is not None:
                    try:
                        code_blocks_cropped = crop_code_blocks(
                            chunks, source_pdf, content_list.parent / "images"
                        )
                    except Exception:
                        logger.exception("[code-crop] failed during rechunk (non-fatal)")
            else:
                if source_pdf is None:
                    logger.warning("[glyph-repair] source PDF missing for %s — skipping", paper_id)

        if (
            str(doc.get("detected_language") or "").strip().lower()
            in {"arabic", "mixed"}
            and str(doc.get("detected_writing_style") or "").strip().lower()
            == "printed"
        ):
            clean_arabic_plain_text_chunks(chunks)

        return chunks, source, glyphs_repaired, code_blocks_cropped, headings_report

    # An HTTPException raised in the worker thread propagates out of the await
    # unchanged, so the 409/500 branches above still reach the client as
    # themselves rather than as a 500.
    try:
        chunks, source, glyphs_repaired, code_blocks_cropped, headings_report = (
            await _rebuild_in_turn(_rebuild_chunks)
        )
    except _RebuildBusy:
        await quota.forget_request("rechunk", paper_id)
        await quota.refund(charged, cost)
        raise

    # It may have been deleted meanwhile. The row lock keeps it from going away until the new chunks are in.
    if not await db.scalar(text("SELECT 1 FROM documents WHERE id=:id AND user_id=:user FOR UPDATE"),
                           {"id": paper_id, "user": current_user["id"]}):
        raise DocumentNotFound(str(paper_id))

    # Wipe and rebuild chunks / embeddings / assets atomically.
    await db.execute(text("""
        DELETE FROM chunk_embeddings
        WHERE chunk_id IN (SELECT id FROM chunks WHERE document_id = :doc_id)
    """), {"doc_id": paper_id})
    await db.execute(text("""
        DELETE FROM chunk_assets
        WHERE chunk_id IN (SELECT id FROM chunks WHERE document_id = :doc_id)
    """), {"doc_id": paper_id})
    await db.execute(text("DELETE FROM chunks WHERE document_id = :doc_id"),
                     {"doc_id": paper_id})

    # Re-register images from the EXTRACTION directory, always.
    #
    # ⚠ Do not "optimise" this by reading storage/images/<paper_id> instead.
    # Chunks reference images by their original MinerU filename (the hash in
    # `![](<hash>.jpg)`), but move_asset_to_storage renames every file to a
    # fresh uuid on the way into storage. Keying the map off the stored
    # filenames therefore produces names that no chunk can ever match, and
    # every figure silently loses its image — with the files sitting right
    # there on disk. Only the extraction dir still knows the original names.
    #
    # Re-copying leaves the previous copies orphaned. That is deliberate: they
    # may still be referenced by figure_descriptions rows, and a few stale
    # images cost less than a broken figure.
    from app.extraction.mineru_client import find_images

    # Off the event loop as well: find_images rglobs the whole extraction
    # directory and move_asset_to_storage copies each file it finds. On a book
    # that is one figure per illustration plus a full-page snapshot per page,
    # so the loop is thousands of stat-and-copy pairs with nothing to yield on.
    def _reregister_images() -> dict[str, str]:
        asset_map: dict[str, str] = {}
        for img_path in find_images(extract_path):
            try:
                meta = move_asset_to_storage(img_path, document_id=str(paper_id))
                asset_map[meta["original_name"]] = meta["file_path"]
            except Exception:
                logger.exception("re-register image failed for %s", img_path)
        return asset_map

    asset_map = await run_in_threadpool(_reregister_images)

    # Use raw SQL with explicit ::uuid / ::jsonb / ::text[] casts. The shared
    # `chunks_table` is declared with String columns (sized for the sync path);
    # asyncpg refuses to coerce varchar→uuid, so we bind via plain text() instead.
    chunk_sql = text("""
        INSERT INTO chunks (
            id, document_id, sequence_id, parent_sequence_id,
            chunk_type, heading_path, markdown, plain_text,
            page_start, page_end, bbox_json, token_count, table_json
        ) VALUES (
            :id, :document_id, :sequence_id, :parent_sequence_id,
            :chunk_type, CAST(:heading_path AS text[]), :markdown, :plain_text,
            :page_start, :page_end, CAST(:bbox_json AS jsonb),
            :token_count, CAST(:table_json AS jsonb)
        )
    """)
    asset_sql = text("""
        INSERT INTO chunk_assets (
            id, chunk_id, asset_type, file_path, mime_type, width, height, caption
        ) VALUES (
            :id, :chunk_id, :asset_type, :file_path, :mime_type, :width, :height, :caption
        )
    """)

    import json as _json
    for chunk in chunks:
        chunk_id = _uuid.uuid4()
        await db.execute(chunk_sql, {
            "id": chunk_id,
            "document_id": paper_id,
            "sequence_id": chunk["sequence_id"],
            "parent_sequence_id": chunk.get("parent_sequence_id"),
            "chunk_type": chunk["chunk_type"],
            "heading_path": chunk.get("heading_path"),
            "markdown": chunk["markdown"],
            "plain_text": chunk["plain_text"],
            "page_start": chunk.get("page_start"),
            "page_end": chunk.get("page_end"),
            "bbox_json": _json.dumps(chunk["bbox_json"]) if chunk.get("bbox_json") is not None else None,
            "token_count": chunk["token_count"],
            "table_json": _json.dumps(chunk["table_json"]) if chunk.get("table_json") is not None else None,
        })
        for img_ref in chunk.get("image_refs", []):
            if img_ref in asset_map:
                await db.execute(asset_sql, {
                    "id": _uuid.uuid4(),
                    "chunk_id": chunk_id,
                    "asset_type": "image",
                    "file_path": asset_map[img_ref],
                    "mime_type": "image/png",
                    "width": None, "height": None, "caption": None,
                })

    await db.commit()

    # Re-queue the indexes after replacing chunks. The full profile regenerates
    # the whole-document embeddings; the fast profile only rebuilds the private
    # figure index used to find original images by what they show.
    from app.core.config import settings as app_settings
    reembedding = not (app_settings.fast_ingest and doc.get("doc_kind") != "book")
    if reembedding:
        try:
            embed_document.delay(str(paper_id))  # type: ignore[attr-defined]
        except Exception:
            logger.exception("could not dispatch re-embedding task after rechunk")
            reembedding = False

    figure_indexing = False
    if app_settings.generate_figure_descriptions:
        try:
            from app.workers.tasks import generate_figure_descriptions
            generate_figure_descriptions.delay(str(paper_id))  # type: ignore[attr-defined]
            figure_indexing = True
        except Exception:
            logger.exception("could not dispatch figure indexing task after rechunk")

    counts: dict[str, int] = {}
    for c in chunks:
        counts[c["chunk_type"]] = counts.get(c["chunk_type"], 0) + 1

    return {
        "paper_id": str(paper_id),
        "status": "rechunked",
        "source": source,
        "chunks_total": len(chunks),
        "chunks_by_type": counts,
        "glyphs_repaired": glyphs_repaired,
        "headings": headings_report,
        "code_blocks_cropped": code_blocks_cropped,
        "message": (
            "Re-chunked from cached extraction. Indexes are regenerating in the "
            "background; chat may be slow until they finish."
            if reembedding or figure_indexing
            else "Re-chunked from cached extraction. Reopen the paper to read it."
        ),
    }


@router.post("/{paper_id}/arabic-writing-style")
async def confirm_arabic_writing_style(
    paper_id: UUID,
    payload: ArabicWritingStyleConfirmation,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Resolve an uncertain Arabic OCR route using the existing failed job.

    A printed choice requeues that same job. A handwritten choice is recorded
    as user-confirmed but remains failed until a billing-enabled Gemini Pro
    implementation is available; it never reserves queue capacity or calls a
    provider.
    """
    document_result = await db.execute(
        text(
            "SELECT id, filename FROM documents "
            "WHERE id=:id AND user_id=:user_id FOR UPDATE"
        ),
        {"id": paper_id, "user_id": current_user["id"]},
    )
    document = document_result.mappings().first()
    if not document:
        raise DocumentNotFound(str(paper_id))

    job_result = await db.execute(
        text(
            "SELECT id, status, error_code FROM ingestion_jobs "
            "WHERE document_id=:document_id "
            "ORDER BY created_at DESC, id DESC LIMIT 1 FOR UPDATE"
        ),
        {"document_id": paper_id},
    )
    job = job_result.mappings().first()
    if (
        not job
        or job["status"] != "failed"
        or job["error_code"] not in {
            "arabic_style_confirmation_required",
            "arabic_confirmation_dispatch_failed",
        }
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": "arabic_confirmation_not_required",
                "message": "This document is not waiting for Arabic writing-style confirmation.",
            },
        )

    if settings.arabic_processing_paused:
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": ArabicProcessingPaused.error_code,
                "message": ArabicProcessingPaused.public_message,
            },
        )

    if payload.writing_style == "handwritten":
        await persist_arabic_writing_style_confirmation(
            db, paper_id, payload.writing_style
        )
        unavailable = HandwrittenArabicUnavailable()
        await update_job_status_svc(
            db,
            job["id"],
            "failed",
            error_message=unavailable.public_message,
            error_code=unavailable.error_code,
        )
        await update_doc_status_repo(
            db, paper_id, "failed", error_message=unavailable.public_message
        )
        await db.commit()
        return {
            "paper_id": str(paper_id),
            "job_id": str(job["id"]),
            "status": "failed",
            "error_code": unavailable.error_code,
            "message": unavailable.public_message,
        }

    if not settings.arabic_ocr_enabled:
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": "arabic_ocr_disabled",
                "message": "Arabic OCR is disabled on this server; no retry was queued.",
            },
        )

    try:
        # Capacity reservation and same-row transition are transactional. Do
        # this before changing the document so a full queue leaves no partial
        # manual confirmation behind.
        queued_job = await requeue_failed_job(db, job["id"])
    except (TooManyQueuedJobs, UploadAdmissionError):
        await db.rollback()
        raise
    except ValueError:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": "arabic_confirmation_not_required",
                "message": "This ingestion job is no longer eligible for confirmation.",
            },
        ) from None

    await persist_arabic_writing_style_confirmation(
        db, paper_id, payload.writing_style
    )
    await db.execute(
        text(
            "UPDATE documents SET status='processing', error_message=NULL, "
            "extractor=NULL, ocr_provider_summary=NULL, updated_at=NOW() WHERE id=:id"
        ),
        {"id": paper_id},
    )
    await db.commit()

    try:
        process_ingestion.delay(
            str(paper_id), str(queued_job["id"]), document["filename"],
            execution_generation=queued_job["execution_generation"],
        )  # type: ignore[attr-defined]
    except Exception as dispatch_exc:
        logger.error(
            "Failed to dispatch confirmed Arabic OCR for %s (error type: %s)",
            paper_id,
            type(dispatch_exc).__name__,
        )
        dispatch_error_code = "arabic_confirmation_dispatch_failed"
        dispatch_error_message = (
            "The confirmed Arabic document could not be queued. "
            "Your original file is preserved; please retry."
        )
        try:
            await update_doc_status_repo(
                db, paper_id, "failed", error_message=dispatch_error_message
            )
            await update_job_status_svc(
                db,
                queued_job["id"],
                "failed",
                error_message=dispatch_error_message,
                error_code=dispatch_error_code,
            )
            await db.commit()
        except Exception as persistence_exc:
            await db.rollback()
            logger.error(
                "Could not persist Arabic confirmation dispatch failure for %s "
                "(error type: %s)",
                paper_id,
                type(persistence_exc).__name__,
            )
        return JSONResponse(
            status_code=503,
            content={
                "paper_id": str(paper_id),
                "job_id": str(queued_job["id"]),
                "status": "failed",
                "error_code": dispatch_error_code,
                "message": dispatch_error_message,
            },
        )

    return JSONResponse(
        status_code=202,
        content={
            "paper_id": str(paper_id),
            "job_id": str(queued_job["id"]),
            "status": "arabic_ocr_queued",
            "message": "Arabic OCR was queued. Poll /progress to monitor processing.",
        },
    )


@router.post("/{paper_id}/reextract", status_code=202)
async def reextract_paper(
    paper_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Wipe cached extraction artifacts and re-run extraction, chunking, and embedding.

    Distinct from /rechunk, which only re-runs the chunker on already-extracted
    markdown. /reextract routes the original PDF again at extraction time:
    English-only documents use MinerU; Arabic or mixed documents use the
    Arabic OCR route (printed uses Flash, handwritten uses Pro).
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    if settings.arabic_processing_paused and (
        doc.get("detected_language") in {"arabic", "mixed"}
        or doc.get("extractor") in ARABIC_OCR_EXTRACTORS
        or (doc.get("detected_language") is None and doc.get("text_direction") == "rtl")
    ):
        raise HTTPException(status_code=503, detail=ArabicProcessingPaused.public_message)

    # Mark document back to processing + clear any prior error so the UI shows
    # the processing overlay again.
    await db.execute(
        text("""
            UPDATE documents
            SET status = 'processing',
                error_message = NULL,
                extractor = NULL,
                detected_language = CASE
                    WHEN classification_source = 'user_confirmed' THEN detected_language
                    ELSE NULL
                END,
                detected_writing_style = CASE
                    WHEN classification_source = 'user_confirmed' THEN detected_writing_style
                    ELSE NULL
                END,
                text_direction = CASE
                    WHEN classification_source = 'user_confirmed' THEN text_direction
                    ELSE NULL
                END,
                classifier_model = NULL,
                classification_confidence = NULL,
                classification_source = CASE
                    WHEN classification_source = 'user_confirmed' THEN classification_source
                    ELSE NULL
                END,
                ocr_provider_summary = NULL,
                updated_at = NOW()
            WHERE id = :id
        """),
        {"id": paper_id},
    )

    # Wipe DB-side: embeddings → assets → summaries → chunks. Cascades from chunks would
    # handle embeddings, but the explicit order is robust to schema drift.
    await db.execute(text("""
        DELETE FROM chunk_embeddings
        WHERE chunk_id IN (SELECT id FROM chunks WHERE document_id = :doc_id)
    """), {"doc_id": paper_id})
    await db.execute(text("""
        DELETE FROM chunk_assets
        WHERE chunk_id IN (SELECT id FROM chunks WHERE document_id = :doc_id)
    """), {"doc_id": paper_id})
    await db.execute(
        text("DELETE FROM section_summaries WHERE document_id = :doc_id"),
        {"doc_id": paper_id},
    )
    await db.execute(text("DELETE FROM chunks WHERE document_id = :doc_id"),
                     {"doc_id": paper_id})
    # Reserve and insert the job before committing the destructive changes.
    # If the shared queue is full, the exception rolls this whole transaction
    # back and leaves the existing paper untouched.
    job = await create_ingestion_job(db, paper_id)
    await db.commit()

    # Wipe cached extraction + extracted images so the selected pipeline runs fresh.
    extract_path = extracted_dir() / str(paper_id)
    try:
        if extract_path.exists():
            shutil.rmtree(extract_path)
    except OSError as e:
        logger.warning(f"could not rmtree {extract_path}: {e}")
    image_path = images_dir() / str(paper_id)
    try:
        if image_path.exists():
            shutil.rmtree(image_path)
    except OSError as e:
        logger.warning(f"could not rmtree {image_path}: {e}")

    # The job was reserved in the same transaction as the DB-side reset.
    try:
        process_ingestion.delay(str(paper_id), str(job["id"]), doc["filename"])  # type: ignore[attr-defined]
    except Exception as e:
        logger.exception("Failed to dispatch reextract")
        # Mark both rows failed before raising — same as the two upload paths
        # above. Without it the 500 leaves the document at 'processing' and
        # the job at 'queued' with no worker that will ever pick it up: the
        # chunks were already deleted, so the paper reads as empty and the UI
        # shows a spinner that never resolves, with no way back except
        # re-running the reextract that just failed.
        try:
            await update_doc_status_repo(
                db,
                paper_id,
                "failed",
                error_message=(
                    "Failed to queue re-extraction (Celery broker / Redis unreachable). "
                    "Start Redis and the Celery worker, then re-run Re-extract. "
                    f"Original error: {e}"
                ),
            )
            await update_job_status_svc(db, job["id"], "failed", error_message=f"Dispatch failed: {e}")
            await db.commit()
        except Exception as mark_exc:
            logger.error(f"Failed to record reextract dispatch failure for doc {paper_id}: {mark_exc}")
        raise HTTPException(status_code=500, detail=f"Failed to dispatch reextract: {e}")

    return {
        "paper_id": str(paper_id),
        "status": "reextract_queued",
        "job_id": str(job["id"]),
        "message": (
            "Cached extraction wiped; the document is being extracted again from "
            "the original PDF. The pipeline is chosen automatically based on "
            "document language. "
            "Poll /progress to watch extracting → chunking → embedding."
        ),
    }


@router.post("/{paper_id}/regenerate-summaries", status_code=202)
async def regenerate_section_summaries(
    paper_id: UUID,
    force: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Explicitly trigger (or re-trigger) high-quality section + paper-level summarization
    for a document.

    This is useful after changing the chat model, improving prompts, or if the
    automatic pass failed for some reason.

    Because this is a personal quality-first tool, the author accepts that this
    can take many minutes.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    queued = {
        "paper_id": str(paper_id),
        "status": "summarization_queued",
        "message": "High-quality section summarization task has been dispatched. "
                   "This can take 5-15+ minutes depending on paper length and hardware. "
                   "Poll /progress or check section_summaries table to monitor.",
        "force": force,
    }
    # A second click while the first is on its way queues nothing more.
    mark = "summaries-again" if force else "summaries"
    if not await quota.first_request(mark, paper_id, 600):
        return queued
    try:
        await quota.spend("ai", current_user["id"], quota.cost_of(doc.get("page_count")))
    except HTTPException:
        await quota.forget_request(mark, paper_id)     # nothing was queued
        raise

    # Fire the Celery task (idempotent inside the summarizer unless force=True)
    try:
        generate_section_summaries.delay(str(paper_id), force=force)  # type: ignore[attr-defined]
    except Exception as e:
        await quota.forget_request(mark, paper_id)
        logger.exception("Failed to dispatch regenerate summaries")
        raise HTTPException(status_code=500, detail=f"Failed to dispatch summarization task: {e}")

    return queued


@router.post("/{paper_id}/reconstruct-reading-order", status_code=202)
async def trigger_reading_order_reconstruction(
    paper_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Trigger LLM-based reconstruction of the correct reading order for this paper.

    This is especially useful for two-column academic papers where MinerU's
    default extraction order can be messy (left/right column confusion,
    figures breaking across columns, content continuing on next page in odd ways).

    The task sends chunks + bounding boxes to gemma4:26b and asks it to
    output the proper logical reading sequence. Results are cached on the document.

    After it finishes, the reading view can switch to "AI-corrected order"
    for a much more natural D + ↓ experience.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    queued = {
        "paper_id": str(paper_id),
        "status": "reconstruction_queued",
        "message": "LLM reading order reconstruction has been started. "
                   "This usually takes 30–90 seconds depending on paper length. "
                   "You can poll the document or check the reading view for the result.",
    }
    if not await quota.first_request("reading-order", paper_id, 300):
        return queued
    try:
        await quota.spend("ai", current_user["id"], quota.cost_of(doc.get("page_count")))
    except HTTPException:
        await quota.forget_request("reading-order", paper_id)     # nothing was queued
        raise
    try:
        reconstruct_reading_order.delay(str(paper_id))  # type: ignore[attr-defined]
    except Exception as e:
        await quota.forget_request("reading-order", paper_id)
        logger.exception("Failed to dispatch reading order reconstruction")
        raise HTTPException(status_code=500, detail=f"Failed to dispatch task: {e}")

    return queued
