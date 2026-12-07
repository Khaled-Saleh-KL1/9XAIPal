"""Generate rich, technical VLM descriptions for figures and diagrams (especially architectures).

These descriptions are generated at ingestion time (quality-first mode) so that
later chat interactions ("explain the architecture in Figure 4", "compare the two
MoE designs shown in the diagrams") have excellent grounded context.
"""

from __future__ import annotations

import base64
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import tracing
from app.core.config import settings
from app.core.language import SOURCE_LANGUAGE_RULE
from app.core.logging import get_logger
from app.core.paths import images_dir
from app.llm.client import chat_sync
from app.llm.ollama_client import hash_prompt
from app.llm.resolver import resolve_llm_sync
from app.database.repositories import assets as asset_repo

logger = get_logger(__name__)


def _encode_figure_image(image_path: str) -> Optional[list[str]]:
    """Read a figure off disk and base64-encode it for the vision model.

    Done on the calling thread, before the pool: keeps file I/O out of the
    concurrent section and lets a missing/unreadable image degrade to a
    text-only description rather than failing the figure.
    """
    if not image_path:
        return None
    try:
        candidate = images_dir() / image_path
        if candidate.exists():
            return [base64.b64encode(candidate.read_bytes()).decode("utf-8")]
    except Exception:
        logger.warning(f"[figure-describer] Could not read image {image_path}; using text only")
    return None


FIGURE_DESCRIPTION_PROMPT_V1 = """You are an expert research assistant helping a scientist deeply understand the figures and diagrams in their own paper.

You will be given:
- The caption of a figure
- Surrounding text from the paper that references or explains the figure
- (Optionally) the actual image of the figure/diagram

Your task is to produce a **precise, technical, high-density description** of what the figure actually shows, optimized for a researcher who wants to understand architectures, data flows, models, or experimental setups.

Focus on:
- All named components, modules, layers, or blocks (use the exact terminology from the paper)
- Data flows, arrows, connections, and dependencies shown
- Key design decisions visible in the diagram (e.g. "parallel MoE experts with a router", "hierarchical attention")
- Any numbers, dimensions, or hyperparameters directly annotated
- Differences between multiple variants shown in the same figure
- Limitations or assumptions that are visually implied

Write 3-6 dense paragraphs + a bullet list of the most important visual elements.

Be concrete. Never say generic things like "this is a diagram of the model". Name the actual modules.

If you can see the image, describe exactly what is drawn. If the image is not available or not helpful, rely on the caption + surrounding text.

--- BEGIN FIGURE CONTEXT ---
Caption: {caption}

Surrounding text / references:
{surrounding_text}

--- END FIGURE CONTEXT ---

Now write the rich technical description of this figure.
""".strip() + "\n\n" + SOURCE_LANGUAGE_RULE


def _get_prompt_hash() -> str:
    return hash_prompt(FIGURE_DESCRIPTION_PROMPT_V1)


def _fetch_figures_for_document(session: Session, document_id: UUID) -> list[dict]:
    """Return figure chunks + their primary image asset + some surrounding context."""
    result = session.execute(
        text("""
            SELECT
                c.id AS chunk_id,
                c.sequence_id,
                c.page_start,
                c.markdown AS caption_md,
                c.plain_text AS caption_plain,
                c.heading_path,
                ca.file_path AS image_path
            FROM chunks c
            LEFT JOIN LATERAL (
                SELECT file_path FROM chunk_assets
                WHERE chunk_id = c.id AND asset_type = 'image'
                ORDER BY created_at LIMIT 1
            ) ca ON true
            WHERE c.document_id = :doc_id
              AND c.chunk_type = 'figure'
            ORDER BY c.sequence_id ASC
        """),
        {"doc_id": str(document_id)},
    )
    return [dict(r) for r in result.mappings().all()]


def _get_surrounding_text(session: Session, document_id: UUID, center_seq: int, radius: int = 3) -> str:
    """Pull nearby text chunks for context."""
    result = session.execute(
        text("""
            SELECT plain_text
            FROM chunks
            WHERE document_id = :doc_id
              AND sequence_id BETWEEN :start AND :end
              AND chunk_type IN ('text', 'heading')
            ORDER BY sequence_id
        """),
        {
            "doc_id": str(document_id),
            "start": center_seq - radius,
            "end": center_seq + radius,
        },
    )
    texts = [row["plain_text"] for row in result.mappings().all() if row["plain_text"]]
    return "\n\n".join(texts)[:4000]


