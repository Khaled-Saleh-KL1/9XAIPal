"""Ingestion service: transactional document + chunk persistence."""

import shutil
import hashlib
from uuid import UUID
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import InsufficientStorage, JobAlreadyActive, TooManyQueuedJobs, UploadAdmissionError
from app.core import quota
from app.core.config import settings
from app.database.repositories import documents as doc_repo
from app.database.repositories import chunks as chunk_repo
from app.database.repositories import assets as asset_repo
from app.core.logging import get_logger

logger = get_logger(__name__)


def check_disk_headroom(reserved_bytes: int = 0) -> None:
    """Raise InsufficientStorage if the disk under storage_root is at or past
    settings.ingestion_disk_refuse_percent.

    An extraction writes gigabytes (page images, MinerU scratch) onto the
    same disk as Postgres, which PANICs on ENOSPC — that is how the box went
    down on 2026-09-18. Called from check_queue_capacity (so every accept
    path is covered) and again by the worker before it starts, because a
    job accepted at 85% can be reached after the one before it filled the
    disk.
    """
    usage = shutil.disk_usage(settings.storage_root)
    used_percent = round(usage.used * 100 / usage.total)
    if (used_percent >= settings.ingestion_disk_refuse_percent
            or usage.used + reserved_bytes >= usage.total * settings.ingestion_disk_refuse_percent / 100
            or usage.free - reserved_bytes < settings.ingestion_min_free_gb * 1024**3):
        raise InsufficientStorage(used_percent, settings.ingestion_disk_refuse_percent)


async def check_queue_capacity(session: AsyncSession, user_id=None) -> None:
    """Raise TooManyQueuedJobs if the ingestion queue is at its ceiling.

    Celery runs this box's extraction pipeline at --concurrency=1 (see
    docker-compose.prod.yml), so an unbounded number of accepted-but-not-yet-
    processed jobs would just grow disk/DB rows without bound under a real
    burst. Call this BEFORE any destructive work (writing a file, deleting a
    paper's existing chunks for a re-ingest) — every caller does real I/O
    right after creating the job row, so checking any later than "first
    thing in the request" would leave a half-done upload or a wiped paper
    behind on rejection.
    """
    check_disk_headroom()
    result = await session.execute(
        text("""
            SELECT COUNT(*) FROM ingestion_jobs
            WHERE status NOT IN ('complete', 'failed')
        """)
    )
    count = result.scalar_one()
    reservation = session.info.get('upload_reservation')
    reserved = await session.scalar(text("""SELECT count(*) FROM upload_reservations
        WHERE expires_at>clock_timestamp() AND new_job
        AND id IS DISTINCT FROM CAST(:token AS uuid)"""), {'token':reservation})
    count += reserved
    if count >= settings.max_queued_ingestion_jobs:
        raise TooManyQueuedJobs(count, settings.max_queued_ingestion_jobs)
    if user_id is not None:
        user_count = await session.scalar(text("""SELECT COUNT(*) FROM ingestion_jobs j
            JOIN documents d ON d.id=j.document_id WHERE d.user_id=:user
            AND j.status NOT IN ('complete','failed')"""), {"user":user_id})
        user_count += await session.scalar(text("""SELECT count(*) FROM upload_reservations
            WHERE expires_at>clock_timestamp() AND new_job AND user_id=:user
            AND id IS DISTINCT FROM CAST(:token AS uuid)"""), {'user':user_id,'token':reservation})
        if user_count >= settings.max_queued_jobs_per_user:
            from app.services.upload_admission import retry_after
            raise UploadAdmissionError('user_queue_full',429,retry_after(user_count))



async def _reserve_queue_capacity(session: AsyncSession, user_id=None) -> None:
    """Serialize the count-and-insert invariant for one transaction.

    PostgreSQL advisory transaction locks need no schema row and are released
    automatically on commit or rollback. The job insert immediately follows
    while the lock is held, so concurrent requests cannot all pass a stale
    count and then enqueue beyond the configured ceiling.
    """
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext('9xaipal:ingestion_queue'))"))
    reservation = session.info.get('upload_reservation')
    if reservation:
        row = (await session.execute(text('SELECT new_job FROM upload_reservations WHERE id=:id AND expires_at>clock_timestamp() FOR UPDATE'), {'id':reservation})).first()
        if not row:
            raise UploadAdmissionError('service_unavailable',503,120)
        if not row[0]:
            # This reservation permits identity verification only.
            session.info.pop('upload_reservation', None)
            await check_queue_capacity(session, user_id=user_id)
            raise UploadAdmissionError('queue_full',429,120)
    await check_queue_capacity(session, user_id=user_id)
    if reservation:
        await session.execute(text('DELETE FROM upload_reservations WHERE id=:id'), {'id':reservation})


async def count_import(session: AsyncSession, user_id) -> None:
    """The daily ceiling on documents sent to extraction. Counted last, when nothing else can refuse the job."""
    created_at = await session.scalar(text("SELECT created_at FROM users WHERE id=:id"), {"id": user_id})
    if not await quota.take("imports", user_id, created_at=created_at):
        raise UploadAdmissionError("daily_limit", 429, quota.seconds_to_midnight())


