"""Synchronous section summarizer for Celery workers.

Groups chunks under major headings (H1/H2) and produces high-quality,
attributed summaries using the local Ollama model.

Section calls run a few at a time (``summary_max_concurrency``, for the whole
worker); the calls made, their inputs and the stored order are those of a
one-by-one run.
"""

from __future__ import annotations

import hashlib
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.language import (
    SOURCE_LANGUAGE_RULE,
    is_primarily_arabic,
    normalize_arabic_for_matching,
)
from app.llm.resolver import resolve_llm_sync
from app.api.errors import ModelUnavailable
from app.core import tracing
from app.core.config import settings
from app.embeddings.bulk_semaphore import bulk_embedding_permit
from app.core.logging import get_logger
from app.llm.client import chat_sync
from app.llm.ollama_client import hash_prompt

logger = get_logger(__name__)

# Rows of a run that has not finished carry this after their prompt hash (with the run's own tag before it, so that
# two runs never finish each other's rows): readers leave them out, and the idempotency check does not take them for a
# finished set.
BUILDING = ":building"
_SLOTS_KEY = "9xaipal:summary-calls"
_SLOT_TTL_SECONDS = 360          # renewed while the call runs; only a killed worker leaves it to expire
_RATE_LIMIT_RETRIES = 4
_RATE_LIMIT_WAIT_MAX = 60.0
_sleep = time.sleep


def _call_model(messages: list[dict], model: str, temperature: float) -> str:
    """One summary call, inside one of the worker-wide slots, waiting out a 429."""
    for attempt in range(_RATE_LIMIT_RETRIES + 1):
        # The permit is not specific to embeddings: a Redis lease under its own key.
        with bulk_embedding_permit(
            key_prefix=_SLOTS_KEY, max_inflight=settings.summary_max_concurrency, ttl_s=_SLOT_TTL_SECONDS
        ):
            try:
                result = chat_sync(messages, model=model, temperature=temperature)
                return (result.get("content") or "").strip()
            except ModelUnavailable as e:
                if e.status_code != 429 or attempt == _RATE_LIMIT_RETRIES:
                    raise
                wait = e.retry_after if e.retry_after is not None else 5.0 * 2 ** attempt
                logger.warning("[summarizer] Rate limited; waiting %.0fs", min(wait, _RATE_LIMIT_WAIT_MAX))
                _sleep(min(wait, _RATE_LIMIT_WAIT_MAX))    # holding the slot, so the others slow down too


def _chunks_still_there(session: Session, section: dict) -> bool:
    missing = session.execute(
        text("""
            SELECT wanted.id FROM unnest(CAST(:ids AS uuid[])) AS wanted(id)
            WHERE NOT EXISTS (SELECT 1 FROM chunks WHERE chunks.id = wanted.id)
        """),
        {"ids": [UUID(cid) for cid in section["source_chunk_ids"]]},
    ).mappings().all()
    return not missing


# ─────────────────────────────────────────────────────────────────────────────
# High-quality scientific paper summarization prompt (v1)
#
# Tuned for research papers. Produces structured, citable, useful output.
# Not "exactly two paragraphs" — real papers need real structure.
# ─────────────────────────────────────────────────────────────────────────────

SECTION_SUMMARY_PROMPT_V1 = """You are an expert research assistant helping a scientist deeply understand their own paper.

You will receive one major section of a scientific paper (including any subsections, paragraphs, figure/table captions, and equations under that heading).

Your job is to produce an **excellent, dense, faithful summary** of ONLY this section.

Requirements:
- Write 2-4 tight paragraphs + a short bullet list of the most important specific claims, methods, results, or contributions in this section.
- Preserve technical precision. Do not generalize away important details (model names, metrics, specific techniques, datasets, theorems, etc.).
- If the section contains key results or numbers, include the actual values.
- Explicitly note any limitations, open questions, or forward references mentioned in the section.
- Use the exact technical terminology from the paper.
- Do NOT add information that is not present in the provided text.
- Do NOT write a generic "this section discusses X". Be concrete.

Output format (use Markdown):

### Section Summary: <exact heading>

<2-4 high-density paragraphs>

**Key points:**
- bullet 1 (specific, with numbers/names where relevant)
- bullet 2
- ...

If the section is very short or contains only a single idea, a shorter summary is acceptable.

Here is the section content:

--- BEGIN SECTION ---
{section_text}
--- END SECTION ---

Now write the summary for this section only.
""".strip() + (
    "\n\nWrite output headings and labels in the output language too. "
    "For English source text, use the English labels shown here.\n\n"
    + SOURCE_LANGUAGE_RULE
)


