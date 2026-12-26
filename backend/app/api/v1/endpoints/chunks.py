"""Chunk endpoints: sequential reading by sequence_order."""

import asyncio
import json
import re
from uuid import UUID, uuid4
from pathlib import Path, PurePosixPath

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import quota
from app.api.deps import get_db, get_current_user
from app.api.arabic_status import document_error_fields
from app.core.logging import get_logger
from app.core.paths import documents_dir, images_dir
from app.api.errors import ChunkNotFound, DocumentNotFound
from app.schemas.references import ReferenceEntry, ReferenceListResponse, AddReferenceResponse, FindReferenceResponse
from app.services import chunks as chunk_service
from app.services import documents as doc_service
from app.services.outline import heading_level
from app.services import book_outline
from app.services import original_pdfs
from app.services.references import extract_author_year, parse_references_with_style, title_candidates
from app.services.reference_finder import canonical_pdf_url, find_pdf_on_web
from app.services.ingestion import create_ingestion_job, update_job_status as update_job_status_svc
from app.search.semantic_scholar_client import match_reference, Unresolved
from app.core import pacer
from app.database.connection import async_session_factory
from app.database.repositories import chunks as chunk_repo
from app.database.repositories import figure_descriptions as fig_desc_repo
from app.database.repositories import paper_references as ref_repo
from app.database.repositories.documents import get_document_by_source_url, update_document_status as update_doc_status_repo
from app.workers.tasks import process_article_ingestion

logger = get_logger(__name__)

router = APIRouter()


