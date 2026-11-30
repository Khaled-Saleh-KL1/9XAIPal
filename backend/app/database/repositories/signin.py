"""Sign-in provider tables: Firebase password-account records and outside identities."""

from typing import Optional
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def lock_user(session: AsyncSession, user_id: UUID) -> Optional[dict]:
    """Lock the user's row for the rest of the transaction and return it (None if gone).
    Linking a Google identity and recording a password account both take this lock first, so
    one cannot slip in between the other's check and write: whichever comes second sees the
    first one's committed result."""
    result = await session.execute(
        text("SELECT id, email, password_hash, local_password_disabled FROM users WHERE id = :u FOR UPDATE"),
        {"u": user_id},
    )
    row = result.mappings().first()
    return dict(row) if row else None


async def get_identity(session: AsyncSession, provider: str, subject: str) -> Optional[dict]:
    result = await session.execute(
        text("SELECT provider, subject, user_id FROM identities WHERE provider = :p AND subject = :s"),
        {"p": provider, "s": subject},
    )
    row = result.mappings().first()
    return dict(row) if row else None


async def has_identity(session: AsyncSession, user_id: UUID, provider: str) -> bool:
    result = await session.execute(
        text("SELECT 1 FROM identities WHERE user_id = :u AND provider = :p LIMIT 1"),
        {"u": user_id, "p": provider},
    )
    return result.first() is not None


async def add_identity(session: AsyncSession, user_id: UUID, provider: str, subject: str) -> None:
    await session.execute(
        text("INSERT INTO identities (provider, subject, user_id) VALUES (:p, :s, :u)"),
        {"p": provider, "s": subject, "u": user_id},
    )


async def get_active_record(session: AsyncSession, user_id: UUID) -> Optional[dict]:
    """The user's Firebase password record that has not been revoked, if any."""
    result = await session.execute(
        text("SELECT * FROM password_accounts WHERE user_id = :u AND NOT revoked ORDER BY created_at DESC LIMIT 1"),
        {"u": user_id},
    )
    row = result.mappings().first()
    return dict(row) if row else None


async def insert_record(
    session: AsyncSession,
    *,
    uid: str,
    user_id: UUID,
    email: str,
    origin: str,
    baseline_ms: int,
    proven: bool,
) -> bool:
    """Record an account OUR routes created. Refused (False) when the user has a
    Google identity: a password identity is never joined to such a user."""
    await lock_user(session, user_id)  # see lock_user: serialises against a concurrent Google link
    result = await session.execute(
        text("""
            INSERT INTO password_accounts (uid, user_id, email, origin, baseline_ms, seen_ms, proven)
            SELECT :uid, :u, :email, :origin, :b, :b, :proven
            WHERE NOT EXISTS (SELECT 1 FROM identities WHERE user_id = :u AND provider = 'google')
            ON CONFLICT (uid) DO NOTHING
            RETURNING uid
        """),
        {"uid": uid, "u": user_id, "email": email, "origin": origin, "b": baseline_ms, "proven": proven},
    )
    return result.first() is not None


async def mark_proven(session: AsyncSession, uid: str, updated_ms: int) -> None:
    await session.execute(
        text("UPDATE password_accounts SET proven = TRUE, seen_ms = :ms WHERE uid = :uid AND NOT revoked"),
        {"uid": uid, "ms": updated_ms},
    )


async def set_seen(session: AsyncSession, uid: str, updated_ms: int) -> None:
    await session.execute(
        text("UPDATE password_accounts SET seen_ms = :ms WHERE uid = :uid"), {"uid": uid, "ms": updated_ms}
    )


async def revoke_records(session: AsyncSession, user_id: UUID) -> int:
    result = await session.execute(
        text("UPDATE password_accounts SET revoked = TRUE WHERE user_id = :u AND NOT revoked"), {"u": user_id}
    )
    return result.rowcount or 0


async def disable_local_password(session: AsyncSession, user_id: UUID) -> None:
    await session.execute(text("UPDATE users SET local_password_disabled = TRUE WHERE id = :u"), {"u": user_id})


async def mark_migrated(session: AsyncSession, user_id: UUID) -> None:
    await session.execute(
        text("UPDATE users SET firebase_migrated_at = NOW() WHERE id = :u AND firebase_migrated_at IS NULL"),
        {"u": user_id},
    )


async def delete_unused_user(session: AsyncSession, user_id: UUID) -> None:
    """Remove an account row that has no password, no record, no identity and no data."""
    await session.execute(
        text("""
            DELETE FROM users u
            WHERE u.id = :u AND u.password_hash IS NULL
              AND NOT EXISTS (SELECT 1 FROM password_accounts WHERE user_id = u.id)
              AND NOT EXISTS (SELECT 1 FROM identities WHERE user_id = u.id)
        """),
        {"u": user_id},
    )
