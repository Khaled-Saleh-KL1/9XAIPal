"""Schema migration runner."""

import re
from pathlib import Path

from sqlalchemy import text

from app.core.config import settings
from app.database.connection import engine
from app.core.logging import get_logger

logger = get_logger(__name__)

SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def _strip_line_comments(sql: str) -> str:
    """Remove `-- ...` line comments before the file is split on `;`.

    ⚠ This is not optional. A semicolon written inside a plain prose comment
    (nothing exotic — just an ordinary sentence that happens to need one) has
    twice now desynced the naive split-on-`;` below: the comment becomes a
    fragment of the PRECEDING statement's "end", and everything after it
    becomes the START of the NEXT statement — which is no longer valid SQL,
    so that CREATE TABLE silently fails, and every later statement that
    references the table it was supposed to create fails right behind it.
    schema.sql has no string literals containing `--`, so a straight
    per-line truncation is safe here without a real SQL tokenizer.
    """
    return "\n".join(line[: line.find("--")] if "--" in line else line for line in sql.split("\n"))


async def apply_migrations() -> None:
    """Serialize startup DDL across API and both workers on a pinned connection."""
    async with engine.connect() as guard:
        await guard.execute(text("SELECT pg_advisory_lock(hashtext('9xaipal:schema_migrations'))"))
        await guard.commit()
        try:
            await _apply_migrations_locked()
        finally:
            await guard.execute(text("SELECT pg_advisory_unlock(hashtext('9xaipal:schema_migrations'))"))
            await guard.commit()


async def _apply_migrations_locked() -> None:
    """Apply schema.sql idempotently.

    We execute each statement in its *own* small transaction so that a failure
    in one statement (e.g. a COMMENT on a column that doesn't exist yet) does
    not abort the entire migration and leave later columns (table_json,
    reading_order_*, etc.) unapplied.
    """
    schema_sql = SCHEMA_PATH.read_text()
    # Fresh installs must create the embedding column at the configured
    # dimension (existing DBs are re-typed by ensure_vector_dimension).
    schema_sql = re.sub(r"vector\(\d+\)", f"vector({settings.vector_dimension})", schema_sql)
    schema_sql = _strip_line_comments(schema_sql)
    statements = [s.strip() for s in schema_sql.split(";") if s.strip()]

    for i, stmt in enumerate(statements, 1):
        try:
            async with engine.begin() as conn:
                await conn.execute(text(stmt))
        except Exception as e:
            logger.warning(f"Migration statement {i} failed (continuing): {str(e)[:200]}")
            logger.debug(f"Failing statement was: {stmt[:300]}...")

    logger.info("Database migrations applied (best-effort)")

    # Safety net: ensure columns from later schema versions exist even if the
    # main schema.sql run had partial failures in the past. This is what
    # prevents the exact "column table_json does not exist" crash the user saw.
    await _ensure_recent_columns()


async def _relax_password_hash() -> None:
    """Let users.password_hash be NULL (Google-only accounts have no local password).
    Checked first, so a database that already allows it is not touched: the ALTER takes a
    short exclusive lock on users, and the API and both workers all run this at startup."""
    try:
        async with engine.begin() as conn:
            nullable = (
                await conn.execute(
                    text(
                        "SELECT is_nullable FROM information_schema.columns "
                        "WHERE table_schema = current_schema() AND table_name = 'users' AND column_name = 'password_hash'"
                    )
                )
            ).scalar()
            if nullable == "NO":
                await conn.execute(text("ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL"))
    except Exception as e:  # noqa: BLE001 - recovery path, never fatal
        logger.warning(f"Could not relax users.password_hash: {str(e)[:200]}")