PAPER_OVERVIEW_PROMPT_V1 = """You are an expert research assistant helping a scientist deeply understand their own paper.

You will receive a list of high-quality summaries of every major section (H1 and important H2) of a scientific paper, in reading order.

Your job is to synthesize a **single excellent executive overview** of the entire paper (what the author would put in a really good "Broader Impact / Conclusion" or a very strong abstract).

Focus on:
- The core research problem and why it matters
- The key technical approach / contribution (be specific)
- The most important results and evidence
- How the pieces fit together
- Any surprising or particularly strong claims

Write 4-7 dense paragraphs. Use the section summaries as your only source of truth. Cite the major section names inline when they ground a claim (e.g. "In the Experiments section...").

Output format:

### Paper Overview: <Paper Title or Filename>

<4-7 high-density paragraphs>

**Core contribution:** one-sentence version

**Notable results:** bullets

**Open questions / limitations noted by authors:** bullets (if any)

Here are the section summaries:

--- BEGIN SECTION SUMMARIES ---
{section_summaries_text}
--- END SECTION SUMMARIES ---

Now write the integrated paper-level executive overview.
""".strip() + (
    "\n\nWrite output headings and labels in the output language too. "
    "For English source text, use the English labels shown here.\n\n"
    + SOURCE_LANGUAGE_RULE
)


_ARABIC_SUMMARY_PROMPT_LABELS = (
    ("### Section Summary:", "### ملخص القسم:"),
    ("<exact heading>", "<العنوان كما ورد حرفيًا>"),
    ("**Key points:**", "**النقاط الرئيسية:**"),
    ("### Paper Overview:", "### نظرة عامة على العمل:"),
    ("<Paper Title or Filename>", "<عنوان البحث أو اسم الملف>"),
    ("**Core contribution:**", "**المساهمة الأساسية:**"),
    ("**Notable results:**", "**أبرز النتائج:**"),
    (
        "**Open questions / limitations noted by authors:**",
        "**الأسئلة المفتوحة / القيود التي ذكرها المؤلفون:**",
    ),
)

_ARABIC_SUMMARY_OUTPUT_LABELS = (
    ("Section Summary:", "ملخص القسم:"),
    ("Key points:", "النقاط الرئيسية:"),
    ("Paper Overview:", "نظرة عامة على العمل:"),
    ("Core contribution:", "المساهمة الأساسية:"),
    ("Notable results:", "أبرز النتائج:"),
    (
        "Open questions / limitations noted by authors:",
        "الأسئلة المفتوحة / القيود التي ذكرها المؤلفون:",
    ),
)

_ARABIC_TABLE_OF_CONTENTS_HEADINGS = frozenset(
    {"المحتويات", "الفهرس", "فهرس المحتويات"}
)


