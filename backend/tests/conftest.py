import os

import pytest
from contextlib import contextmanager
from sqlalchemy import text
from app.core.config import settings
from app.database.connection import engine, async_session_factory
from app.database.migrations import apply_migrations


def _guard_destructive_db() -> None:
    """Refuse to run against a database that is not a throwaway.

    Every test truncates `documents`, `studies`, `sticky_notes`, `users`
    CASCADE, which takes chunks, assets, conversations, notes, and everything
    owned by a test user with it. Pointed at the development database that
    silently destroys the user's whole library — uploaded papers vanish from
    the UI and only the PDFs on disk survive. This has happened.

    The suite therefore only runs when POSTGRES_DB names a test database, or
    when the operator has explicitly said they accept the wipe:

        POSTGRES_DB=9xaipal_test pytest
        ALLOW_DESTRUCTIVE_TESTS=1 pytest      # I know, do it anyway
    """
    if os.getenv("ALLOW_DESTRUCTIVE_TESTS") == "1":
        return
    db = settings.postgres_db
    if "test" in db.lower():
        return
    pytest.exit(
        f"\n\nRefusing to run: POSTGRES_DB={db!r} does not look like a test "
        "database, and every test truncates `documents CASCADE` — running "
        "here would delete your library.\n\n"
        "  Use a scratch database:   POSTGRES_DB=9xaipal_test pytest\n"
        "  Or accept the wipe:       ALLOW_DESTRUCTIVE_TESTS=1 pytest\n",
        returncode=2,
    )


@pytest.fixture(autouse=True)
async def setup_and_clean_db():
    _guard_destructive_db()

    # Apply migrations to ensure tables exist
    await apply_migrations()

    # Truncate tables for a clean slate
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE TABLE documents, studies, sticky_notes, users CASCADE"))
        
    yield
    
    # Optional cleanup after test
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE TABLE documents, studies, sticky_notes, users CASCADE"))
        
    # Dispose of engine connection pool to prevent "attached to a different loop" errors
    await engine.dispose()

@pytest.fixture
async def db_session():
    async with async_session_factory() as session:
        yield session


@pytest.fixture
def db_session_sync():
    from app.database.connection import sync_session_factory
    session = sync_session_factory()
    try:
        yield session
    finally:
        session.close()


class _OcrGates:
    """Stand-in for the Redis gates around Arabic OCR requests: no sleeping, no
    state shared between tests; records what the client asked for."""

    def __init__(self):
        self.paced: list[tuple[str, float]] = []
        self.held: list[str] = []
        self.blocked: dict[str, float] = {}
        self.turn = 0

    def acquire_sync(self, name, interval):
        self.paced.append((name, interval))

    @contextmanager
    def exclusive_sync(self, name, hold_seconds):
        self.held.append(name)
        yield

    def next_turn_sync(self, name):
        return self.turn

    def set_blocked_sync(self, name, seconds):
        self.blocked[name] = seconds

    def is_blocked_sync(self, name):
        return name in self.blocked


@pytest.fixture(autouse=True)
async def fresh_redis():
    """The request path keeps one Redis client, and each test has its own event loop. The daily counters
    (app/core/quota.py) are cleared too, or they would add up over the whole run."""
    import app.core.redis as redis_module

    redis_module._client = None
    async for key in redis_module.get_redis().scan_iter("quota:*"):
        await redis_module.get_redis().delete(key)
    yield
    await redis_module.close_redis()


@pytest.fixture(autouse=True)
def ocr_gates(monkeypatch):
    from app.extraction import gemini_ocr_client

    gates = _OcrGates()
    monkeypatch.setattr(gemini_ocr_client, "rate_limit", gates)
    return gates