def _serialize_sse_event(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@router.get("/{paper_id}/chunks")
async def list_chunks(
    paper_id: UUID,
    limit: int = 100,
    offset: int = 0,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """List chunks for a paper (paginated) and report the true total."""
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    chunks = await chunk_service.get_document_chunks(db, paper_id, limit, offset)
    total = await chunk_repo.count_document_chunks(db, paper_id)
    return {
        "chunks": chunks,
        "paper_id": str(paper_id),
        "total": total,
    }


def _shape_chunk_for_reader(chunk: dict, image_url: str | None) -> dict:
    """Shape a chunk row for the reader given its (already resolved) image URL."""
    return {
        "id": str(chunk["id"]),
        "paper_id": str(chunk["document_id"]),
        "sequence_order": chunk["sequence_id"],
        "content_markdown": chunk["markdown"],
        "structural_type": chunk["chunk_type"],
        "plain_text": chunk["plain_text"],
        "page_start": chunk.get("page_start"),
        "page_end": chunk.get("page_end"),
        "heading_path": chunk.get("heading_path"),
        "image_url": image_url,
        "image_refs": chunk.get("image_refs") or [],
    }


async def _serialize_chunk(db: AsyncSession, chunk: dict) -> dict:
    """Shape a single chunk row for the reader, attaching its image URL if any.

    See asset_repo.resolve_asset_url for what file_path can be.
    """
    from app.database.repositories import assets as asset_repo
    assets = await asset_repo.get_assets_for_chunk(db, chunk["id"])
    image_url = None
    if assets:
        for a in assets:
            if a.get("asset_type") == "image":
                image_url = asset_repo.resolve_asset_url(
                    chunk["document_id"], a["file_path"]
                )
                break

    return _shape_chunk_for_reader(chunk, image_url)


@router.get("/{paper_id}/document")
async def get_full_document(
    paper_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Return every block of the paper, in reading order, in ONE response.

    This is what the article reader loads. The old reader walked
    ``/chunks/after/{seq}`` once per chunk — a 105-chunk paper cost 105
    sequential round-trips before a single word appeared. Here the chunks and
    all their image assets are fetched in two queries and joined in memory.

    ``outline`` is the heading spine, which the reader uses for the section
    rail and the agent uses as its map of the document.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    chunks = await chunk_repo.get_all_document_chunks(db, paper_id)

    from app.database.repositories import assets as asset_repo
    assets = await asset_repo.get_assets_for_chunks(db, [c["id"] for c in chunks])
    by_chunk: dict = {}
    for a in assets:
        by_chunk.setdefault(a["chunk_id"], []).append(a)

    blocks = []
    outline = []
    for c in chunks:
        chunk_assets = by_chunk.get(c["id"], [])
        image_url = next(
            (
                asset_repo.resolve_asset_url(paper_id, a["file_path"])
                for a in chunk_assets
                if a.get("asset_type") == "image" and a.get("file_path")
            ),
            None,
        )
        blocks.append({
            "id": str(c["id"]),
            "sequence_order": c["sequence_id"],
            "structural_type": c["chunk_type"],
            "content_markdown": c["markdown"],
            "plain_text": c["plain_text"],
            "heading_path": c.get("heading_path"),
            "page_start": c.get("page_start"),
            "page_end": c.get("page_end"),
            "table_json": c.get("table_json"),
            "image_url": image_url,
        })
        if c["chunk_type"] == "heading":
            text = (c.get("plain_text") or "").strip()
            outline.append({
                "sequence_order": c["sequence_id"],
                "text": text,
                # ⚠ Not len(heading_path). MinerU flattens every section to
                # depth 2, so that number cannot tell "3" from "3.1" and the
                # contents render as one flat column. See services/outline.py.
                "level": heading_level(text, len(c.get("heading_path") or [])),
            })

    return {
        "paper_id": str(paper_id),
        # A rename wins over the filename here too — the reader's title bar
        # showing "2608.09888v1" while the library shows the real name would
        # read as two different documents.
        "title": (doc.get("title") or "").strip()
                 or (doc.get("original_filename") or "").rsplit(".", 1)[0],
        "doc_kind": doc.get("doc_kind"),
        "status": doc.get("status"),
        **document_error_fields(doc),
        "page_count": doc.get("page_count"),
        "extractor": doc.get("extractor"),
        "detected_language": doc.get("detected_language"),
        "detected_writing_style": doc.get("detected_writing_style"),
        "text_direction": doc.get("text_direction"),
        "classifier_model": doc.get("classifier_model"),
        "classification_confidence": doc.get("classification_confidence"),
        "classification_source": doc.get("classification_source"),
        "ocr_provider_summary": doc.get("ocr_provider_summary"),
        # Where a row that arrived as a URL came from. NULL for anything
        # uploaded as a file. Set on doc_kind='article' (no raw PDF behind
        # it, so /raw has nothing to fall back to) and also on a
        # doc_kind='paper' row imported from a PDF link, which does have
        # one — see pipeline_sync._adopt_pdf_from_url.
        "source_url": doc.get("source_url"),
        # See its column comment in schema.sql. Always TRUE now (the
        # reader's switch is gone); still sent so older clients keep working.
        "strict_scope": doc.get("strict_scope", True),
        "blocks": blocks,
        "outline": outline,
        "total": len(blocks),
    }


@router.get("/{paper_id}/chunks/after/{sequence_order}")
async def get_chunk_after_sequence(
    paper_id: UUID,
    sequence_order: int,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Fetch the next chunk whose sequence_id is strictly greater than the given one.

    The reader advances with this rather than guessing ``seq + 1`` so a gap in
    the sequence numbers (e.g. a dropped block from an older ingest) can never
    silently truncate a paper. Pass ``0`` to get the very first chunk.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    chunk = await chunk_repo.get_next_chunk(db, paper_id, sequence_order)
    if not chunk:
        raise ChunkNotFound(f"No chunk after sequence_order={sequence_order}")
    return await _serialize_chunk(db, chunk)


# ⚠ Must be registered before /{paper_id}/chunks/{sequence_order}: that route's
# path parameter has no `:int` converter, so a plain string route registered
# after it would never be reached — "range" would match {sequence_order} first
# and fail int validation with a 422 instead of hitting this route.
@router.get("/{paper_id}/chunks/range")
async def get_chunks_range(
    paper_id: UUID,
    after: int,
    limit: int = 500,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Bulk, gap-tolerant fetch of every chunk after `after`, up to `limit`.

    Same identical bug get_full_document's docstring describes for the
    article reader: the book reader used to fast-forward to a saved position
    by calling /chunks/after/{seq} once per chunk — hundreds of sequential
    round trips to restore a deep chapter. This does it in one query, batching
    image-asset lookups the same way get_full_document does.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    limit = max(1, min(limit, 2000))
    chunks = await chunk_repo.get_chunks_after(db, paper_id, after, limit=limit)

    from app.database.repositories import assets as asset_repo
    assets = await asset_repo.get_assets_for_chunks(db, [c["id"] for c in chunks])
    by_chunk: dict = {}
    for a in assets:
        by_chunk.setdefault(a["chunk_id"], []).append(a)

    result = []
    for c in chunks:
        image_url = next(
            (
                asset_repo.resolve_asset_url(paper_id, a["file_path"])
                for a in by_chunk.get(c["id"], [])
                if a.get("asset_type") == "image" and a.get("file_path")
            ),
            None,
        )
        result.append(_shape_chunk_for_reader(c, image_url))

    return {"chunks": result, "paper_id": str(paper_id)}


def _local_asset_file(file_path: str) -> Path | None:
    """Resolve a database-backed asset below images_dir without path escapes."""
    if file_path.startswith(("http://", "https://")):
        return None
    relative = PurePosixPath(file_path)
    if relative.is_absolute() or any(part in ("", ".", "..") for part in relative.parts):
        return None

    root = images_dir().resolve()
    candidate = (root / Path(*relative.parts)).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


@router.get("/{paper_id}/assets/{asset_path:path}")
async def get_paper_asset(
    paper_id: UUID,
    asset_path: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Serve one extracted paper asset after document ownership verification."""
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    from app.database.repositories import assets as asset_repo

    if not await asset_repo.file_path_belongs_to_document(db, asset_path, paper_id):
        raise DocumentNotFound(str(paper_id))

    path = _local_asset_file(asset_path)
    if path is None or not path.is_file():
        raise DocumentNotFound(str(paper_id))
    return FileResponse(path=str(path))


@router.get("/{paper_id}/chunks/{sequence_order}")
async def get_chunk_by_sequence(
    paper_id: UUID,
    sequence_order: int,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Fetch the single structural chunk at the given sequence_order."""
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    chunk = await chunk_repo.get_chunk_by_sequence(db, paper_id, sequence_order)
    if not chunk:
        raise ChunkNotFound(f"No chunk at sequence_order={sequence_order}")
    return await _serialize_chunk(db, chunk)


# A heading that is really a figure/table caption MinerU mislabelled. These
# are never chapters, and on a figure-heavy book they can outnumber the real
# ones — 6 of 18 on the book this filter was written against.
_CAPTION_HEADING = re.compile(
    r"^\s*(?:(FIGURE|FIG\.?|TABLE|CHART|EXHIBIT|PLATE|BOX)\s*[\dIVXA-E]"
    r"|(?:الشكل|شكل|الجدول|جدول)\s*[0-9\u0660-\u0669\u06F0-\u06F9])",
    re.IGNORECASE,
)


def _is_plausible_chapter_heading(text: str) -> bool:
    """Reject headings that cannot be a chapter opening.

    Deliberately conservative — it only removes things that are *structurally*
    not chapters, never anything judged on topic or style:

    * figure/table captions (see `_CAPTION_HEADING`),
    * ornamental dividers with no words at all ("* * *", "---"),
    * speech attributions, which a layout extractor reads as headings because
      they sit alone on their own line ("Ben laughed:", "Dirk responded:").
    """
    t = (text or "").strip()
    if not t:
        return False
    if _CAPTION_HEADING.match(t):
        return False
    # Markdown escaping survives extraction, so strip it before deciding a
    # divider has no words: "\\* \\* \\*" is punctuation, not a title.
    # A Unicode letter/digit, not just ASCII — an Arabic (or other
    # non-Latin-script) chapter title has no ASCII letters at all and was
    # being rejected here as an "ornamental divider", leaving Arabic books
    # with no chapter list at all.
    if not re.search(r"[^\W_]", t.replace("\\", "")):
        return False
    if t.endswith(":") and len(t.split()) <= 6:
        return False
    return True


@router.get("/{paper_id}/chapters")
async def list_chapters(
    paper_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Chapter boundaries for the reader's "Book" mode.

    Prefers the PDF's own embedded outline (the publisher's bookmark tree) and
    falls back to deriving them from extracted headings only when the file has
    none. See `services/book_outline.py` for why that order matters — heading
    levels from a layout extractor are not a reliable chapter signal.

    Each chapter is a `[start_sequence, end_sequence]` range the reader pages
    within. `source` says which mechanism produced the list, so a surprising
    contents panel can be diagnosed without re-deriving it by hand.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    lo, hi = await chunk_repo.get_sequence_bounds(db, paper_id)
    if hi == 0:
        return {"paper_id": str(paper_id), "doc_kind": doc.get("doc_kind"),
                "source": "none", "chapters": []}

    chapters: list[dict] = []
    source = "headings"

    # ── Preferred: the PDF's embedded outline ──────────────────────────────
    filename = doc.get("filename")
    if filename:
        # ⚠ Off the event loop. Opening and walking a PDF's outline tree is
        # native-extension CPU + disk I/O, same cost class as the cover
        # endpoint's page rasterization (see documents.py) — inline here it
        # would stall every other request for its duration on each book-open.
        def _read_outline():
            with original_pdfs.local_copy(paper_id, documents_dir() / filename) as source_pdf:
                return book_outline.read_pdf_outline(source_pdf) if source_pdf is not None else []

        entries = await run_in_threadpool(_read_outline)
        if len(entries) >= 2:
            page_starts = await chunk_repo.get_page_starts(db, paper_id)
            # Subtitles merged into their chapter, then only the chapter
            # level of the tree — see book_outline.chapter_entries for why
            # the whole outline is not a chapter list.
            candidate = book_outline.outline_to_chapters(
                book_outline.chapter_entries(book_outline.collapse_outline(entries)),
                page_starts, lo, hi,
            )
            # One entry is not a table of contents — it is the title bookmark of
            # a file whose outline was never filled in. Fall through to headings.
            if len(candidate) >= 2:
                chapters = candidate
                source = "pdf_outline"

    # ── Fallback: derive from extracted headings ───────────────────────────
    if not chapters:
        all_headings = [
            h for h in await chunk_repo.get_chapter_headings(db, paper_id)
            if _is_plausible_chapter_heading(h.get("plain_text") or "")
        ]

        # Pick the chapter level = the shallowest heading level that actually
        # splits the document into 2+ parts. This avoids collapsing to a single
        # "chapter" when MinerU marks the title as the only level-1 heading and
        # the real sections as level-2 (the common case for papers).
        from collections import Counter
        level_counts = Counter(h["level"] for h in all_headings if h.get("level"))
        chapter_level = None
        for lvl in sorted(level_counts):
            if level_counts[lvl] >= 2:
                chapter_level = lvl
                break
        if chapter_level is None and level_counts:
            chapter_level = min(level_counts)  # only single headings exist; use shallowest

        headings = [h for h in all_headings if h.get("level") == chapter_level] if chapter_level else []

        if not headings:
            # No usable headings — present the whole document as one chapter.
            chapters.append({"title": "Full document", "level": 1,
                             "start_sequence": lo, "end_sequence": hi})
        else:
            # Content before the first chapter heading = front matter / preface.
            if headings[0]["sequence_id"] > lo:
                chapters.append({
                    "title": "Front matter",
                    "level": 1,
                    "start_sequence": lo,
                    "end_sequence": headings[0]["sequence_id"] - 1,
                })
            for i, h in enumerate(headings):
                start = h["sequence_id"]
                end = headings[i + 1]["sequence_id"] - 1 if i + 1 < len(headings) else hi
                title = (h.get("plain_text") or "").strip() or f"Chapter {i + 1}"
                chapters.append({"title": title, "level": chapter_level or 1,
                                 "start_sequence": start, "end_sequence": end})

    # Front/back apparatus collapses into one entry at each end, whichever
    # mechanism produced the list — five clicks of Copyright/Dedication in
    # front of a book is noise, not navigation.
    chapters = book_outline.group_matter(chapters)

    for idx, ch in enumerate(chapters):
        ch["index"] = idx
        ch["chunk_count"] = ch["end_sequence"] - ch["start_sequence"] + 1

    return {"paper_id": str(paper_id), "doc_kind": doc.get("doc_kind"),
            "source": source, "chapters": chapters}


def _sequence_for_page(
    page_starts: list[tuple[int, int]],
    sequence_ids: list[int],
    page_count: int,
    page: int,
) -> int | None:
    """Pure decision behind GET /{paper_id}/page-to-sequence, pulled out of
    the endpoint so it's unit-testable without a DB or the FastAPI/ASGI
    stack — same reasoning as _raw_response_kind (documents.py).

    Preferred: the first chunk on or after `page`, the same rule
    book_outline.outline_to_chapters uses to place a bookmark. A page past
    the last chunk lands on the last chunk rather than nowhere — the reader
    asked to go there, not to fail.

    ⚠ Fallback matters as much as the main path: per-chunk page numbers come
    ONLY from content_list.json extraction, so a PDF that fell back to
    markdown chunking carries none at all (see extraction/pipeline_sync.py).
    Returning None there made the whole position sync silently do nothing on
    exactly the documents whose extraction had already degraded once. So
    without page numbers, place the page proportionally through the chunk
    list — chunks are in reading order, so it lands in the right region.

    Indexes into the real sequence id list rather than computing an id:
    sequencing is gap-tolerant, and an id that falls in a hole matches no
    block, which is the same silent no-op by another route.
    """
    if page_starts:
        ordered = sorted(page_starts, key=lambda sp: sp[0])
        return next((s for s, p in ordered if p >= page), ordered[-1][0])

    if not sequence_ids or page_count <= 0:
        return None

    # (page - 1) so page 1 maps to the very start rather than one page in.
    fraction = min(1.0, max(0.0, (page - 1) / page_count))
    return sequence_ids[round(fraction * (len(sequence_ids) - 1))]


@router.get("/{paper_id}/page-to-sequence")
async def page_to_sequence(
    paper_id: UUID,
    page: int,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """The sequence_order the reader should land on for a raw PDF page —
    lets the raw viewer and the structured reader jump to the same position
    in either direction. Same "first chunk on or after this page" rule
    book_outline.outline_to_chapters uses to map a bookmark's page onto a
    chunk; a page past the last chunk lands on the last chunk instead of
    nothing, since the reader asked to go there, not to fail.

    ⚠ Per-chunk page numbers are far from guaranteed: ONLY content_list.json
    extraction records them, so a PDF that fell back to markdown chunking
    has none at all (see extraction/pipeline_sync.py). That case used to
    return null here, which the reader turned into "don't jump anywhere" —
    the sync silently doing nothing on exactly the documents whose
    extraction already degraded once. So when there are no page numbers,
    fall back to how far through the document the page is proportionally:
    approximate, but chunks are in reading order, so it lands in the right
    region instead of at the top.

    Null now only for a document with no chunks at all (still extracting).
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    page_starts = await chunk_repo.get_page_starts(db, paper_id)
    # Only paid for when there are no page numbers to use — see
    # _sequence_for_page, which owns the decision.
    sequence_ids = [] if page_starts else await chunk_repo.get_sequence_ids(db, paper_id)
    return {
        "sequence_order": _sequence_for_page(
            page_starts, sequence_ids, doc.get("page_count") or 0, page,
        )
    }


@router.get("/{paper_id}/pages")
async def page_index(
    paper_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """`(sequence_id, page)` for every block that has a printed page.

    The inverse of `page-to-sequence`, and the source for the page a citation
    chip shows. The article reader does not need it — it already holds the
    whole document — but the book reader loads one chapter's window at a time,
    and the agent it talks to routinely cites a block from a chapter that
    window does not contain. Without this the reader could only label the
    handful of citations that happened to be on screen.

    ⚠ Sent as pairs rather than an object keyed by sequence id: a 600-page book
    is ~3.7k blocks, and JSON object keys would cost roughly twice the bytes
    for the same data. Blocks with no page are omitted entirely, so an empty
    list means "this document has no pages" — which is a real answer (an
    imported article, or a PDF that fell back to markdown chunking), not an
    error, and the reader falls back to block numbers.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    return {"pages": [list(pair) for pair in await chunk_repo.get_page_starts(db, paper_id)]}


@router.get("/{paper_id}/figure-descriptions")
async def get_figure_descriptions(
    paper_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Return all rich VLM-generated figure descriptions for a paper.
    Used by the frontend for clean, high-quality rendering of architectures and diagrams.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    descriptions = await fig_desc_repo.get_figure_descriptions_for_document(db, paper_id)
    return {"descriptions": descriptions}


def _entry_out(row: dict) -> ReferenceEntry:
    external = row.get("external_ids") or {}
    if isinstance(external, str):
        external = json.loads(external)
    # What a manual search should be for: the resolved title when there is
    # one, else the same title guess the resolver itself uses, else the raw
    # entry. Searching Semantic Scholar's site for a whole citation string
    # ("Haonan Chen, Hong Liu, … 2025.") answers "No Papers Found" — that was
    # the reader's experience of the old link.
    candidates = title_candidates(row["raw_text"])
    search_query = row.get("resolved_title") or (candidates[0] if candidates else row["raw_text"])
    first_author, year = (
        extract_author_year(row["raw_text"])
        if row.get("citation_style") == "author_year"
        else (None, None)
    )
    return ReferenceEntry(
        number=row["ref_number"],
        raw_text=row["raw_text"],
        resolve_status=row["resolve_status"],
        first_author=first_author,
        year=year,
        resolved_title=row.get("resolved_title"),
        resolved_authors=row.get("resolved_authors"),
        resolved_year=row.get("resolved_year"),
        resolved_pdf_url=row.get("resolved_pdf_url"),
        search_query=search_query,
        s2_url=f"https://www.semanticscholar.org/paper/{external['s2']}" if external.get("s2") else None,
        arxiv_url=f"https://arxiv.org/abs/{external['arxiv']}" if external.get("arxiv") else None,
        already_in_library=row.get("added_document_id") is not None,
        existing_document_id=row.get("added_document_id"),
    )


@router.get("/{paper_id}/references", response_model=ReferenceListResponse)
async def get_references(
    paper_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """A paper's own bibliography, parsed from its References section on
    first call and cached from then on (see services/references.py — pure
    parsing, no external call). This is what the reader fetches once per
    paper to know which `[N]` markers in the body text are real citations;
    an empty list is a real, common answer (no References heading, or an
    author-year paper with no numbered bracket citations at all — not every
    paper cites this way) rather than a failure.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    existing = await ref_repo.get_references(db, paper_id)
    if not existing:
        chunks = await chunk_repo.get_all_document_chunks(db, paper_id)
        parsed, citation_style = parse_references_with_style(chunks)
        if parsed:
            await ref_repo.bulk_insert_pending(db, paper_id, parsed, citation_style=citation_style)
            await db.commit()
            existing = await ref_repo.get_references(db, paper_id)

    citation_style = next(
        (row.get("citation_style") for row in existing if row.get("citation_style")),
        "numeric",
    )
    return ReferenceListResponse(
        references=[_entry_out(r) for r in existing],
        document_id=paper_id,
        citation_style=citation_style,
    )


@router.get("/{paper_id}/references/{ref_number}/resolve", response_model=ReferenceEntry)
async def resolve_reference(
    paper_id: UUID,
    ref_number: int,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Resolve one bibliography entry to an actual paper via Semantic Scholar
    — the lazy, per-hover/click call (`/references` above is the cheap list;
    this is the one that leaves the box).

    Cached after 'resolved' or 'no_match' — both are genuine answers from a
    completed lookup, and a paper this app couldn't find isn't going to be
    found by asking again with the same query. 'unavailable' (no key
    configured, rate-limited, or a network error) is deliberately NOT cached
    as final: it's retried on the next call, since fixing the key or waiting
    out the rate limit is exactly what should turn it into a real answer.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    row = await ref_repo.get_reference(db, paper_id, ref_number)
    if not row:
        raise HTTPException(status_code=404, detail=f"No reference [{ref_number}] on this paper.")

    return await _resolve_row(db, paper_id, ref_number, row)


async def _resolve_row(
    db: AsyncSession, paper_id: UUID, ref_number: int, row: dict, *, on_queued=None,
) -> ReferenceEntry:
    """The lookup-and-cache step shared by the JSON and streaming resolve
    routes. `on_queued` is forwarded to the Semantic Scholar client's shared
    1 req/s line (core/pacer.py) so the streaming route can report the
    caller's place; the JSON route just waits."""
    if row["resolve_status"] in ("resolved", "no_match"):
        return _entry_out(row)

    result = await match_reference(row["raw_text"], on_queued=on_queued)
    if isinstance(result, Unresolved):
        updated = await ref_repo.save_resolution(db, paper_id, ref_number, status=result.value)
        await db.commit()
        return _entry_out(updated)
    match = result

    updated = await ref_repo.save_resolution(
        db, paper_id, ref_number,
        status="resolved",
        title=match.title or None,
        authors=match.authors or None,
        year=match.year,
        pdf_url=match.pdf_url,
        external_ids={"arxiv": match.arxiv_id, "doi": match.doi, "s2": match.s2_paper_id},
    )
    await db.commit()
    return _entry_out(updated)


@router.get("/{paper_id}/references/{ref_number}/resolve/stream")
async def resolve_reference_stream(
    paper_id: UUID,
    ref_number: int,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """`/resolve` as an SSE stream, for the citation chip.

    Semantic Scholar allows one request per second for the whole box, so
    when several readers open citations at once they are served one by one
    (core/pacer.py). A plain JSON route would just hang for those seconds
    with nothing to show; this one sends `queued` first — the reader's
    place in line and roughly how long — so the chip can say "the link
    will open shortly", then `resolved` with the entry when the turn comes.
    Events:

        {"type": "queued",   "position": 3, "wait_seconds": 3.2}   (only if there is a wait)
        {"type": "resolved", "entry": <ReferenceEntry>}
        {"type": "error",    "detail": "..."}

    Ownership and the 404 are checked before the stream opens, so those are
    still ordinary HTTP errors, not events.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    row = await ref_repo.get_reference(db, paper_id, ref_number)
    if not row:
        raise HTTPException(status_code=404, detail=f"No reference [{ref_number}] on this paper.")

    def sse(event: dict) -> str:
        return _serialize_sse_event(event)

    async def event_stream():
        # The request-scoped `db` closes when this handler returns, which is
        # before the generator runs — same reason the chat streams open
        # their own session.
        queue: asyncio.Queue[str] = asyncio.Queue()

        async def on_queued(turn: pacer.Turn) -> None:
            await queue.put(sse({
                "type": "queued",
                "position": turn.position,
                "wait_seconds": round(turn.wait_seconds, 1),
            }))

        async def run() -> None:
            try:
                async with async_session_factory() as session:
                    entry = await _resolve_row(session, paper_id, ref_number, row, on_queued=on_queued)
                await queue.put(sse({"type": "resolved", "entry": entry.model_dump(mode="json")}))
            except Exception as e:  # noqa: BLE001 — surfaced to the reader, then the stream ends
                logger.exception("reference resolve stream failed for %s [%s]", paper_id, ref_number)
                await queue.put(sse({"type": "error", "detail": str(e) or "Could not resolve this reference"}))
            finally:
                await queue.put("")

        task = asyncio.create_task(run())
        try:
            while True:
                frame = await queue.get()
                if frame == "":
                    break
                yield frame
        finally:
            task.cancel()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/{paper_id}/references/{ref_number}/add", response_model=AddReferenceResponse, status_code=201)
async def add_reference_to_library(
    paper_id: UUID,
    ref_number: int,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Add a resolved reference to the library — one click from the citation
    chip, no separate confirmation step (matches how the existing "paste a
    URL" import already works: it starts ingesting immediately).

    Reuses `import_article`'s exact path (documents.py) rather than a new
    ingestion route: created as doc_kind='article' with kind='paper' as a
    hint, same reasoning as there — Semantic Scholar's own "open access PDF"
    link isn't always actually a raw PDF, so what it turns out to be is only
    known once the ingestion task fetches it, same as any other pasted URL.

    The PDF URL is read from this row, never trusted from the client — a
    client could otherwise point ingestion at an arbitrary URL through this
    endpoint regardless of what was actually resolved.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))

    row = await ref_repo.get_reference(db, paper_id, ref_number)
    if not row:
        raise HTTPException(status_code=404, detail=f"No reference [{ref_number}] on this paper.")
    if row["resolve_status"] != "resolved" or not row.get("resolved_pdf_url"):
        raise HTTPException(
            status_code=422,
            detail="This reference has no resolved, fetchable PDF to add yet.",
        )
    return await _import_reference(db, paper_id, ref_number, row, current_user)


async def _import_reference(
    db: AsyncSession, paper_id: UUID, ref_number: int, row: dict, current_user: dict,
) -> AddReferenceResponse:
    """Queue the reference's PDF into the library as a research paper — the
    tail of /add, shared with /find-web. Dedupes against a document already
    imported from the same URL and against a previous add of this entry."""
    if row.get("added_document_id"):
        existing = await doc_service.get_document(db, row["added_document_id"], current_user["id"])
        if existing:
            return AddReferenceResponse(
                id=existing["id"], filename=existing["filename"],
                status=existing["status"], message="Already in your library.",
                already_existed=True,
            )

    # The landing-page form of a known host (arxiv.org/abs/…) becomes its
    # PDF form here, so the import fetches the file and not a page about it.
    url = canonical_pdf_url(row["resolved_pdf_url"])
    dedupe = await get_document_by_source_url(db, url, current_user["id"])
    if dedupe:
        await ref_repo.mark_added(db, paper_id, ref_number, dedupe["id"])
        await db.commit()
        return AddReferenceResponse(
            id=dedupe["id"], filename=dedupe["filename"],
            status=dedupe["status"], message="Already in your library.",
            already_existed=True,
        )

    new_doc = await doc_service.create_document(
        db,
        user_id=current_user["id"],
        filename=f"{uuid4().hex}.html",
        original_filename=url,
        doc_kind="article",
        source_url=url,
        # The library names a paper by its title; without this the new row
        # would be called "1512.03385.pdf" (the URL's filename) until someone
        # renamed it. The resolver already knows the title — use it.
        title=row.get("resolved_title"),
    )
    await ref_repo.mark_added(db, paper_id, ref_number, new_doc["id"])

    job = await create_ingestion_job(db, new_doc["id"])
    await db.commit()

    try:
        process_article_ingestion.delay(str(new_doc["id"]), str(job["id"]), url, "paper")  # type: ignore[attr-defined]
    except Exception as dispatch_exc:
        logger.exception(f"Failed to dispatch process_article_ingestion for {new_doc['id']} (reference [{ref_number}] of {paper_id})")
        try:
            await update_doc_status_repo(
                db,
                new_doc["id"],
                "failed",
                error_message=(
                    "Failed to queue reference import (Celery broker / Redis unreachable). "
                    f"Original error: {dispatch_exc}"
                ),
            )
            await update_job_status_svc(
                db, job["id"], "failed", error_message=f"Dispatch failed: {dispatch_exc}"
            )
            await db.commit()
        except Exception as mark_exc:
            await db.rollback()
            logger.error(f"Failed to record reference import dispatch failure for {new_doc['id']}: {mark_exc}")
        return AddReferenceResponse(
            id=new_doc["id"], filename=new_doc["filename"], status="failed",
            message=f"Recorded but background ingestion could not be queued (Redis/Celery). {dispatch_exc}",
        )

    return AddReferenceResponse(
        id=new_doc["id"], filename=new_doc["filename"], status="processing",
        message="Queued for processing.",
    )


@router.post("/{paper_id}/references/{ref_number}/find-web", response_model=FindReferenceResponse)
async def find_reference_on_web(
    paper_id: UUID,
    ref_number: int,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Second attempt when Semantic Scholar cannot deliver: search the web for
    the cited paper's PDF, and if a copy is found, add it to the library the
    same way /add does (as a research paper).

    Allowed for an entry in any state except one already added: a
    ``no_match``, a ``resolved`` entry that has no fetchable PDF, even an
    ``unavailable`` one — the web is a different index, not a retry of the
    same one. On success the entry is marked ``resolved`` with the URL found
    (``external_ids.via = "web"``) so a later click behaves like any resolved
    entry; on failure nothing about the entry changes and the manual search
    links stay. See services/reference_finder.py for how a result is judged.
    """
    doc = await doc_service.get_document(db, paper_id, current_user["id"])
    if not doc:
        raise DocumentNotFound(str(paper_id))
    row = await ref_repo.get_reference(db, paper_id, ref_number)
    if not row:
        raise HTTPException(status_code=404, detail=f"No reference [{ref_number}] on this paper.")
    if row.get("added_document_id"):
        raise HTTPException(status_code=409, detail="This reference is already in your library.")

    await quota.spend("search", current_user["id"])
    found, query = await find_pdf_on_web(row["raw_text"], row.get("resolved_title"))
    if not found:
        return FindReferenceResponse(found=False, query=query, entry=_entry_out(row))

    external = row.get("external_ids") or {}
    if isinstance(external, str):
        external = json.loads(external)
    updated = await ref_repo.save_resolution(
        db, paper_id, ref_number,
        status="resolved",
        title=row.get("resolved_title") or found.title or None,
        authors=row.get("resolved_authors"),
        year=row.get("resolved_year"),
        pdf_url=found.url,
        external_ids={**external, "via": "web", "engine": found.engine, "how": found.how},
    )
    await db.commit()
    added = await _import_reference(db, paper_id, ref_number, updated, current_user)
    fresh = await ref_repo.get_reference(db, paper_id, ref_number)
    return FindReferenceResponse(found=True, query=query, entry=_entry_out(fresh or updated), added=added)