def _summary_prompt_for_source(prompt: str, source_text: str) -> str:
    """Return a summary prompt whose skeleton labels match the source language."""
    if not is_primarily_arabic(source_text):
        return prompt
    prompt = prompt.replace(
        "You are an expert research assistant helping a scientist deeply understand their own paper.",
        "You are an expert assistant helping a reader deeply understand a document.",
    )
    prompt = prompt.replace(
        "one major section of a scientific paper",
        "one major section of a document — a research paper, a book, a story or other text",
    )
    prompt = prompt.replace(
        "Use the exact technical terminology from the paper.",
        "Use the exact names and terminology found in the text.",
    )
    prompt = prompt.replace(
        "a list of high-quality summaries of every major section (H1 and important H2) of a scientific paper, in reading order.",
        "a list of high-quality summaries of every major section (H1 and important H2) of a document, such as a research paper, a book, a story or other text, in reading order.",
    )
    prompt = prompt.replace(
        "the entire paper (what the author would put in a really good \"Broader Impact / Conclusion\" or a very strong abstract).",
        "the entire document, giving a reader a clear overview of its subject and contents.",
    )
    prompt = prompt.replace(
        "- The core research problem and why it matters\n- The key technical approach / contribution (be specific)\n- The most important results and evidence",
        "- The document's subject, purpose, and central ideas, events, or arguments\n- The most important details, evidence, or outcomes\n- The way its parts fit together",
    )
    for english_label, arabic_label in _ARABIC_SUMMARY_PROMPT_LABELS:
        prompt = prompt.replace(english_label, arabic_label)
    return prompt


def _section_body_chars(section_text: str) -> int:
    """Non-space characters outside markdown heading lines."""
    return sum(
        len("".join(line.split()))
        for line in section_text.splitlines()
        if not line.lstrip().startswith("#")
    )


def _is_arabic_table_of_contents_heading(heading: str) -> bool:
    normalized = " ".join(normalize_arabic_for_matching(heading).split())
    return normalized in _ARABIC_TABLE_OF_CONTENTS_HEADINGS


def _localize_leading_summary_labels(summary: str, source_text: str) -> str:
    """Translate English skeleton labels at line starts in Arabic summaries."""
    if not is_primarily_arabic(source_text):
        return summary

    for english_label, arabic_label in _ARABIC_SUMMARY_OUTPUT_LABELS:
        pattern = re.compile(
            rf"(?m)^([ \t]*(?:(?:###|\*\*)[ \t]*)?){re.escape(english_label)}(\*\*)?"
        )
        summary = pattern.sub(
            lambda match: f"{match.group(1)}{arabic_label}{match.group(2) or ''}",
            summary,
        )
    return summary


def get_paper_overview_prompt() -> str:
    """Return the current paper-level overview prompt (for hashing / debugging)."""
    return PAPER_OVERVIEW_PROMPT_V1


def _make_section_id(heading_path: list[str], level: int, sequence_start: int | None) -> str:
    """Create a stable section identifier.

    `re.sub(r"[^a-z0-9]+", ...)` used to strip every non-ASCII letter from
    the slug, so any Arabic (or other non-Latin-script) heading collapsed to
    an empty slug and every such section got the same id ("h1-"). Rows are
    upserted on the unique key (document_id, section_id, model), so each new
    section silently overwrote the previous one. A Unicode-aware class
    (`[\\W_]`) keeps the heading's own letters in the slug instead, and a
    short hash of level/sequence_start/heading_path is appended so that two
    different headings — Arabic ones that legitimately produce the same
    slug, or long English ones that share their first 60 characters — still
    get distinct ids.
    """
    if not heading_path:
        return f"level{level}-root"
    slug = re.sub(r"[\W_]+", "-", " ".join(heading_path).lower()).strip("-")[:60]
    hash_input = f"{level}|{sequence_start}|" + "\x1f".join(heading_path)
    digest = hashlib.sha1(hash_input.encode("utf-8")).hexdigest()[:8]
    return f"h{level}-{slug}-{digest}"


