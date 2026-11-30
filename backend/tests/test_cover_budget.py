"""render_cover stays inside a pixel budget and does not retry failed renders."""

import pytest

fitz = pytest.importorskip("fitz")

from uuid import uuid4

from app.services import covers


@pytest.fixture
def storage(monkeypatch, tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "covers").mkdir()
    monkeypatch.setattr(covers, "assets_dir", lambda: tmp_path / "assets")
    monkeypatch.setattr(covers, "covers_dir", lambda: tmp_path / "covers")
    monkeypatch.setattr(covers, "documents_dir", lambda: tmp_path / "documents")
    return tmp_path


def _pdf(path, width, height):
    doc = fitz.open()
    doc.new_page(width=width, height=height)
    doc.save(str(path))
    doc.close()


def test_normal_page_is_480_wide(storage):
    doc_id = uuid4()
    _pdf(storage / "assets" / f"{doc_id}.pdf", 612, 792)
    out = covers.render_cover(doc_id, None)
    pix = fitz.Pixmap(str(out))
    assert pix.width == 480


def test_extreme_aspect_page_is_clamped_to_budget(storage, monkeypatch):
    seen = []
    real = fitz.Page.get_pixmap

    def spy(self, *a, matrix=None, **kw):
        seen.append(matrix)
        return real(self, *a, matrix=matrix, **kw)

    monkeypatch.setattr(fitz.Page, "get_pixmap", spy)
    doc_id = uuid4()
    # 1 pt wide, 5000 pt tall: unclamped zoom (480x) would render 480 x 2.4M px.
    _pdf(storage / "assets" / f"{doc_id}.pdf", 10, 5000)
    covers.render_cover(doc_id, None)
    assert seen, "page was never rendered"
    m = seen[0]
    pixels = (10 * m.a) * (5000 * m.d)
    assert pixels <= covers._MAX_PIXELS * 1.01


def test_failed_render_is_cached_and_not_retried(storage, monkeypatch):
    doc_id = uuid4()
    (storage / "assets" / f"{doc_id}.pdf").write_bytes(b"not a pdf at all")
    calls = []
    real_open = fitz.open

    def counting_open(*a, **kw):
        calls.append(1)
        return real_open(*a, **kw)

    monkeypatch.setattr(fitz, "open", counting_open)
    assert covers.render_cover(doc_id, None) is None
    assert covers.render_cover(doc_id, None) is None
    assert len(calls) == 1


def test_delete_cover_clears_the_failure_marker(storage):
    doc_id = uuid4()
    (storage / "assets" / f"{doc_id}.pdf").write_bytes(b"not a pdf at all")
    covers.render_cover(doc_id, None)
    covers.delete_cover(doc_id)
    assert not list((storage / "covers").iterdir())


def test_failure_marker_expires_after_a_day(storage, monkeypatch):
    import os, time

    doc_id = uuid4()
    pdf = storage / "assets" / f"{doc_id}.pdf"
    pdf.write_bytes(b"not a pdf at all")
    assert covers.render_cover(doc_id, None) is None
    marker = covers._failed_marker(doc_id)
    assert marker.exists()
    # Fixed since: a valid PDF is now there. Fresh marker -> still no retry.
    _pdf(pdf, 612, 792)
    assert covers.render_cover(doc_id, None) is None
    old = time.time() - 25 * 3600
    os.utime(marker, (old, old))
    out = covers.render_cover(doc_id, None)
    assert out is not None and out.exists()
    assert not marker.exists()
