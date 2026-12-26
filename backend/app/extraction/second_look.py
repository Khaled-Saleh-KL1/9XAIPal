"""A second look at words MinerU skipped.

MinerU's layout step sometimes draws no box round a short piece of text standing on its own, and it reads only inside
boxes, so the piece is lost. The PDF's text layer says WHERE such words are. What they say is read again from the page
picture, so text nobody can see is still never taken in: its cut-out is blank."""
from __future__ import annotations

import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path
from typing import Callable

import fitz  # PyMuPDF

from app.core.logging import get_logger
from app.extraction import render

logger = get_logger(__name__)

MAX_PIECES = 60                  # per run of the reader
MAX_WORDS = 20_000               # per page; a dense page has a few thousand, and comparing costs words x boxes
DPI = 200
SHEET = fitz.Rect(0, 0, 595, 842)
TOP, SIDE, GAP = 86, 36, 32      # the reader drops what sits at the very top as a running header
MIN_CONTRAST = 64                # fainter than this and a person does not see it either
NEAR_ART = 24                    # points: text this close to a figure is its label, not part of the reading
_REFERENCE = re.compile(r"[\(\[]\d{1,3}[\)\]]|\d{1,3}\.")
_ART = ("image", "chart")


def _four(box) -> bool:
    return isinstance(box, (list, tuple)) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box)


def _worth_reading(text: str) -> bool:
    if any(c.isalpha() and not unicodedata.name(c, "").startswith("LATIN") for c in text):
        return False                                    # the second look reads Latin letters only
    if sum(c.isalnum() for c in text) < 2 or _REFERENCE.fullmatch(text):
        return False
    # Bare whole numbers are line numbers, page numbers and axis ticks; dates and amounts have marks in them.
    return any(c.isalpha() for c in text) or bool(re.search(r"\d[.,:/-]\d", text))


def _clash(one: fitz.Rect, other: fitz.Rect) -> bool:
    """Whether the two overlap by much of the smaller one: then reading `one` would read `other`'s words twice."""
    across, down = min(one.x1, other.x1) - max(one.x0, other.x0), min(one.y1, other.y1) - max(one.y0, other.y0)
    return across > 0 and down > 0 and across * down > 0.3 * min(one.width * one.height, other.width * other.height)