def _collect_text_under_heading(
    chunks: list[dict],
    start_idx: int,
    current_level: int,
    *,
    arabic_side: bool = False,
) -> tuple[str, int, list[str]]:
    """
    Collect rich text from chunks belonging to this heading and its sub-headings
    until we hit the next heading of same or higher level.

    Returns (collected_text, end_idx, source_chunk_ids_as_str)
    """
    parts: list[str] = []
    source_ids: list[str] = []
    i = start_idx

    current_heading_path = chunks[start_idx].get("heading_path") or []

    while i < len(chunks):
        ch = chunks[i]
        hp = ch.get("heading_path") or []

        # Stop when we see a heading at the same or higher level that is not a child
        if ch.get("chunk_type") == "heading":
            ch_level = len(hp) if hp else 0
            if ch_level <= current_level and i != start_idx:
                current_heading_path = chunks[start_idx].get("heading_path") or []
                repeated_arabic_h1 = (
                    arabic_side
                    and current_level == 1
                    and ch_level == 1
                    and len(current_heading_path) == len(hp) == 1
                    and " ".join(
                        normalize_arabic_for_matching(current_heading_path[0]).split()
                    )
                    == " ".join(normalize_arabic_for_matching(hp[0]).split())
                )
                if not repeated_arabic_h1:
                    break
                # Arabic OCR sometimes marks the same level-1 title as a
                # heading on every page. Treat that repeated title as running
                # page chrome, then continue collecting the story body.
                i += 1
                continue

        # Add the content
        md = ch.get("markdown") or ch.get("plain_text") or ""
        if md.strip():
            parts.append(md.strip())

        if ch.get("id"):
            source_ids.append(str(ch["id"]))

        i += 1

    text = "\n\n".join(parts)
    return text, i, source_ids


def group_chunks_into_sections(
    chunks: list[dict], *, arabic_side: bool | None = None
) -> list[dict]:
    """
    Group the flat chunk list into major sections (H1 and H2).

    Returns list of:
    {
        "section_id": "...",
        "level": 1 or 2,
        "heading_path": [...],
        "text": "full text under this section (including sub-headings)",
        "source_chunk_ids": [uuid strings],
        "sequence_start": int,
        "sequence_end": int,
    }
    """
    sections: list[dict] = []
    if arabic_side is None:
        source_text = "\n".join(
            chunk.get("markdown") or chunk.get("plain_text") or ""
            for chunk in chunks
        )
        arabic_side = is_primarily_arabic(source_text)
    i = 0
    n = len(chunks)

    while i < n:
        ch = chunks[i]

        if ch.get("chunk_type") != "heading":
            i += 1
            continue

        hp = ch.get("heading_path") or []
        level = len(hp)

        # We only care about H1 and H2 for now (level 1 and 2)
        if level not in (1, 2):
            i += 1
            continue

        heading_text = hp[-1] if hp else "Untitled"

        section_text, end_idx, source_ids = _collect_text_under_heading(
            chunks, i, level, arabic_side=arabic_side
        )

        if not section_text.strip():
            i = end_idx
            continue

        seq_start = ch.get("sequence_id")
        # Find the last sequence id in the collected range
        seq_end: int | None = seq_start
        for j in range(i, end_idx):
            s = chunks[j].get("sequence_id")
            if s is not None:
                if seq_end is None:
                    seq_end = s
                else:
                    seq_end = max(seq_end, s)

        sections.append({
            "section_id": _make_section_id(hp, level, seq_start),
            "level": level,
            "heading_path": list(hp),
            "heading_text": heading_text,
            "text": section_text,
            "source_chunk_ids": source_ids,
            "sequence_start": seq_start,
            "sequence_end": seq_end,
        })

        i = end_idx

    return sections


def _fetch_all_chunks_for_doc(session: Session, document_id: UUID) -> list[dict]:
    """Fetch every chunk for a document in physical order (for grouping)."""
    result = session.execute(
        text("""
            SELECT id, sequence_id, chunk_type, heading_path, markdown, plain_text
            FROM chunks
            WHERE document_id = :doc_id
            ORDER BY sequence_id ASC
        """),
        {"doc_id": str(document_id)},
    )
    return [dict(r) for r in result.mappings().all()]


