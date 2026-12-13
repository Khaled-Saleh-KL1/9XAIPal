"""Copy and verify existing 9XAIPal originals in the configured R2 bucket."""

import hashlib
from contextlib import closing
from uuid import UUID

from sqlalchemy import text

from app.core.paths import assets_dir, documents_dir
from app.database.connection import sync_session
from app.services import original_pdfs


def copy_existing_originals() -> tuple[int, int]:
    if not original_pdfs.enabled():
        raise SystemExit("R2_BUCKET is not configured")
    with sync_session() as session:
        paper_ids = session.scalars(text(
            "SELECT id FROM documents WHERE doc_kind IN ('book', 'paper')"
        )).all()

    verified = missing = 0
    for paper_id in paper_ids:
        with sync_session() as session:
            # Serialize the copy with any concurrent deletion of the paper.
            row = session.execute(text(
                "SELECT filename FROM documents WHERE id=:id AND doc_kind IN ('book', 'paper') FOR UPDATE"
            ), {"id": paper_id}).first()
            if row is None:
                continue
            copied = _copy_original(paper_id, row.filename)
            verified += copied is True
            missing += copied is False
    return verified, missing


def _copy_original(paper_id, filename) -> bool | None:
    legacy = assets_dir() / f"{UUID(str(paper_id))}.pdf"
    if not legacy.is_file() and filename:
        root = documents_dir().resolve()
        candidate = (root / filename).resolve()
        if candidate.parent == root:
            legacy = candidate
    if not legacy.is_file():
        return None if original_pdfs.remote_exists(paper_id) else False

    with legacy.open("rb") as file:
        expected = hashlib.file_digest(file, "sha256").hexdigest()
    if not original_pdfs.remote_exists(paper_id):
        original_pdfs.store(paper_id, legacy)
    stored = original_pdfs.download(paper_id)
    if stored is None:
        raise RuntimeError(f"R2 original disappeared during verification for {paper_id}")
    digest = hashlib.sha256()
    with closing(stored["Body"]) as body:
        for block in body.iter_chunks(chunk_size=1024 * 1024):
            digest.update(block)
    if digest.hexdigest() != expected:
        raise RuntimeError(f"R2 original differs from the local PDF for {paper_id}")
    return True


if __name__ == "__main__":
    verified, missing = copy_existing_originals()
    print(f"Verified {verified} originals in R2; {missing} database records have no original in either location.")
