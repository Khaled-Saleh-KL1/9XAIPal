"""A second look at words MinerU skipped: found by the PDF's text layer, read again from the page picture."""
import json

import fitz

from app.extraction import second_look


def page_pdf(path, *lines, rotation=0):
    """lines: (x, y, text, grey level: 0 black, 1 white)."""
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    for x, y, text, grey in lines:
        page.insert_text((x, y), text, fontsize=11, color=(grey, grey, grey))
    page.set_rotation(rotation)
    doc.save(path)
    doc.close()
    return path


def norm(box, width=612, height=792):
    return [round(box[0] / width * 1000), round(box[1] / height * 1000),
            round(box[2] / width * 1000), round(box[3] / height * 1000)]


def reading(out_dir, entries, middle=None):
    folder = out_dir / "paper" / "auto"
    folder.mkdir(parents=True)
    (folder / "paper_content_list.json").write_text(json.dumps(entries))
    (folder / "paper_middle.json").write_text(json.dumps(middle or {}))
    return folder / "paper_content_list.json"


def bands(sheet_pdf):
    """Each cut-out on each sheet, boxed as the reader would box it."""
    found = []
    with fitz.open(sheet_pdf) as doc:
        for index, page in enumerate(doc):
            for info in page.get_image_info():
                found.append((index, norm(info["bbox"], page.rect.width, page.rect.height)))
    return found


class Reader:
    def __init__(self, fail=False):
        self.calls, self.fail, self.seen = 0, fail, []

    def __call__(self, sheet_pdf, out_dir):
        self.calls += 1
        if self.fail:
            raise RuntimeError("reader down")
        self.seen = bands(sheet_pdf)
        reading(out_dir, [{"type": "text", "text": f"read {n}", "bbox": box, "page_idx": page}
                          for n, (page, box) in enumerate(self.seen)])


def texts(content_list):
    return [e.get("text") for e in json.loads(content_list.read_text())]


TITLE = {"type": "text", "text": "Purchase Order", "bbox": norm((20, 28, 200, 46)), "page_idx": 0}
FOOT = {"type": "text", "text": "Thank you", "bbox": norm((20, 388, 200, 406)), "page_idx": 0}


def test_a_skipped_line_is_read_again_and_put_where_it_sits(tmp_path):
    pdf = page_pdf(tmp_path / "p.pdf", (24, 40, "Purchase Order", 0), (200, 100, "Northwind Fasteners Ltd", 0),
                   (24, 200, "HIDDEN WORDS NOBODY SEES", 1), (24, 400, "Thank you", 0))
    content = reading(tmp_path / "out", [TITLE, FOOT])
    reader = Reader()
    assert second_look.take(pdf, tmp_path / "out", 0, 0, reader) == 1
    assert len(reader.seen) == 1                       # the white text was never sent
    assert texts(content) == ["Purchase Order", "read 0", "Thank you"]


def test_nothing_skipped_means_no_second_reading(tmp_path):
    pdf = page_pdf(tmp_path / "p.pdf", (24, 40, "Purchase Order", 0))
    reading(tmp_path / "out", [TITLE])
    reader = Reader()
    assert second_look.take(pdf, tmp_path / "out", 0, 0, reader) == 0 and reader.calls == 0


def test_text_filed_inside_another_block_is_not_read_twice(tmp_path):
    pdf = page_pdf(tmp_path / "p.pdf", (24, 40, "Purchase Order", 0), (24, 100, "A heading over a table", 0))
    middle = {"pdf_info": [{"page_size": [612, 792], "preproc_blocks": [
        {"type": "table", "bbox": [20, 140, 300, 200],
         "blocks": [{"type": "table_caption", "bbox": [20, 86, 300, 106]}]}]}]}
    content = reading(tmp_path / "out", [TITLE], middle)
    assert second_look.take(pdf, tmp_path / "out", 0, 0, Reader()) == 0
    assert texts(content) == ["Purchase Order"]


def test_figure_labels_line_numbers_and_equation_numbers_are_left(tmp_path):
    pdf = page_pdf(tmp_path / "p.pdf", (60, 190, "Input layer", 0), (20, 300, "054", 0), (500, 320, "(1)", 0),
                   (200, 500, "Due 2026-02-20", 0))
    figure = {"type": "image", "bbox": norm((50, 200, 400, 420)), "page_idx": 0}
    content = reading(tmp_path / "out", [figure])
    assert second_look.take(pdf, tmp_path / "out", 0, 0, Reader()) == 1
    assert texts(content) == [None, "read 0"]


def test_pages_of_a_later_batch_and_a_turned_page(tmp_path):
    doc = fitz.open()
    doc.new_page()
    page = doc.new_page(width=612, height=792)
    page.insert_text((100, 592), "Northwind Fasteners Ltd", fontsize=11, rotate=90)   # upright once turned
    page.set_rotation(90)
    doc.save(tmp_path / "p.pdf")
    content = reading(tmp_path / "out", [])
    reader = Reader()
    assert second_look.take(tmp_path / "p.pdf", tmp_path / "out", 1, 1, reader) == 1
    [entry] = json.loads(content.read_text())
    assert entry["page_idx"] == 0                      # counted from the batch's first page, as the reader does
    x0, y0, x1, y1 = entry["bbox"]
    assert 240 < x0 < 252 and x1 - x0 > y1 - y0        # where it shows on the turned page