def _store_section_summary(
    session: Session,
    *,
    document_id: UUID,
    section: dict,
    summary_md: str,
    summary_plain: str,
    model: str,
    prompt_hash: str,
) -> None:
    """Idempotent insert of one section summary."""
    source_uuids = [UUID(cid) for cid in section["source_chunk_ids"]]

    session.execute(
        text("""
            INSERT INTO section_summaries (
                document_id, section_id, level, heading_path,
                sequence_start, sequence_end,
                summary_markdown, summary_plain,
                source_chunk_ids,
                model, prompt_hash
            )
            VALUES (
                :document_id, :section_id, :level, :heading_path,
                :sequence_start, :sequence_end,
                :summary_markdown, :summary_plain,
                :source_chunk_ids,
                :model, :prompt_hash
            )
            ON CONFLICT (document_id, section_id, model) DO UPDATE SET
                summary_markdown = EXCLUDED.summary_markdown,
                summary_plain = EXCLUDED.summary_plain,
                source_chunk_ids = EXCLUDED.source_chunk_ids,
                heading_path = EXCLUDED.heading_path,
                sequence_start = EXCLUDED.sequence_start,
                sequence_end = EXCLUDED.sequence_end,
                prompt_hash = EXCLUDED.prompt_hash,
                created_at = NOW()
        """),
        {
            "document_id": str(document_id),
            "section_id": section["section_id"],
            "level": section["level"],
            "heading_path": section["heading_path"],
            "sequence_start": section.get("sequence_start"),
            "sequence_end": section.get("sequence_end"),
            "summary_markdown": summary_md,
            "summary_plain": summary_plain,
            "source_chunk_ids": source_uuids,
            "model": model,
            "prompt_hash": prompt_hash,
        },
    )


