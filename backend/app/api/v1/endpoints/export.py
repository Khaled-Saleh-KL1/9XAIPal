"""Export a user's library or selected papers as BibTeX, Markdown, Anki
flashcards, or CSV. The POST path is synchronous; the frontend shows a
waiting/progress screen while the authenticated response is being built.
"""

import asyncio
import re
from contextlib import asynccontextmanager
from typing import Literal, Optional
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, get_current_user
from app.core.logging import get_logger
from app.database.repositories import documents as doc_repo
from app.database.repositories import notes as note_repo
from app.database.repositories import personal as personal_repo
from app.search.semantic_scholar_client import match_reference, Unresolved
from app.services.export import (
    markdown_filename, to_anki_tsv, to_bibtex, to_library_csv, to_markdown_note, to_markdown_zip,
)

logger = get_logger(__name__)
router = APIRouter()

# An export is built in memory, so the notes that go into one have a ceiling, and only two are built at a time.
MAX_EXPORT_NOTE_BYTES = 50 * 1024 * 1024
_exports = asyncio.Semaphore(2)


@asynccontextmanager
async def _export_turn(db: AsyncSession):
    """One of the two places for building an export out of notes. Not for the lists that wait on Semantic Scholar."""
    await db.commit()                 # hold no database connection while waiting
    try:
        async with asyncio.timeout(30):
            await _exports.acquire()
    except TimeoutError:
        raise HTTPException(503, "The server is busy exporting. Please try again in a moment.",
                            headers={"Retry-After": "10"}) from None
    try:
        yield
    finally:
        _exports.release()


async def _check_note_size(session: AsyncSession, documents: list[dict]) -> None:
    size = await session.scalar(text("""
        SELECT coalesce((SELECT sum(octet_length(n::text)) FROM paper_notes n WHERE n.document_id = ANY(:ids)), 0)
             + coalesce((SELECT sum(octet_length(p::text)) FROM personal_notes p WHERE p.document_id = ANY(:ids)), 0)
    """), {"ids": [doc["id"] for doc in documents]})
    if size > MAX_EXPORT_NOTE_BYTES:
        raise HTTPException(413, "These notes are too large to export at once. Select fewer papers.")


class ExportRequest(BaseModel):
    """The selected export format and optional paper scope.

    An empty document_ids list deliberately means the whole library. The
    frontend normally sends explicit IDs after the user checks Select all,
    while this default keeps the API useful for scripted callers too.
    """

    format: Literal["bibtex", "markdown", "anki", "csv"]
    document_ids: list[UUID] = Field(default_factory=list)


async def _selected_documents(
    session: AsyncSession, user_id: UUID, document_ids: list[UUID]
) -> list[dict]:
    documents = await doc_repo.list_all_documents_for_export(session, user_id)
    if not document_ids:
        return documents

    requested = {str(document_id) for document_id in document_ids}
    selected = [doc for doc in documents if str(doc["id"]) in requested]
    if len({str(doc["id"]) for doc in selected}) != len(requested):
        raise HTTPException(status_code=404, detail="One or more selected papers were not found")
    return selected


def _notes_for_documents(notes: list[dict], documents: list[dict]) -> list[dict]:
    selected_ids = {str(doc["id"]) for doc in documents}
    return [note for note in notes if str(note["document_id"]) in selected_ids]


async def _resolve_pending(session: AsyncSession, documents: list[dict]) -> None:
    """Fill in resolved_authors/resolved_year for every document not yet
    permanently resolved, in place — the same lazy-resolve-on-use pattern
    GET /references/{n}/resolve already uses for a citation, just triggered
    by an export instead of a chip being opened.

    ⚠ Skips only 'resolved' and 'no_match' — both are a completed lookup.
    'unavailable' (no key, rate-limited, network error) is retried on every
    export rather than skipped: the whole point of not caching it as final
    is that adding the key, or waiting out the rate limit, should turn it
    into a real answer on the next attempt, not require some other trigger.
    Caught here after getting this exact check backwards once already in
    the sibling citation-resolve endpoint (chunks.py::resolve_reference).

    Bounded by the caller's own library, not a queue: a personal research
    library runs to dozens or low hundreds of papers, not thousands, so one
    call per unresolved paper per export is the right cost — permanently
    resolved papers (the common case after the first export) cost nothing.
    """
    for doc in documents:
        if doc.get("self_resolve_status") in ("resolved", "no_match"):
            continue
        title = (doc.get("title") or doc.get("original_filename") or "").strip()
        if not title:
            await doc_repo.save_self_resolution(session, doc["id"], status="no_match")
            doc["self_resolve_status"] = "no_match"
            continue
        result = await match_reference(title)
        if isinstance(result, Unresolved):
            await doc_repo.save_self_resolution(session, doc["id"], status=result.value)
            doc["self_resolve_status"] = result.value
            continue
        await doc_repo.save_self_resolution(
            session, doc["id"], status="resolved", authors=result.authors or None, year=result.year,
        )
        doc["self_resolve_status"] = "resolved"
        doc["resolved_authors"] = result.authors or None
        doc["resolved_year"] = result.year
    await session.commit()


