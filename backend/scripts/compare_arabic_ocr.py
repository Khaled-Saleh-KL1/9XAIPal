"""Compare DeepSeek and the current Gemini model on Arabic pages with known text.

Needs DEEPSEEK_API_KEY and GEMINI_API_KEYS in the environment. Three pages, one request per page and model, no
retries. --dry-run draws the pages and calls nothing. In the running backend container, from the repository:
    docker compose -f backend/docker-compose.prod.yml exec -T api python - < backend/scripts/compare_arabic_ocr.py
"""

from __future__ import annotations

import argparse
import base64
import random
import re
import time
from collections import Counter
from pathlib import Path

import fitz
import httpx

from app.core.config import settings
from app.extraction.arabic_types import RenderedPage
from app.extraction.deepseek_ocr import read_page
from app.extraction.gemini_ocr_client import batch_prompt

PAGES = {
    "paragraphs": [
        "مقدمة في التعلم العميق",
        "تعتمد النماذج الحديثة على آلية attention لفهم العلاقات بين الكلمات في الجملة الواحدة. "
        "وقد أدى ظهور معمارية Transformer في عام 2017 إلى تحول كبير في معالجة اللغات الطبيعية.",
        "في هذه الدراسة اختبرنا 3 نماذج على 12500 جملة، وحقق النموذج الأفضل دقة بلغت 91.4% "
        "مقارنة مع 84.7% للنموذج الأساسي، مع تقليل زمن الاستجابة إلى 230 ms.",
    ],
    "table": [
        "نتائج التجارب",
        "يوضح الجدول التالي أداء كل نموذج على مجموعة الاختبار.",
        [["النموذج", "الدقة", "الزمن", "الحجم"],
         ["BERT", "٨٤٫٧", "١٢٠", "١١٠"],
         ["RoBERTa", "87.2", "135", "125"],
         ["T5", "89.9", "310", "892"],
         ["النموذج المقترح", "91.4", "230", "417"]],
        "بلغ مجموع العينات ١٢٥٠٠ عينة، منها ٢٥٠٠ للاختبار.",
    ],
    "scan": [
        "الخلاصة والتوصيات",
        "أظهرت النتائج أن استخدام retrieval augmented generation يقلل الأخطاء الواقعية بنسبة 37% "
        "عند الإجابة عن أسئلة المستخدمين، بشرط أن تكون المصادر حديثة وموثوقة.",
        "نوصي بإعادة التقييم كل 6 أشهر، وبتوسيع البيانات من 4800 وثيقة إلى 15000 وثيقة قبل نهاية 2027.",
    ],
}


def truth(blocks: list) -> str:
    return "\n".join(b if isinstance(b, str) else "\n".join(" ".join(row) for row in b) for b in blocks)


def render(name: str, blocks: list) -> bytes:
    """The page as a PNG, drawn with PyMuPDF (no browser needed, so it runs in the backend container)."""
    parts = []
    for index, block in enumerate(blocks):
        if isinstance(block, str):
            tag = "h2" if index == 0 else "p"
            parts.append(f'<{tag} dir="rtl">{block}</{tag}>')
        else:       # columns written right to left
            rows = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in reversed(row)) + "</tr>" for row in block)
            parts.append(f"<table>{rows}</table>")
    with fitz.open() as document:
        page = document.new_page(width=595, height=842)
        page.insert_htmlbox(
            fitz.Rect(40, 40, 555, 800), "".join(parts),
            # MuPDF mirrors the alignment of right-to-left text: "left" puts it on the right.
            css="* {font-family: serif; font-size: 15px; text-align: left} td {border: 1px solid black; padding: 4px 14px}")
        if name != "scan":
            return page.get_pixmap(dpi=150).tobytes("png")
        # A poor scan: low resolution, slightly turned, grey paper and speckles.
        pixmap = page.get_pixmap(matrix=fitz.Matrix(1.6, 1.6).prerotate(1.3), colorspace=fitz.csGRAY, alpha=False)
    random.seed(1)
    speckled = bytes(max(0, min(255, int(v * 0.8 + 35 + random.gauss(0, 18)))) for v in pixmap.samples)
    return fitz.Pixmap(fitz.csGRAY, pixmap.width, pixmap.height, speckled, False).tobytes("png")


def plain(text: str) -> str:
    text = re.sub(r"<!--.*?-->", " ", text)
    text = re.sub(r"^[\s|:-]+$", " ", text, flags=re.M)     # table rule lines
    return " ".join(re.sub(r"[#*|_`]", " ", text).split())


def cer(expected: str, got: str) -> float:
    a, b = plain(expected), plain(got)
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        previous, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (x != y))
    return row[-1] / len(a)


def wrong_numbers(expected: str, got: str) -> int:
    number = r"\d+(?:[.\u066b]\d+)?"     # \d also matches Arabic digits; a changed digit script counts as wrong
    return sum((Counter(re.findall(number, plain(expected))) - Counter(re.findall(number, plain(got)))).values())


def deepseek(page: RenderedPage) -> str:
    """The same request the app sends."""
    with httpx.Client() as client:
        return read_page(client, settings, page)[0]


def gemini(page: RenderedPage) -> str:
    png = base64.b64encode(page.png).decode("ascii")
    prompt = f"{batch_prompt((page,))}\nPAGE {page.page_number}"
    response = httpx.post(
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.arabic_gemini_printed_model}:generateContent",
        headers={"x-goog-api-key": settings.gemini_api_keys[0]},
        json={"contents": [{"parts": [{"text": prompt}, {"inline_data": {"mime_type": "image/png", "data": png}}]}],
              "generationConfig": {"thinkingConfig": {"thinkingLevel": "low"},
                                   "mediaResolution": "MEDIA_RESOLUTION_HIGH"}},
        timeout=120)
    response.raise_for_status()
    return "".join(p.get("text", "") for p in response.json()["candidates"][0]["content"]["parts"])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--keep", type=Path, help="folder to keep the page pictures in")
    args = parser.parse_args()
    for number, (name, blocks) in enumerate(PAGES.items(), 1):
        png = render(name, blocks)
        if args.keep:
            args.keep.mkdir(parents=True, exist_ok=True)
            (args.keep / f"{name}.png").write_bytes(png)
        expected = truth(blocks)
        if args.dry_run:
            print(f"{name}: {len(png)} bytes, {len(plain(expected))} characters")
            continue
        page = RenderedPage(page_number=number, png=png)
        for label, call in (("deepseek", deepseek), ("gemini", gemini)):
            started = time.monotonic()
            try:
                got = call(page)
            except Exception as error:      # never its text: it may hold the request
                print(f"{name} {label}: failed ({getattr(error, 'kind', type(error).__name__)})")
                continue
            print(f"{name} {label}: cer={cer(expected, got):.2%} wrong_numbers={wrong_numbers(expected, got)} "
                  f"seconds={time.monotonic() - started:.1f}")


if __name__ == "__main__":
    main()