async def _ensure_recent_columns() -> None:
    """Make sure columns added after the initial schema exist.

    This is a recovery mechanism for cases where the main migration run
    partially failed due to the fragile split-on-; runner.
    """
    critical_alters = [
        "ALTER TABLE ingestion_jobs ADD COLUMN IF NOT EXISTS progress_updated_at TIMESTAMPTZ",
        """CREATE TABLE IF NOT EXISTS reading_order_executions (
            document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            task_id TEXT NOT NULL,
            status TEXT NOT NULL,
            completed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (document_id, task_id)
        )""",
        "ALTER TABLE ingestion_jobs ADD COLUMN IF NOT EXISTS execution_generation INTEGER NOT NULL DEFAULT 0",
        """CREATE TABLE IF NOT EXISTS ingestion_executions (
            job_id UUID NOT NULL REFERENCES ingestion_jobs(id) ON DELETE CASCADE,
            generation INTEGER NOT NULL,
            task_id TEXT NOT NULL,
            PRIMARY KEY (job_id, generation, task_id)
        )""",
        # Durable heavy-work claims, separate from pipeline progress.
        "ALTER TABLE ingestion_jobs ADD COLUMN IF NOT EXISTS execution_result JSONB",
        "ALTER TABLE ingestion_jobs ADD COLUMN IF NOT EXISTS execution_error TEXT",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS reading_order_execution_result JSONB",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS reading_order_execution_error TEXT",
        "ALTER TABLE ingestion_jobs ADD COLUMN IF NOT EXISTS execution_state TEXT",
        "ALTER TABLE ingestion_jobs ADD COLUMN IF NOT EXISTS execution_task_id TEXT",
        "ALTER TABLE ingestion_jobs ADD COLUMN IF NOT EXISTS claim_token UUID",
        "ALTER TABLE ingestion_jobs ADD COLUMN IF NOT EXISTS claim_expires_at TIMESTAMPTZ",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS reading_order_execution_state TEXT",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS reading_order_execution_task_id TEXT",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS reading_order_claim_token UUID",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS reading_order_claim_expires_at TIMESTAMPTZ",
        "ALTER TABLE ingestion_jobs ADD COLUMN IF NOT EXISTS execution_attempts INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS reading_order_execution_attempts INTEGER NOT NULL DEFAULT 0",
        # Multi-user support. users must be created (and its email index)
        # before any of the ALTER ... REFERENCES users(id) statements below —
        # order in this list matters, they run in one transaction in order.
        """CREATE TABLE IF NOT EXISTS users (
            id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            email TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            display_name TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )""",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_lower ON users (LOWER(email))",
        # Sign-in providers (schema.sql has the commented versions). A login
        # that runs before these exist would crash, so they are repeated here. They sit AFTER the
        # users table below, which they reference. (password_hash DROP NOT NULL is done by
        # _relax_password_hash(), only when it is still needed.)
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS local_password_disabled BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS firebase_migrated_at TIMESTAMPTZ",
        """CREATE TABLE IF NOT EXISTS identities (
            provider TEXT NOT NULL,
            subject TEXT NOT NULL,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (provider, subject)
        )""",
        """CREATE TABLE IF NOT EXISTS password_accounts (
            uid TEXT PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            email TEXT NOT NULL,
            origin TEXT NOT NULL CHECK (origin IN ('signup', 'forgot', 'migration')),
            baseline_ms BIGINT NOT NULL,
            seen_ms BIGINT NOT NULL,
            proven BOOLEAN NOT NULL DEFAULT FALSE,
            revoked BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )""",
        # Owner columns, nullable at the DB level — see the comment beside
        # documents.user_id in schema.sql for why. Application code requires
        # user_id as a non-Optional argument on every create_* path.
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES users(id) ON DELETE CASCADE",
        "ALTER TABLE studies ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES users(id) ON DELETE CASCADE",
        "ALTER TABLE sticky_notes ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES users(id) ON DELETE CASCADE",
        "ALTER TABLE conversation_turns ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES users(id) ON DELETE CASCADE",
        """CREATE TABLE IF NOT EXISTS upload_reservations (
            id UUID PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            new_job BOOLEAN NOT NULL,
            reserved_bytes BIGINT NOT NULL,
            expires_at TIMESTAMPTZ NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_documents_user_id ON documents(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_studies_user_id ON studies(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_sticky_notes_user_id ON sticky_notes(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_conversation_turns_user_id ON conversation_turns(user_id)",
        # From the rich extraction / quality phase
        "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS table_json JSONB",
        """CREATE OR REPLACE FUNCTION ar_normalize(input_text TEXT)
            RETURNS TEXT
            LANGUAGE SQL
            IMMUTABLE
            STRICT
            PARALLEL SAFE
            AS $$
                SELECT translate(
                    regexp_replace(input_text, U&'[\\064B-\\065F\\0670\\0640]', '', 'g'),
                    U&'\\0623\\0625\\0622\\0671\\0629\\0649',
                    U&'\\0627\\0627\\0627\\0627\\0647\\064A'
                )
            $$""",
        """CREATE OR REPLACE FUNCTION ar_normalize_v2(input_text TEXT)
            RETURNS TEXT
            LANGUAGE SQL
            IMMUTABLE
            STRICT
            PARALLEL SAFE
            AS $$
                SELECT translate(
                    translate(
                        regexp_replace(
                            normalize(input_text, NFKC),
                            U&'[\\064B-\\065F\\0670\\0640]',
                            '',
                            'g'
                        ),
                        U&'\\0623\\0625\\0622\\0671\\0629\\0649\\0624\\0626\\06CC\\06A9',
                        U&'\\0627\\0627\\0627\\0627\\0647\\064A\\0648\\064A\\064A\\0643'
                    ),
                    U&'\\0660\\0661\\0662\\0663\\0664\\0665\\0666\\0667\\0668\\0669\\06F0\\06F1\\06F2\\06F3\\06F4\\06F5\\06F6\\06F7\\06F8\\06F9',
                    '01234567890123456789'
                )
            $$""",
        """CREATE INDEX IF NOT EXISTS idx_chunks_fts_ar
            ON chunks
            USING gin (to_tsvector('simple', ar_normalize(coalesce(plain_text, ''))))""",
        """CREATE INDEX IF NOT EXISTS idx_chunks_fts_ar_snowball
            ON chunks
            USING gin (to_tsvector('arabic', coalesce(plain_text, '')))""",
        """CREATE INDEX IF NOT EXISTS idx_chunks_fts_ar_v2_simple
            ON chunks
            USING gin (to_tsvector('simple', ar_normalize_v2(coalesce(plain_text, ''))))""",
        """CREATE INDEX IF NOT EXISTS idx_chunks_fts_ar_v2_arabic
            ON chunks
            USING gin (to_tsvector('arabic', ar_normalize_v2(coalesce(plain_text, ''))))""",
        # Reading order LLM correction (two-column papers)
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS reading_order JSONB",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS reading_order_model TEXT",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS reading_order_updated_at TIMESTAMPTZ",
        # Extractor provenance ("mineru" / "pymupdf_fallback") shown in the UI.
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS extractor TEXT",
        # Arabic routing, writing-style, direction, and OCR provenance.
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS detected_language TEXT",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS detected_writing_style TEXT",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS text_direction TEXT",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS classifier_model TEXT",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS classification_confidence REAL",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS classification_source TEXT",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS ocr_provider_summary JSONB",
        # Book vs. research-paper reading mode (chosen at upload). 'article' is
        # a third value, for an imported web page.
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS doc_kind TEXT NOT NULL DEFAULT 'paper'",
        # The page a doc_kind='article' row was imported from; NULL otherwise.
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS source_url TEXT",
        # Paper-only mode: was the embedding pass run, or skipped because the
        # document fits whole in the chat model's context? Defaults to
        # 'embedded' so existing rows keep their behaviour on upgrade.
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS embedding_mode TEXT NOT NULL DEFAULT 'embedded'",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS embedding_skip_reason TEXT",
        # Which margin a note card sits in ('left' | 'right'). Added after the
        # notes table shipped, so existing notes default to the right gutter.
        "ALTER TABLE paper_notes ADD COLUMN IF NOT EXISTS margin_side TEXT NOT NULL DEFAULT 'right'",
        # The model the reader picked, as distinct from the one the provider
        # reported. Follow-ups read this so they stay on the original model.
        "ALTER TABLE paper_notes ADD COLUMN IF NOT EXISTS requested_model TEXT",
        # The trail of tool calls that produced a note's answer (SECTION /
        # SEARCH / READ / WEB, each with what it asked for and what came back).
        # Persisted so a note reopened later still shows how it was grounded,
        # not just what it concluded.
        "ALTER TABLE paper_notes ADD COLUMN IF NOT EXISTS agent_steps JSONB",
        # Which surface a note belongs to: 'anchor' (a margin card beside a
        # passage) or 'document' (asked about the whole paper from the panel).
        # Defaults to 'anchor' so every pre-existing note stays in the margin.
        "ALTER TABLE paper_notes ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'anchor'",
        # A reader-chosen display name for a paper, overriding the uploaded
        # filename. NULL means "no override" — the filename still shows.
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS title TEXT",
        # The desk. Created here as well as in schema.sql because the
        # split-on-semicolon runner can leave a CREATE TABLE unapplied, and
        # every ALTER below would then fail against a table that never existed.
        """CREATE TABLE IF NOT EXISTS studies (
            id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            name TEXT NOT NULL,
            description TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )""",
        """CREATE TABLE IF NOT EXISTS study_papers (
            study_id UUID NOT NULL REFERENCES studies(id) ON DELETE CASCADE,
            document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            position INTEGER NOT NULL DEFAULT 0,
            added_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (study_id, document_id)
        )""",
        """CREATE TABLE IF NOT EXISTS sticky_notes (
            id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            body TEXT NOT NULL DEFAULT '',
            color TEXT NOT NULL DEFAULT 'yellow',
            pinned BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )""",
        """CREATE TABLE IF NOT EXISTS sticky_note_papers (
            sticky_id UUID NOT NULL REFERENCES sticky_notes(id) ON DELETE CASCADE,
            document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            PRIMARY KEY (sticky_id, document_id)
        )""",
        # Sticky notes gained a board, a scope, and an author.
        "ALTER TABLE sticky_notes ADD COLUMN IF NOT EXISTS board TEXT NOT NULL DEFAULT 'universal'",
        "ALTER TABLE sticky_notes ADD COLUMN IF NOT EXISTS study_id UUID REFERENCES studies(id) ON DELETE SET NULL",
        "ALTER TABLE sticky_notes ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL DEFAULT 'user'",
        "ALTER TABLE sticky_notes ADD COLUMN IF NOT EXISTS author_model TEXT",
        "CREATE INDEX IF NOT EXISTS idx_sticky_notes_board ON sticky_notes (board, study_id)",
        # Which study's chat a turn belongs to. NULL = the library-wide chat,
        # which is a real scope rather than a missing value.
        "ALTER TABLE conversation_turns ADD COLUMN IF NOT EXISTS study_id UUID REFERENCES studies(id) ON DELETE CASCADE",
        # The tool trail behind an assistant turn, same shape as paper_notes.
        "ALTER TABLE conversation_turns ADD COLUMN IF NOT EXISTS agent_steps JSONB",
        # Nested sub-threads for tangents (paper-free focus mode inside threads).
        # Main chat turns keep parent_turn_id = NULL. Sub-thread turns point to their parent.
        "ALTER TABLE conversation_turns ADD COLUMN IF NOT EXISTS parent_turn_id UUID REFERENCES conversation_turns(id) ON DELETE CASCADE",
        # Fraction (0-1) of progress within the current job status, e.g. pages
        # extracted so far / total pages while status='extracting'.
        "ALTER TABLE ingestion_jobs ADD COLUMN IF NOT EXISTS progress_fraction REAL",
        # Stable machine-readable failure codes, separate from display text.
        "ALTER TABLE ingestion_jobs ADD COLUMN IF NOT EXISTS error_code TEXT",
        # Raw HTML snapshot status for doc_kind='article' rows (see
        # raw_snapshot_pages below). Never affects `status` — a queued/failed
        # snapshot crawl doesn't block reading or chatting with the article.
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS raw_snapshot_status TEXT NOT NULL DEFAULT 'none'",
        # Created here too, same reasoning as studies/study_papers above: a
        # brand-new table is exactly as exposed to a partial split-on-`;` run
        # as they were, and this is the recovery path for that.
        """CREATE TABLE IF NOT EXISTS raw_snapshot_pages (
            id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            url TEXT NOT NULL,
            title TEXT,
            depth INT NOT NULL DEFAULT 0,
            storage_filename TEXT NOT NULL,
            byte_size INT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )""",
        "CREATE INDEX IF NOT EXISTS idx_raw_snapshot_pages_document ON raw_snapshot_pages(document_id, depth, created_at)",
        # Library semantic search (title + lead excerpt), computed lazily per
        # search rather than at ingestion — see the column's own comment in
        # schema.sql. Not run through the same vector(\d+) regex as schema.sql
        # (this file's statements are plain strings, not that one), so the
        # dimension is substituted here directly.
        f"ALTER TABLE documents ADD COLUMN IF NOT EXISTS search_embedding vector({settings.vector_dimension})",
        # See the column's own comment in schema.sql for what this gates.
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS strict_scope BOOLEAN NOT NULL DEFAULT TRUE",
        # Every document is scoped (2026-09-12): the Scoped/Open switch and
        # its endpoint are gone (Whole/Stepped already bounds what the
        # assistant sees), so any row flipped open while the switch existed
        # is put back. Idempotent: matches nothing once applied.
        "UPDATE documents SET strict_scope = TRUE WHERE strict_scope = FALSE",
        # References resolved before 2026-09-12 stored no PDF when Semantic
        # Scholar's openAccessPdf was null, although their arXiv id is one —
        # see semantic_scholar_client._to_match. Fill the link in once so
        # "Add to library" works on them without a re-resolve. Idempotent.
        """UPDATE paper_references
           SET resolved_pdf_url = 'https://arxiv.org/pdf/' || (external_ids->>'arxiv')
           WHERE resolve_status = 'resolved' AND resolved_pdf_url IS NULL
             AND COALESCE(external_ids->>'arxiv', '') <> ''""",
        # A reference added from a citation chip before 2026-09-12 was named
        # by its URL ("1512.03385.pdf"); the resolver's title was known all
        # along. Give those rows their title once. Idempotent.
        """UPDATE documents d SET title = r.resolved_title
           FROM paper_references r
           WHERE r.added_document_id = d.id AND d.title IS NULL
             AND COALESCE(r.resolved_title, '') <> ''""",
        # The library's "Done reading" shelf and its folders — see the columns'
        # own comments in schema.sql.
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS done_at TIMESTAMPTZ",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS done_folder TEXT",
        # A paper's own bibliography, parsed once from its References section
        # (see services/references.py) and resolved lazily per entry against
        # Semantic Scholar (search/semantic_scholar_client.py) — the backing
        # store for clickable in-body citations like "[12]". One row per
        # citation number per paper; UNIQUE lets the /references endpoint
        # insert on first parse and be a no-op on every read after.
        """CREATE TABLE IF NOT EXISTS paper_references (
            id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            ref_number INT NOT NULL,
            raw_text TEXT NOT NULL,
            citation_style TEXT,
            resolved_title TEXT,
            resolved_authors TEXT,
            resolved_year INT,
            resolved_pdf_url TEXT,
            external_ids JSONB,
            resolve_status TEXT NOT NULL DEFAULT 'pending',
            added_document_id UUID REFERENCES documents(id) ON DELETE SET NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (document_id, ref_number)
        )""",
        "ALTER TABLE paper_references ADD COLUMN IF NOT EXISTS citation_style TEXT",
        "CREATE INDEX IF NOT EXISTS idx_paper_references_document ON paper_references(document_id, ref_number)",
        # A paper resolving its OWN metadata (for BibTeX/CSV export,
        # services/export.py) is the same operation paper_references.resolve_
        # status already models for a CITATION's metadata — same
        # match_reference call, just queried with the paper's own title
        # instead of a bibliography entry's raw text. Columns rather than a
        # parallel one-row-per-document table: there is exactly one
        # resolution per document, unlike references which are many-per-
        # document.
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS resolved_authors TEXT",
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS resolved_year INTEGER",
        # pending | resolved | no_match | unavailable — identical semantics
        # to paper_references.resolve_status: resolved/no_match are final,
        # unavailable (no key, rate-limited, network error) is retried on
        # the next export rather than cached as a dead end.
        "ALTER TABLE documents ADD COLUMN IF NOT EXISTS self_resolve_status TEXT NOT NULL DEFAULT 'pending'",
        # The evidence check behind an AI answer (chat/grounding.py): one
        # verdict per claim — supported / partial / unsupported / uncited —
        # each pointing at the passage it was judged against. On paper_notes
        # for the reader's margin Q&A, on conversation_turns for book chat and
        # the desk (both persist there). NULL = not checked (feature off, or a
        # note from before this existed); the JSON's own `status` says
        # "verified" vs "unavailable" (judge failed) — never conflated.
        "ALTER TABLE paper_notes ADD COLUMN IF NOT EXISTS grounding JSONB",
        "ALTER TABLE conversation_turns ADD COLUMN IF NOT EXISTS grounding JSONB",
    ]

    for sql in critical_alters:
        try:
            # PostgreSQL aborts the whole transaction after one failed
            # statement. Keep recovery statements isolated so a missing
            # prerequisite does not prevent later independent repairs.
            async with engine.begin() as conn:
                await conn.execute(text(sql))
            logger.info(f"Ensured column: {sql.split('ADD COLUMN IF NOT EXISTS ')[-1].split()[0]}")
        except Exception as e:
            # Not fatal — the column may already exist or the DB is in a weird state.
            logger.debug(f"Ensure column skipped: {sql} -> {e}")

    await _relax_password_hash()