@tracing.traced("summaries", tracing.CHAIN)
def generate_and_store_section_summaries_sync(
    session: Session,
    document_id: UUID,
    *,
    model: Optional[str] = None,
    force: bool = False,
) -> dict:
    """
    Main entry point. Groups chunks → calls LLM per major section → stores results.

    Also produces one top-level paper overview (level 0).

    Returns stats for logging / status.
    """
    # Resolved upfront because the model name keys the idempotency check and
    # the stored summary rows.
    model = model or resolve_llm_sync().chat_model
    logger.info(f"[summarizer] Starting high-quality section summarization for {document_id} using {model}")

    chunks = _fetch_all_chunks_for_doc(session, document_id)
    source_text = "\n\n".join(
        (chunk.get("markdown") or chunk.get("plain_text") or "").strip()
        for chunk in chunks
    )
    section_prompt = _summary_prompt_for_source(
        SECTION_SUMMARY_PROMPT_V1, source_text
    )
    overview_prompt = _summary_prompt_for_source(
        PAPER_OVERVIEW_PROMPT_V1, source_text
    )
    prompt_hash = hash_prompt(section_prompt + overview_prompt)

    # Idempotency also verifies that every source chunk used by an existing
    # summary still belongs to this document. Re-extraction/re-chunking can
    # delete those chunks without changing the model or prompt.
    if not force:
        existing = session.execute(
            text("""
                SELECT COUNT(*) AS n,
                       COUNT(*) FILTER (
                           WHERE summary.level IN (1, 2)
                       ) AS section_n,
                       COALESCE(BOOL_AND(NOT EXISTS (
                           SELECT 1
                           WHERE summary.level IN (1, 2)
                             AND (
                                 cardinality(summary.source_chunk_ids) = 0
                                 OR EXISTS (
                                     SELECT 1
                                     FROM unnest(summary.source_chunk_ids)
                                          AS stored(source_chunk_id)
                                     WHERE NOT EXISTS (
                                         SELECT 1
                                         FROM chunks AS current_chunk
                                         WHERE current_chunk.id = stored.source_chunk_id
                                           AND current_chunk.document_id = summary.document_id
                                     )
                                 )
                             )
                       )), FALSE) AS source_chunks_current
                FROM section_summaries AS summary
                WHERE summary.document_id = :doc_id
                  AND summary.model = :model
                  AND summary.prompt_hash = :ph
            """),
            {"doc_id": str(document_id), "model": model, "ph": prompt_hash},
        ).mappings().first()
        if (
            existing
            and existing["n"] > 0
            and existing["section_n"] > 0
            and existing["source_chunks_current"]
        ):
            logger.info(f"[summarizer] Summaries already exist for {document_id} with current prompt/model. Skipping.")
            return {"skipped": True, "reason": "already_exists", "count": int(existing["n"])}

    # Clean old summaries for this document + model (so we don't accumulate junk on re-runs)
    session.execute(
        text("DELETE FROM section_summaries WHERE document_id = :doc_id AND model = :model"),
        {"doc_id": str(document_id), "model": model},
    )

    if not chunks:
        logger.warning(f"[summarizer] No chunks found for {document_id} — nothing to summarize")
        return {"skipped": True, "reason": "no_chunks"}

    arabic_source = is_primarily_arabic(source_text)
    sections = group_chunks_into_sections(chunks, arabic_side=arabic_source)
    logger.info(f"[summarizer] Grouped into {len(sections)} major sections (H1/H2)")

    summaries_created = 0
    failures: list[str] = []
    building = f"{prompt_hash}:{uuid4().hex[:8]}{BUILDING}"

    wanted: list[tuple[dict, str]] = []
    for sec in sections:
        if arabic_source and _is_arabic_table_of_contents_heading(
            sec["heading_text"]
        ):
            logger.info(
                "[summarizer] Skipping Arabic table-of-contents section %r",
                sec["heading_text"],
            )
            continue
        # A section of headings only (a book cover: author and title) made the
        # model invent content from the title alone.
        if arabic_source and _section_body_chars(sec["text"]) == 0:
            logger.info(
                "[summarizer] Skipping Arabic section with no body text %r",
                sec["heading_text"],
            )
            continue

        section_text = sec["text"][:12000]  # Safety cap — very long sections get truncated
        wanted.append((sec, section_text))

    def summarize(section_text: str) -> str:
        messages = [
            {
                "role": "system",
                "content": section_prompt,
            },
            {"role": "user", "content": section_text},
        ]
        return _call_model(messages, model, 0.25)

    # The calls run in the pool; the session is used on this thread only, and results are taken in reading order.
    pool = ThreadPoolExecutor(max_workers=max(1, min(settings.summary_max_concurrency, len(wanted))))
    try:
        call = tracing.carry_context(summarize)
        pending = [pool.submit(call, section_text) for _, section_text in wanted]
        for (sec, section_text), future in zip(wanted, pending):
            try:
                content = future.result()
            except Exception as e:
                logger.exception(f"[summarizer] LLM call failed for section {sec['section_id']}: {e}")
                failures.append(str(e))
                continue  # error text must never be stored as the section's summary

            if not _chunks_still_there(session, sec):
                # Extracted again while this ran: the new extraction brings its own summaries.
                session.rollback()
                logger.info(f"[summarizer] Chunks of {document_id} were replaced; stopping")
                return {"skipped": True, "reason": "chunks_replaced"}

            content = _localize_leading_summary_labels(content, section_text)
            if not content:
                plain = content
            else:
                # Create a plain version by stripping markdown roughly
                plain = re.sub(r"#{1,6}\s+", "", content)
                plain = re.sub(r"\*\*(.+?)\*\*", r"\1", plain)
                plain = re.sub(r"\*(.+?)\*", r"\1", plain)
                plain = re.sub(r"\n{3,}", "\n\n", plain).strip()

            _store_section_summary(
                session,
                document_id=document_id,
                section=sec,
                summary_md=content,
                summary_plain=plain,
                model=model,
                prompt_hash=building,
            )
            summaries_created += 1
            session.commit()  # Commit per section so partial progress survives crashes

            logger.info(f"[summarizer] Stored summary for {sec['heading_text'][:60]} (level {sec['level']})")
    finally:
        pool.shutdown(wait=True, cancel_futures=True)

    # ── Paper-level executive overview (level 0) ─────────────────────────────
    if summaries_created > 0:
        # Fetch the section summaries we just created (in order)
        section_rows = session.execute(
            text("""
                SELECT heading_path, summary_markdown
                FROM section_summaries
                WHERE document_id = :doc_id AND model = :model AND level IN (1,2)
                ORDER BY sequence_start ASC NULLS LAST, created_at ASC
            """),
            {"doc_id": str(document_id), "model": model},
        ).mappings().all()

        combined = []
        for row in section_rows:
            hp = row.get("heading_path") or []
            title = " > ".join(hp) if hp else "Section"
            combined.append(f"## {title}\n\n{row['summary_markdown']}")

        overview_text = "\n\n---\n\n".join(combined)[:25000]

        overview_messages = [
            {
                "role": "system",
                "content": overview_prompt,
            },
            {"role": "user", "content": overview_text},
        ]

        try:
            ov_content = _call_model(overview_messages, model, 0.2)
        except Exception as e:
            logger.exception(f"[summarizer] Paper overview LLM call failed: {e}")
            failures.append(str(e))
            ov_content = ""

        ov_content = _localize_leading_summary_labels(ov_content, overview_text)
        ov_plain = re.sub(r"#{1,6}\s+", "", ov_content)
        ov_plain = re.sub(r"\n{3,}", "\n\n", ov_plain).strip()

        # The paper is readable by now, so it may have been extracted again during the overview call. The overview
        # names no source chunks, so ask about the sections it was made from.
        if not all(_chunks_still_there(session, sec) for sec, _ in wanted):
            session.rollback()
            logger.info(f"[summarizer] Chunks of {document_id} were replaced; stopping")
            return {"skipped": True, "reason": "chunks_replaced"}

        # Store the paper overview as level 0 with a stable section_id
        if ov_content:
            session.execute(
                text("""
                    INSERT INTO section_summaries (
                        document_id, section_id, level, heading_path,
                        sequence_start, sequence_end,
                        summary_markdown, summary_plain,
                        source_chunk_ids,
                        model, prompt_hash
                    )
                    VALUES (
                        :document_id, 'paper_overview', 0, ARRAY[]::TEXT[],
                        NULL, NULL,
                        :summary_markdown, :summary_plain,
                        ARRAY[]::UUID[],
                        :model, :prompt_hash
                    )
                    ON CONFLICT (document_id, section_id, model) DO UPDATE SET
                        summary_markdown = EXCLUDED.summary_markdown,
                        summary_plain = EXCLUDED.summary_plain,
                        prompt_hash = EXCLUDED.prompt_hash,
                        created_at = NOW()
                """),
                {
                    "document_id": str(document_id),
                    "summary_markdown": ov_content,
                    "summary_plain": ov_plain,
                    "model": model,
                    "prompt_hash": f"{prompt_hash}:partial" if failures else prompt_hash,
                },
            )
            summaries_created += 1
            logger.info(f"[summarizer] Stored paper-level executive overview for {document_id}")

    # The run is over: let readers see it. A run with failures is marked incomplete so that the idempotency
    # check regenerates it next time.
    session.execute(
        text("""
            UPDATE section_summaries SET prompt_hash = :final
            WHERE document_id = :doc_id AND model = :model AND prompt_hash = :building
        """),
        {"doc_id": str(document_id), "model": model, "building": building,
         "final": f"{prompt_hash}:partial" if failures else prompt_hash},
    )
    session.commit()

    if failures:
        tracing.mark_failed(f"{len(failures)} summary call(s) failed: {failures[0]}")
    elif summaries_created:
        # The readers take every model's rows, so an older model's set would
        # show up beside this one. Dropped only once the new set is complete.
        session.execute(
            text("DELETE FROM section_summaries WHERE document_id = :doc_id AND model <> :model"),
            {"doc_id": str(document_id), "model": model},
        )
        session.commit()

    logger.info(f"[summarizer] Finished. Created {summaries_created} summaries for document {document_id}")
    return {
        "created": summaries_created,
        "sections": len(sections),
        "failed": len(failures),
        "model": model,
        "prompt_hash": prompt_hash,
    }
