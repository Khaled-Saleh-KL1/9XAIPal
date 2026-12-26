"""Document service: lifecycle operations."""

import shutil
from uuid import UUID
from pathlib import Path
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import UploadAdmissionError
from app.core.config import settings
from app.core.paths import documents_dir
from app.database.repositories import documents as doc_repo


# One lock per reader, so two documents added at once cannot both take the last space.
STORAGE_LOCK_SQL = text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))")
STORAGE_USED_SQL = "SELECT coalesce(sum(file_size_bytes),0) FROM documents WHERE user_id=:user"


def check_storage_room(used: int, incoming: int) -> None:
    """An article's size is not known when it is added, so it is refused only once the storage is full; the real
    size is checked when a link turns out to be a PDF (pipeline_sync._commit_url_pdf)."""
    if settings.user_storage_max_mb and used + max(incoming, 1) > settings.user_storage_max_mb * 1024**2:
        raise UploadAdmissionError("user_storage_full", 413, 3600)


async def create_document(
    session: AsyncSession,
    *,
    user_id: UUID,
    filename: str,
    original_filename: str,
    file_size_bytes: Optional[int] = None,
    doc_kind: str = "paper",
    source_url: Optional[str] = None,
    title: Optional[str] = None,
) -> dict:
    """Create a document record (``title`` when the display name is already known), if the reader has room."""
    if settings.user_storage_max_mb:
        await session.execute(STORAGE_LOCK_SQL, {"key": f"storage:{user_id}"})
        used = await session.scalar(text(STORAGE_USED_SQL), {"user": user_id})
        check_storage_room(used, file_size_bytes or 0)
    return await doc_repo.create_document(
        session,
        user_id=user_id,
        filename=filename,
        original_filename=original_filename,
        file_size_bytes=file_size_bytes,
        doc_kind=doc_kind,
        source_url=source_url,
        title=title,
    )


async def get_document(session: AsyncSession, document_id: UUID, user_id: UUID) -> Optional[dict]:
    """Get a document by ID, scoped to its owner."""
    return await doc_repo.get_document(session, document_id, user_id)


async def list_documents(
    session: AsyncSession, user_id: UUID, limit: int = 50, offset: int = 0
) -> list[dict]:
    """List this user's documents."""
    return await doc_repo.list_documents(session, user_id, limit=limit, offset=offset)


async def count_documents(session: AsyncSession, user_id: UUID) -> int:
    """Total number of documents this user owns (across all pages)."""
    return await doc_repo.count_documents(session, user_id)


async def rename_document(
    session: AsyncSession, document_id: UUID, user_id: UUID, title: Optional[str]
) -> Optional[dict]:
    """Rename a document and return its fresh row, or None if it is gone (or not owned).

    An empty or whitespace-only title clears the override rather than storing
    a blank one: a paper whose name renders as nothing is worse than one still
    called by its filename.
    """
    clean = (title or "").strip() or None
    if not await doc_repo.set_document_title(session, document_id, user_id, clean):
        return None
    return await doc_repo.get_document(session, document_id, user_id)


async def set_document_done(
    session: AsyncSession,
    document_id: UUID,
    user_id: UUID,
    done: bool,
    folder: Optional[str],
) -> Optional[dict]:
    """Shelve a document as done / bring it back, and return its fresh row,
    or None if it is gone (or not owned).

    A blank folder means the top of the Done area, the same way a blank
    title means "no override" in rename_document.
    """
    clean_folder = (folder or "").strip() or None
    if not await doc_repo.set_document_done(session, document_id, user_id, done, clean_folder):
        return None
    return await doc_repo.get_document(session, document_id, user_id)


async def rename_done_folder(
    session: AsyncSession, user_id: UUID, from_name: str, to: str
) -> int:
    """Rename a Done-area folder; returns how many documents it held."""
    return await doc_repo.rename_done_folder(
        session, user_id, from_name.strip(), to.strip()
    )




async def delete_document(session: AsyncSession, document_id: UUID, user_id: UUID) -> Optional[dict]:
    """Delete a document row (cascades to chunks, embeddings, assets, turns).

    Returns the deleted document's metadata so the caller can clean up
    on-disk artefacts (raw PDFs, MinerU output, extracted images). Returns
    ``None`` if the document does not exist (or isn't owned by this user).
    """
    doc = await doc_repo.get_document(session, document_id, user_id)
    if not doc:
        return None
    deleted = await doc_repo.delete_document(session, document_id, user_id)
    return doc if deleted else None