def test_a_reading_without_boxes_is_not_read_again(tmp_path):
    pdf = page_pdf(tmp_path / "p.pdf", (200, 100, "Northwind Fasteners Ltd", 0))
    content = reading(tmp_path / "out", [{"type": "text", "text": "Purchase Order", "page_idx": 0}])
    reader = Reader()
    assert second_look.take(pdf, tmp_path / "out", 0, 0, reader) == 0 and reader.calls == 0
    assert texts(content) == ["Purchase Order"]


def test_a_failed_second_look_leaves_the_reading_alone(tmp_path):
    pdf = page_pdf(tmp_path / "p.pdf", (200, 100, "Northwind Fasteners Ltd", 0))
    content = reading(tmp_path / "out", [TITLE])
    assert second_look.take(pdf, tmp_path / "out", 0, 0, Reader(fail=True)) == 0
    assert texts(content) == ["Purchase Order"]
    assert second_look.take(tmp_path / "missing.pdf", tmp_path / "out", 0, 0, Reader()) == 0


def test_a_recovered_label_goes_before_its_value_on_the_same_line():
    entries = [{"text": "PO-7731", "bbox": [330, 98, 400, 112], "page_idx": 0},
               {"text": "next line", "bbox": [40, 130, 200, 145], "page_idx": 0}]
    piece = (0, fitz.Rect(24, 80, 54, 92), "Date:")
    merged = second_look._merge(entries, [(piece, "Date:")], [(612, 792)])
    assert [e["text"] for e in merged] == ["Date:", "PO-7731", "next line"]


def test_the_extraction_takes_the_second_look(tmp_path, monkeypatch):
    from app.core.config import settings
    from app.extraction import mineru_client

    pdf = page_pdf(tmp_path / "paper.pdf", (24, 40, "Purchase Order", 0), (200, 100, "Northwind Fasteners Ltd", 0))
    reader, runs = Reader(), []

    def cli(binary, source, out_dir, api_url, env, page_range, timeout=None):
        runs.append(source.name)
        assert (timeout is None) == (source == pdf)
        if source == pdf:
            reading(out_dir, [TITLE])
            (out_dir / "paper" / "auto" / "paper.md").write_text("# Purchase Order")
        else:
            reader(source, out_dir)

    monkeypatch.setattr(mineru_client, "extracted_dir", lambda: tmp_path / "extracted")
    monkeypatch.setattr(mineru_client.shutil, "which", lambda _b: "/usr/bin/mineru")
    monkeypatch.setattr(mineru_client, "_build_mineru_env", lambda: {})
    monkeypatch.setattr(mineru_client, "_shared_mineru_url", lambda: "http://reader.test")
    monkeypatch.setattr(mineru_client, "_run_mineru_cli", cli)
    monkeypatch.setattr(settings, "allow_pymupdf_fallback", False)
    out, extractor = mineru_client.extract_pdf_sync(pdf, "doc-1")
    assert runs == ["paper.pdf", "cut-outs.pdf"] and extractor == "mineru"
    assert texts(mineru_client.find_content_list(out)) == ["Purchase Order", "read 0"]


def test_text_recovered_on_an_empty_page_goes_before_the_later_pages():
    later = {"type": "text", "text": "page two", "bbox": norm((20, 28, 200, 46)), "page_idx": 1}
    earlier = {"type": "text", "text": "page one", "bbox": norm((20, 28, 200, 46)), "page_idx": 0}
    piece = lambda page: ((page, fitz.Rect(20, 100, 200, 118), "x"), f"found {page}")
    sizes = [(612, 792)] * 3
    merged = second_look._merge([later], [piece(0)], sizes)
    assert [e["text"] for e in merged] == ["found 0", "page two"]
    merged = second_look._merge([earlier, {**later, "page_idx": 2}], [piece(1)], sizes)
    assert [e["text"] for e in merged] == ["page one", "found 1", "page two"]


def test_a_failed_write_keeps_the_first_reading_whole(tmp_path, monkeypatch):
    pdf = page_pdf(tmp_path / "p.pdf", (24, 40, "Purchase Order", 0), (200, 100, "Northwind Fasteners Ltd", 0))
    content = reading(tmp_path / "out", [TITLE])
    before = content.read_text()

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(second_look.os, "replace", broken)
    assert second_look.take(pdf, tmp_path / "out", 0, 0, Reader()) == 0
    assert content.read_text() == before
    assert [p.name for p in content.parent.glob("*.tmp")] == []


def test_a_huge_box_is_drawn_within_the_pixel_limit(tmp_path):
    doc = fitz.open()
    page = doc.new_page(width=14400, height=14400)
    page.insert_text((100, 8000), "BIG", fontsize=5000)
    doc.save(tmp_path / "huge.pdf")
    doc.close()
    with fitz.open(tmp_path / "huge.pdf") as doc:
        box = fitz.Rect(0, 0, 14400, 14400)
        slots = second_look._draw_sheets(doc, 0, [(0, box, "BIG")], tmp_path / "sheets.pdf")
    assert slots
    with fitz.open(tmp_path / "sheets.pdf") as sheets:
        info = sheets[0].get_image_info()[0]
        assert info["width"] * info["height"] <= second_look.render.MAX_PIXELS