@router.post("")
async def export_selected(
    payload: ExportRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Export either the checked papers or the whole library.

    Keeping one POST endpoint gives the browser a reliable authenticated
    response body instead of navigating to a URL that may render a 401/500
    response as a blank page. The legacy GET endpoints below remain available
    for existing integrations.
    """
    documents = await _selected_documents(db, current_user["id"], payload.document_ids)

    if payload.format == "bibtex":
        await _resolve_pending(db, documents)
        return _attachment(to_bibtex(documents), "library.bib", "application/x-bibtex")

    if payload.format == "csv":
        await _resolve_pending(db, documents)
        return _attachment(to_library_csv(documents), "library.csv", "text/csv")

    async with _export_turn(db):
        await _check_note_size(db, documents)
        ids = [doc["id"] for doc in documents]
        qa_notes = await note_repo.list_all_notes_for_user(db, current_user["id"], ids)
        if payload.format == "anki":
            tsv = to_anki_tsv(_notes_for_documents(qa_notes, documents))
            if not tsv:
                # A 0-byte flashcards.txt downloading silently is not an export,
                # it is a mystery. Say what would make cards exist.
                raise HTTPException(
                    status_code=422,
                    detail="No flashcards to export: none of the selected papers have Q&A notes yet. "
                           "Ask questions in the reader and each answer becomes a card.",
                )
            return _attachment(tsv, "flashcards.txt", "text/plain")

        personal_notes = await personal_repo.list_all_personal_notes_for_user(db, current_user["id"], ids)
        notes_by_doc: dict[str, list[dict]] = {}
        for note in _notes_for_documents(qa_notes, documents):
            notes_by_doc.setdefault(str(note["document_id"]), []).append(note)
        personal_by_doc: dict[str, list[dict]] = {}
        for note in _notes_for_documents(personal_notes, documents):
            personal_by_doc.setdefault(str(note["document_id"]), []).append(note)

        # One paper -> the .md itself. A ZIP that has to be opened to reach the
        # single file inside it is friction with no benefit; the container only
        # earns its place once there is more than one file to hold.
        if len(documents) == 1:
            doc = documents[0]
            doc_id = str(doc["id"])
            return _attachment(
                to_markdown_note(doc, notes_by_doc.get(doc_id, []), personal_by_doc.get(doc_id, [])),
                markdown_filename(doc),
                "text/markdown",
            )
        return _attachment(
            to_markdown_zip(documents, notes_by_doc, personal_by_doc),
            "notes.zip",
            "application/zip",
        )


def _attachment(content: str | bytes, filename: str, media_type: str) -> Response:
    if filename.isascii():
        content_disposition = f'attachment; filename="{filename}"'
    else:
        stem, separator, extension = filename.rpartition(".")
        if not separator:
            stem, extension = filename, ""
        ascii_stem = stem.encode("ascii", "ignore").decode("ascii")
        ascii_stem = re.sub(r"[^A-Za-z0-9_-]+", "-", ascii_stem).strip("-_") or "export"
        ascii_extension = re.sub(r"[^A-Za-z0-9]+", "", extension.encode("ascii", "ignore").decode("ascii"))
        fallback = ascii_stem + (f".{ascii_extension}" if ascii_extension else "")
        encoded_filename = quote(filename, safe="!#$&+-.^_`|~")
        content_disposition = (
            f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{encoded_filename}'
        )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": content_disposition},
    )


@router.get("/bibtex")
async def export_bibtex(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """The whole library as a .bib file. Resolves any not-yet-resolved
    paper against Semantic Scholar first (see _resolve_pending) — quality
    improves automatically once SEMANTIC_SCHOLAR_API_KEY is configured,
    with no export-side change needed."""
    documents = await doc_repo.list_all_documents_for_export(db, current_user["id"])
    await _resolve_pending(db, documents)
    return _attachment(to_bibtex(documents), "library.bib", "application/x-bibtex")


@router.get("/notes.zip")
async def export_notes_markdown(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Every paper's notes as Markdown, one file per paper, zipped."""
    documents = await doc_repo.list_all_documents_for_export(db, current_user["id"])
    async with _export_turn(db):
        return await _notes_zip(db, current_user, documents)


async def _notes_zip(db: AsyncSession, current_user: dict, documents: list[dict]) -> Response:
    await _check_note_size(db, documents)
    qa_notes = await note_repo.list_all_notes_for_user(db, current_user["id"])
    personal_notes = await personal_repo.list_all_personal_notes_for_user(db, current_user["id"])

    notes_by_doc: dict[str, list[dict]] = {}
    for n in qa_notes:
        notes_by_doc.setdefault(str(n["document_id"]), []).append(n)
    personal_by_doc: dict[str, list[dict]] = {}
    for n in personal_notes:
        personal_by_doc.setdefault(str(n["document_id"]), []).append(n)

    zip_bytes = to_markdown_zip(documents, notes_by_doc, personal_by_doc)
    return _attachment(zip_bytes, "notes.zip", "application/zip")


@router.get("/anki.txt")
async def export_anki(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Every Q&A note as an Anki-importable tab-separated file. Personal
    notes are not included — see to_anki_tsv's own docstring."""
    documents = await doc_repo.list_all_documents_for_export(db, current_user["id"])
    async with _export_turn(db):
        await _check_note_size(db, documents)
        qa_notes = await note_repo.list_all_notes_for_user(db, current_user["id"])
        return _attachment(to_anki_tsv(qa_notes), "flashcards.txt", "text/plain")


@router.get("/library.csv")
async def export_library_csv(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """The library index as a spreadsheet: one row per paper."""
    documents = await doc_repo.list_all_documents_for_export(db, current_user["id"])
    await _resolve_pending(db, documents)
    return _attachment(to_library_csv(documents), "library.csv", "text/csv")