async def create_ingestion_job(session: AsyncSession, document_id: UUID) -> dict:
    """Atomically reserve queue capacity and create a new ingestion job.

    Callers must commit this session only after this function returns. The
    advisory lock stays held until then, covering both the count and insert.
    """
    user_id = await session.scalar(text('SELECT user_id FROM documents WHERE id=:id'), {'id':document_id})
    await _reserve_queue_capacity(session, user_id=user_id)
    # Same lock: two re-extract clicks cannot both see "no active job".
    active = (
        await session.execute(
            text("""
                SELECT status FROM ingestion_jobs
                WHERE document_id = :id AND status NOT IN ('complete', 'failed')
                LIMIT 1
            """),
            {"id": document_id},
        )
    ).scalar_one_or_none()
    if active is not None:
        raise JobAlreadyActive(str(document_id), active)
    await count_import(session, user_id)
    result = await session.execute(
        text("""
            INSERT INTO ingestion_jobs (document_id, status, progress_updated_at)
            VALUES (:document_id, 'queued', clock_timestamp())
            RETURNING id, document_id, status, created_at
        """),
        {"document_id": document_id},
    )
    return dict(result.mappings().one())


async def update_job_status(
    session: AsyncSession,
    job_id: UUID,
    status: str,
    *,
    error_message: Optional[str] = None,
    error_code: Optional[str] = None,
) -> None:
    """Update ingestion job status."""
    sets = ["status = :status", "progress_updated_at = clock_timestamp()"]
    params: dict = {"id": job_id, "status": status}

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

    await session.execute(
        text(f"UPDATE ingestion_jobs SET {', '.join(sets)} WHERE id = :id"),
        params,
    )


async def requeue_failed_job(session: AsyncSession, job_id: UUID) -> dict:
    """Requeue one failed job, reusing its document and clearing stale errors."""
    owner = (await session.execute(text('SELECT d.user_id,d.id AS document_id FROM documents d JOIN ingestion_jobs j ON j.document_id=d.id WHERE j.id=:id'), {'id':job_id})).mappings().first()
    if not owner:
        raise ValueError('ingestion job no longer exists')
    # A sweeper never kills a live task. Refuse a manual retry until both
    # PDF execution and article ownership locks have actually been released.
    for identity in (f'ingestion:{job_id}', f'article:{owner["document_id"]}'):
        key=int.from_bytes(hashlib.sha256(identity.encode()).digest()[:8],'big',signed=True)
        locked=await session.scalar(text('SELECT pg_try_advisory_xact_lock(:key)'), {'key':key})
        if not locked:
            raise JobAlreadyActive(str(owner['document_id']),'running')
    await _reserve_queue_capacity(session, user_id=owner['user_id'])
    result = await session.execute(text("""
        UPDATE ingestion_jobs
        SET status='queued', progress_updated_at=clock_timestamp(), error_code=NULL, error_message=NULL,
            started_at=NULL, completed_at=NULL, progress_fraction=NULL,
            created_at=NOW(), execution_generation=execution_generation+1,
            execution_state='pending', execution_task_id=NULL,
            execution_result=NULL, execution_error=NULL,
            claim_token=NULL, claim_expires_at=NULL
        WHERE id=:id AND status='failed'
        RETURNING id, document_id, status, created_at, execution_generation
    """), {"id": job_id})
    row = result.mappings().first()
    if not row:
        raise ValueError("only a failed ingestion job can be requeued")
    await count_import(session, owner['user_id'])     # it is extracted again, so it counts as an upload
    return dict(row)


async def persist_arabic_writing_style_confirmation(
    session: AsyncSession,
    document_id: UUID,
    writing_style: str,
) -> None:
    """Persist a user's Arabic style choice inside the caller's transaction.

    The document row is locked and owner-checked by the endpoint. Preserve a
    previously verified mixed-language classification; otherwise this Arabic
    confirmation establishes Arabic as the document language. Human-confirmed
    metadata must not retain a model confidence score as if the model made the
    final decision.
    """
    if writing_style not in {"printed", "handwritten"}:
        raise ValueError("writing_style must be printed or handwritten")

    result = await session.execute(
        text("SELECT detected_language FROM documents WHERE id=:id"),
        {"id": document_id},
    )
    row = result.mappings().first()
    if not row:
        raise ValueError("document does not exist")
    existing_language = str(row.get("detected_language") or "").lower()
    language = existing_language if existing_language == "mixed" else "arabic"

    await session.execute(
        text(
            "UPDATE documents SET detected_language=:language, "
            "detected_writing_style=:writing_style, text_direction='rtl', "
            "classifier_model=NULL, classification_confidence=NULL, "
            "classification_source='user_confirmed', updated_at=NOW() WHERE id=:id"
        ),
        {
            "language": language,
            "writing_style": writing_style,
            "id": document_id,
        },
    )


async def store_chunks(
    session: AsyncSession,
    document_id: UUID,
    chunks: list[dict],
) -> list[dict]:
    """Store ordered chunks for a document transactionally.

    Strips non-persisted helper fields (e.g. ``image_refs``) before insertion.
    """
    _PERSIST_FIELDS = {
        "document_id", "sequence_id", "parent_sequence_id", "chunk_type",
        "heading_path", "markdown", "plain_text", "page_start", "page_end",
        "bbox_json", "token_count", "table_json",
    }
    payload = []
    for chunk in chunks:
        chunk["document_id"] = document_id
        payload.append({k: v for k, v in chunk.items() if k in _PERSIST_FIELDS})
    return await chunk_repo.create_chunks(session, payload)


async def mark_document_complete(
    session: AsyncSession,
    document_id: UUID,
    page_count: Optional[int] = None,
) -> None:
    """Mark document as complete."""
    await doc_repo.update_document_status(
        session, document_id, "complete", page_count=page_count
    )
    logger.info(f"Document {document_id} marked complete")


async def mark_document_failed(
    session: AsyncSession,
    document_id: UUID,
    error_message: str,
) -> None:
    """Mark document as failed."""
    await doc_repo.update_document_status(
        session, document_id, "failed", error_message=error_message
    )
    logger.error(f"Document {document_id} failed: {error_message}")