@tracing.traced("figure_descriptions", tracing.CHAIN)
def generate_figure_descriptions_sync(
    session: Session,
    document_id: UUID,
    *,
    model: Optional[str] = None,
    force: bool = False,
) -> dict:
    """
    Main entry point. Generates high-quality VLM descriptions for all figures in a document.
    Designed to run after the main summarization pass (or as part of it).
    """
    # Vision pipeline — the active backend's vision model (for Ollama that's
    # VLM_MODEL from .env, falling back to CHAT_MODEL). Resolved upfront
    # because the model name keys the idempotency check and stored rows.
    model = model or resolve_llm_sync().vlm_model
    prompt_hash = _get_prompt_hash()

    logger.info(f"[figure-describer] Starting rich figure description generation for {document_id} using {model}")

    if not force:
        existing = session.execute(
            text("""
                SELECT COUNT(*) as n FROM figure_descriptions
                WHERE document_id = :doc_id AND model = :model AND prompt_hash = :ph
            """),
            {"doc_id": str(document_id), "model": model, "ph": prompt_hash},
        ).mappings().first()
        if existing and existing["n"] > 0:
            logger.info(f"[figure-describer] Descriptions already exist for current prompt/model. Skipping.")
            return {"skipped": True, "count": int(existing["n"])}

    # Clean previous for this model
    session.execute(
        text("DELETE FROM figure_descriptions WHERE document_id = :doc_id AND model = :model"),
        {"doc_id": str(document_id), "model": model},
    )
    session.commit()

    figures = _fetch_figures_for_document(session, document_id)
    if not figures:
        logger.info(f"[figure-describer] No figures found for document {document_id}")
        return {"created": 0, "reason": "no_figures"}

    # ── Phase 1: assemble every request on THIS thread ───────────────────────
    #
    # A SQLAlchemy Session is not thread-safe, so all DB reads (surrounding
    # text) and disk reads (image bytes) happen here, before the pool starts.
    # Nothing in phase 2 touches `session`.
    jobs: list[dict] = []
    for fig in figures:
        caption = fig.get("caption_md") or fig.get("caption_plain") or ""
        prompt = FIGURE_DESCRIPTION_PROMPT_V1.format(
            caption=caption[:500],
            surrounding_text=_get_surrounding_text(session, document_id, fig["sequence_id"]),
        )
        jobs.append({
            "fig": fig,
            "messages": [
                {"role": "system", "content": "You are a precise technical research assistant."},
                {"role": "user", "content": prompt},
            ],
            "images": _encode_figure_image(fig.get("image_path") or ""),
        })

    # ── Phase 2: run the VLM calls concurrently ──────────────────────────────
    #
    # These were sequential, which made ingestion wall-clock the SUM of every
    # figure's generation. Measured 2026-07-25 on a 14-page paper: 190s + 210s
    # + 72s = 472s, i.e. 86% of a 549s ingestion. The calls are pure network
    # I/O (vision prefill + generation happen server-side), so a thread pool
    # turns the sum into roughly the slowest single figure.
    def _describe(job: dict) -> tuple[dict, Optional[str], Optional[Exception]]:
        try:
            result = chat_sync(
                job["messages"], model=model, temperature=0.2, images=job["images"]
            )
            return job, (result.get("content") or "").strip(), None
        except Exception as exc:  # isolated per figure — one failure must not kill the batch
            return job, None, exc

    workers = max(1, min(settings.vlm_max_concurrency, len(jobs)))
    logger.info(
        f"[figure-describer] Describing {len(jobs)} figure(s) with {workers} concurrent call(s)"
    )
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(tracing.carry_context(_describe), jobs))
    logger.info(
        f"[figure-describer] All {len(jobs)} VLM call(s) finished in "
        f"{time.time() - t0:.1f}s (concurrency={workers})"
    )

    # ── Phase 3: persist, back on THIS thread ────────────────────────────────
    created = 0
    failures: list[str] = []
    for job, content, err in results:
        fig = job["fig"]
        chunk_id = fig["chunk_id"]
        image_path = fig.get("image_path") or ""

        if err is not None:
            logger.error(f"[figure-describer] VLM call failed for figure {chunk_id}: {err}")
            failures.append(str(err))
            continue  # error text would be embedded into figure search

        content = content or ""
        plain = content[:2000]  # keep reasonable plain version

        # Store
        try:
            session.execute(
                text("""
                    INSERT INTO figure_descriptions (
                        document_id, chunk_id, image_path,
                        description_markdown, description_plain,
                        source_sequence_start, source_sequence_end,
                        model, prompt_hash
                    )
                    VALUES (
                        :document_id, :chunk_id, :image_path,
                        :description_markdown, :description_plain,
                        :source_start, :source_end,
                        :model, :prompt_hash
                    )
                    ON CONFLICT (chunk_id, model) DO UPDATE SET
                        description_markdown = EXCLUDED.description_markdown,
                        description_plain = EXCLUDED.description_plain,
                        prompt_hash = EXCLUDED.prompt_hash,
                        created_at = NOW()
                """),
                {
                    "document_id": str(document_id),
                    "chunk_id": str(chunk_id),
                    "image_path": image_path,
                    "description_markdown": content,
                    "description_plain": plain,
                    "source_start": fig["sequence_id"],
                    "source_end": fig["sequence_id"],
                    "model": model,
                    "prompt_hash": prompt_hash,
                },
            )
            session.commit()
            created += 1
            logger.info(f"[figure-describer] Generated description for figure at seq {fig['sequence_id']}")
        except Exception as e:
            logger.exception(f"[figure-describer] Failed to store description for {chunk_id}: {e}")
            session.rollback()

    if failures:
        # Mark this run incomplete so the idempotency check regenerates it next time.
        session.execute(
            text("""
                UPDATE figure_descriptions SET prompt_hash = :partial
                WHERE document_id = :doc_id AND model = :model AND prompt_hash = :ph
            """),
            {"doc_id": str(document_id), "model": model, "ph": prompt_hash,
             "partial": f"{prompt_hash}:partial"},
        )
        session.commit()
        tracing.mark_failed(f"{len(failures)} figure description(s) failed: {failures[0]}")

    logger.info(f"[figure-describer] Finished. Created {created} figure descriptions for {document_id}")
    return {"created": created, "failed": len(failures), "model": model}
