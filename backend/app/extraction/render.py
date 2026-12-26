"""A ceiling on the size of a rendered page picture.

A PDF may declare a page of any size, so a small file can ask for gigabytes of pixels. Real pages stay far below the
ceiling (an A0 poster at 144 dpi is 16 million), and a bigger one is drawn at a lower resolution, not refused."""
from __future__ import annotations

import fitz  # PyMuPDF

MAX_PIXELS = 25_000_000


def dpi(rect, wanted: float) -> float:
    """The resolution to draw ``rect`` at: ``wanted``, or less when the picture would pass MAX_PIXELS."""
    return matrix(rect, wanted / 72).a * 72


def matrix(rect, zoom: float) -> "fitz.Matrix":
    """The matrix for drawing ``rect`` (in points) at ``zoom``, lowered when the picture would pass MAX_PIXELS."""
    area = abs(rect.width * rect.height)
    if area * zoom * zoom > MAX_PIXELS:
        zoom = (MAX_PIXELS * 0.99 / area) ** 0.5
    return fitz.Matrix(zoom, zoom)