def _skipped(words: list, covered: list, art: list) -> list[tuple[fitz.Rect, str]]:
    """The words of a page outside every box, joined into pieces of a line."""
    rows: list[list] = []
    for rect, text in sorted(words, key=lambda w: (w[0].y0 + w[0].y1) / 2):
        centre = fitz.Point((rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2)
        if rect.height < 4 or any(b.x0 - 2 <= centre.x <= b.x1 + 2 and b.y0 - 2 <= centre.y <= b.y1 + 2 for b in covered):
            continue
        if rows and abs(centre.y - (rows[-1][0][0].y0 + rows[-1][0][0].y1) / 2) <= rect.height / 2:
            rows[-1].append((rect, text))
        else:
            rows.append([(rect, text)])
    pieces = []
    for row in rows:
        runs: list[list] = []
        for rect, text in sorted(row, key=lambda w: w[0].x0):
            if runs and rect.x0 - runs[-1][-1][0].x1 <= 2.5 * rect.height:
                runs[-1].append((rect, text))
            else:
                runs.append([(rect, text)])
        for run in runs:
            text = " ".join(t for _, t in run)
            pad = 0.3 * max(r.height for r, _ in run)
            box = fitz.Rect(min(r.x0 for r, _ in run) - pad, min(r.y0 for r, _ in run) - pad,
                            max(r.x1 for r, _ in run) + pad, max(r.y1 for r, _ in run) + pad)
            near = box + (-NEAR_ART, -NEAR_ART, NEAR_ART, NEAR_ART)
            if _worth_reading(text) and not any(_clash(box, c) for c in covered) and not any(near.intersects(a) for a in art):
                pieces.append((box, text))
    return pieces


def _blocks(node, inside_art=False):
    """Every box in MinerU's notes, with whether it belongs to a figure."""
    if isinstance(node, dict):
        inside_art = inside_art or str(node.get("type", "")).startswith(_ART)
        if _four(node.get("bbox")):
            yield node["bbox"], inside_art
        for value in node.values():
            yield from _blocks(value, inside_art)
    elif isinstance(node, list):
        for value in node:
            yield from _blocks(value, inside_art)


def _covered(out_dir: Path, entries: list, sizes: list) -> tuple[dict, dict]:
    """Where the reader did look, page by page, and which of those places are figures. Its own notes add what it
    filed inside another block (a caption, a footnote) or set aside (a running header, a page number)."""
    covered: dict[int, list] = {}
    art: dict[int, list] = {}

    def add(page: int, box, width: float, height: float, is_art: bool) -> None:
        if 0 <= page < len(sizes):
            across, down = sizes[page][0] / width, sizes[page][1] / height
            rect = fitz.Rect(box[0] * across, box[1] * down, box[2] * across, box[3] * down)
            covered.setdefault(page, []).append(rect)
            if is_art:
                art.setdefault(page, []).append(rect)

    for entry in entries:
        if isinstance(entry.get("page_idx"), int) and _four(entry.get("bbox")):
            add(entry["page_idx"], entry["bbox"], 1000, 1000, str(entry.get("type", "")).startswith(_ART))
    for notes in Path(out_dir).rglob("*middle.json"):
        for offset, page in enumerate(json.loads(notes.read_text(encoding="utf-8")).get("pdf_info", [])):
            size = page.get("page_size")
            if not (isinstance(size, list) and len(size) == 2 and all(size)):
                continue
            for key in ("preproc_blocks", "para_blocks", "discarded_blocks"):
                for box, is_art in _blocks(page.get(key, [])):
                    add(offset, box, *size, is_art)
    return covered, art


def _content_list(out_dir: Path) -> Path | None:
    found = list(Path(out_dir).rglob("*_content_list.json"))
    return max(found, key=lambda f: f.stat().st_size) if found else None


def _draw_sheets(document, first: int, pieces: list, path: Path) -> list[tuple]:
    """Put a picture of each piece, one under another, on white sheets. Returns (piece, sheet, top, bottom)."""
    sheets = fitz.open()
    slots, sheet, y = [], None, TOP
    for piece in pieces:
        offset, box, _ = piece
        page = document[first + offset]
        pix = page.get_pixmap(matrix=render.matrix(box & page.rect, DPI / 72), clip=box & page.rect, alpha=False)
        grey = fitz.Pixmap(fitz.csGRAY, pix).samples
        if not grey or max(grey) - min(grey) < MIN_CONTRAST:
            continue                                    # nothing to see there
        width, height = pix.width * 72 / DPI, pix.height * 72 / DPI
        scale = min(1.0, (SHEET.width - 2 * SIDE) / width, (SHEET.height - TOP - SIDE) / height)
        width, height = width * scale, height * scale
        if sheet is None or y + height > SHEET.height - SIDE:
            sheet, y = sheets.new_page(width=SHEET.width, height=SHEET.height), TOP
        sheet.insert_image(fitz.Rect(SIDE, y, SIDE + width, y + height), pixmap=pix)
        slots.append((piece, len(sheets) - 1, y - GAP / 3, y + height + GAP / 3))
        y += height + GAP
    if slots:
        sheets.save(path)
    sheets.close()
    return slots


def _read_back(entries: list, slots: list) -> list[tuple]:
    """(piece, text) for what was read at each cut-out. A block that runs over several of them belongs to none."""
    found: dict[int, list] = {}
    for entry in entries:
        box, sheet = entry.get("bbox"), entry.get("page_idx", 0)
        text = " ".join(str(entry.get("text") or "").split())
        if not text or not _four(box):
            continue
        top, bottom = box[1] / 1000 * SHEET.height, box[3] / 1000 * SHEET.height
        over = [n for n, s in enumerate(slots) if s[1] == sheet and top < (s[2] + s[3]) / 2 < bottom]
        holding = [n for n, s in enumerate(slots) if s[1] == sheet and s[2] <= (top + bottom) / 2 <= s[3]]
        if len(over) <= 1 and len(holding) == 1:
            found.setdefault(holding[0], []).append((box[0], text))
    return [(slots[n][0], " ".join(t for _, t in sorted(found[n]))) for n in sorted(found)]


def _after(other, box) -> bool:
    """Whether the entry at `other` is read after `box`: lower down, or further right on the same line."""
    shared = min(other[3], box[3]) - max(other[1], box[1])
    if shared > 0.5 * min(other[3] - other[1], box[3] - box[1]):
        return other[0] > box[0]
    return other[1] > box[1]


def _merge(entries: list, found: list, sizes: list) -> list:
    """The reader's entries with the new ones put under the text above them in the same column."""
    merged = list(entries)
    for (page, rect, _), text in sorted(found, key=lambda f: (f[0][0], f[0][1].y0, f[0][1].x0)):
        width, height = sizes[page]
        box = [round(max(0.0, min(1.0, v / s)) * 1000) for v, s in zip(rect, (width, height, width, height))]
        entry = {"type": "text", "text": text, "bbox": box, "page_idx": page}
        here = [i for i, e in enumerate(merged) if e.get("page_idx") == page and _four(e.get("bbox"))]
        above = [i for i in here if not _after(merged[i]["bbox"], box)
                 and merged[i]["bbox"][0] < box[2] and merged[i]["bbox"][2] > box[0]]
        below = [i for i in here if _after(merged[i]["bbox"], box)]
        later = [i for i, e in enumerate(merged) if isinstance(e.get("page_idx"), int) and e["page_idx"] > page]
        if above:
            at = max(above, key=lambda i: merged[i]["bbox"][1]) + 1
        else:
            at = below[0] if below else here[-1] + 1 if here else later[0] if later else len(merged)
        merged.insert(at, entry)
    return merged


def _replace(path: Path, text: str) -> None:
    """Swap in the new content in one step, so a failure or a kill never leaves half a file."""
    handle, temporary = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def take(pdf_path: Path, out_dir: Path, first: int, last: int, read: Callable[[Path, Path], None]) -> int:
    """Read again what the run in ``out_dir`` (pages ``first``..``last``, 0-based) skipped and add it to its
    content_list.json. ``read(sheet_pdf, folder)`` runs the reader on the cut-outs. Returns how many pieces were added.
    Best effort: the first reading stands when anything here fails."""
    try:
        content = _content_list(out_dir)
        if content is None:
            return 0
        entries = json.loads(content.read_text(encoding="utf-8"))
        with fitz.open(pdf_path) as document:
            numbers = range(first, min(last + 1, document.page_count))
            sizes = [(document[n].rect.width, document[n].rect.height) for n in numbers]
            covered, art = _covered(out_dir, entries, sizes)
            # A page that was read but gives no box does not say where MinerU looked: reading it again would double it.
            read_pages = {e["page_idx"] for e in entries if isinstance(e.get("page_idx"), int)}
            pieces = []
            for offset, number in enumerate(numbers):
                if offset in read_pages and offset not in covered:
                    continue
                page = document[number]
                # Text comes back in the unturned page's space; the reader's boxes are on the page as shown.
                raw = page.get_text("words")
                if len(raw) > MAX_WORDS:
                    continue
                words = [(fitz.Rect(w[:4]) * page.rotation_matrix, w[4]) for w in raw]
                for box, text in _skipped(words, covered.get(offset, []), art.get(offset, [])):
                    pieces.append((offset, box, text))
                if len(pieces) >= MAX_PIECES:
                    break
            if not pieces:
                return 0
            with tempfile.TemporaryDirectory() as folder:
                sheet_pdf, again = Path(folder) / "cut-outs.pdf", Path(folder) / "reading"
                slots = _draw_sheets(document, first, pieces[:MAX_PIECES], sheet_pdf)
                if not slots:
                    return 0
                read(sheet_pdf, again)
                second = _content_list(again)
                found = _read_back(json.loads(second.read_text(encoding="utf-8")), slots) if second else []
        if found:
            _replace(content, json.dumps(_merge(entries, found, sizes), ensure_ascii=False))
        return len(found)
    except Exception as error:
        logger.warning(f"[second-look] skipped: {type(error).__name__}: {error}")
        return 0
