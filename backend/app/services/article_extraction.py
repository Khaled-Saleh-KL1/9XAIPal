"""Fetch and extract a web article: the source a doc_kind='article' document
is built from, the way a PDF is the source for doc_kind='paper'/'book'.

Produces markdown text in exactly the shape create_chunks_from_markdown
already expects (it's the existing PDF pipeline's own fallback chunker, used
here unmodified — see extraction/chunker.py) plus an `asset_map` of
{basename: url}, the same shape the PDF pipeline's own image linking already
uses (there it maps a filename to a local relative path; here it maps to a
full external URL instead — see database/repositories/assets.py's
resolve_asset_url for the one place that distinction matters at read time).

Sync throughout, matching the Celery worker's sync-everything convention
(see core/celery_app.py's module docstring). Every network call carries a
hard timeout: the production worker runs `--concurrency=1` (one task at a
time, across every task type, with no global task_time_limit), so a slow or
hanging site must fail cleanly within a bounded time rather than stalling
paper/book processing queued behind it.

A pasted link is not always a web page: an arXiv/journal PDF URL is one of
the most natural ways to add a paper. fetch_resource() reports what a URL
actually turned out to be so the caller can route a PDF into the real
MinerU pipeline (see extraction/pipeline_sync.py) instead of feeding binary
bytes to a static-HTML extractor, which produced a near-empty result and an
error message blaming a login/paywall/JavaScript for what was really just a
PDF.

fetch_resource() is a cascade, not a single fetch (see app/scraping/ and the
_HTML_PROVIDERS list below), for the same reason app/search/web.py cascades
across providers: some pages are behind bot protection (Cloudflare, etc.)
that no plain HTTP client — however good its headers — can get past, only a
real browser can, and Firecrawl/CRW run one on their own infrastructure.
Tried in order, each circuit-broken independently: Firecrawl, then CRW, then
this box's own free direct fetch last. Every tier ends up as the same
FetchedResource shape, so every existing caller — extract_article_from_html
below, and run_article_pipeline_sync's raw-snapshot save (services/
article_crawl.py) — reuses the ONE fetch this makes, with no changes or
second fetch of its own. Tavily Extract is a separate, LAST-resort tier
(try_tavily_extract_fallback, called from run_article_pipeline_sync when
even the direct fetch fails): it returns already-extracted text, never HTML,
so it can save an article from failing outright but leaves nothing for the
raw-snapshot save to work with.

⚠ Images are hotlinked, never downloaded — by request. The tradeoff this
buys: no storage, no risk of pulling arbitrary bytes onto this server for an
  image, but also no way to attach one to a VLM call (see chat/paper_agent.py
  and notes.py's _to_storage_path, which only accepts this app's authenticated
  paper-asset URLs). A reader can see every image while reading; asking
the AI to look closely at one specific photo isn't supported for articles.
"""

import codecs
import concurrent.futures
import json
import re
import ssl
from dataclasses import dataclass, field
from typing import Optional

import httpx
import trafilatura
from lxml import html as lxml_html

from app.core import circuit_breaker, tracing
from app.core.logging import get_logger
from app.extraction.tracing_hooks import article_output
from app.core.net_safety import (
    TooManyRedirectsError,
    UnsafeRedirectError,
    resolves_to_private_address_sync,
    safe_sync_transport,
    safe_send_sync,
    read_capped,
    BodyTooLarge,
    ACCEPT_ENCODING,
)
from app.scraping import crw_client, firecrawl_client, tavily_extract_client
from app.scraping.errors import FetchProviderError

logger = get_logger(__name__)

PAGE_FETCH_TIMEOUT = 15.0
IMAGE_CHECK_TIMEOUT = 5.0
MAX_PAGE_BYTES = 8 * 1024 * 1024   # a page of prose, not a video
# A PDF behind a link is a document, not a page, so it gets the same ceiling
# an uploaded file does rather than the prose-page one.
MAX_PDF_BYTES = 100 * 1024 * 1024
PAGE_DOWNLOAD_SECONDS = 600       # the whole body, however slowly it arrives
PDF_CONTENT_TYPE = "application/pdf"
# The PDF spec requires this header near the start of the file. Checked in
# addition to Content-Type because a server can mislabel or omit the type —
# /upload's own guard reads the magic bytes for the same reason.
PDF_MAGIC = b"%PDF-"
MAX_IMAGES = 60
# Below this, almost certainly a spacer GIF, a UI icon, or a tracking pixel —
# not a figure worth showing in the reading flow. Found empirically: Wikipedia's
# page-protection lock badge and a 1x1 transparent GIF both showed up as
# "figures" in an unfiltered extraction during development.
MIN_IMAGE_BYTES = 8 * 1024
TLS_CERTIFICATE_IMPORT_MESSAGE = (
    "This site's security certificate couldn't be verified, so it can't be imported by link. "
    "Download the file in your browser and upload it instead."
)
# Below this many characters, treat the extraction as failed rather than
# publish a near-empty "paper" — the honest failure mode for a paywalled or
# JS-rendered page trafilatura (a static-HTML extractor) can't see into.
MIN_EXTRACTED_CHARS = 300

USER_AGENT = "Mozilla/5.0 (compatible; 9XAIPalBot/1.0; +https://9xaipal.kl1.site)"


class ArticleExtractionError(Exception):
    """A page couldn't be imported — bad input or genuinely unreadable content.

    Always carries a message safe to show the reader directly (no internal
    detail leakage), matching how pipeline_sync's own failures are surfaced.
    """


@dataclass
class ArticleExtraction:
    title: str
    markdown: str
    # {basename: url} — the same shape the PDF pipeline's own asset_map
    # already uses to link a markdown image reference to where the bytes
    # live; resolve_asset_url is what makes a URL here serve correctly
    # instead of being treated as a local images_dir()-relative path.
    asset_map: dict = field(default_factory=dict)


_CHARSET_PARAMETER_RE = re.compile(r"\bcharset\s*=\s*[\"']?([A-Za-z0-9._:-]+)", re.IGNORECASE)
_META_TAG_RE = re.compile(rb"<meta\b[^>]*>", re.IGNORECASE)
_META_ATTRIBUTE_RE = re.compile(
    rb"([^\s=/>]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))",
    re.IGNORECASE,
)


def _charset_from_content_type(content_type: str) -> Optional[str]:
    match = _CHARSET_PARAMETER_RE.search(content_type or "")
    return match.group(1) if match else None


def _charset_from_html_meta(content: bytes) -> Optional[str]:
    for tag in _META_TAG_RE.findall(content[:4096]):
        attributes = {}
        for match in _META_ATTRIBUTE_RE.finditer(tag):
            value = next((part for part in match.groups()[1:] if part is not None), b"")
            attributes[match.group(1).decode("ascii", errors="ignore").lower()] = value.decode(
                "ascii", errors="ignore"
            ).strip()

        if attributes.get("charset"):
            return attributes["charset"]
        if attributes.get("http-equiv", "").lower() == "content-type":
            charset = _charset_from_content_type(attributes.get("content", ""))
            if charset:
                return charset
    return None


def _decode_html(content: bytes, http_charset: Optional[str] = None) -> str:
    for charset in (http_charset, _charset_from_html_meta(content)):
        if not charset:
            continue
        try:
            codecs.lookup(charset)
        except LookupError:
            continue
        return content.decode(charset, errors="replace")
    return content.decode("utf-8", errors="replace")


@dataclass
class FetchedResource:
    """What a URL actually turned out to be, so a caller can route on it."""
    content: bytes
    content_type: str
    final_url: str
    charset: Optional[str] = None

    @property
    def is_pdf(self) -> bool:
        return self.content_type == PDF_CONTENT_TYPE or self.content.startswith(PDF_MAGIC)

    @property
    def text(self) -> str:
        charset = self.charset or _charset_from_content_type(self.content_type)
        return _decode_html(self.content, charset)


def _check_url_is_fetchable(url: str) -> None:
    if not url.startswith(("http://", "https://")):
        raise ArticleExtractionError("Only http:// and https:// links can be imported.")
    if resolves_to_private_address_sync(url):
        raise ArticleExtractionError("That address can't be imported.")


# Known site-chrome text that trafilatura's static-HTML extraction sometimes
# carries into the content — a short, deliberately conservative list, grown
# the same way extraction/glyph_repair.py grew: a real quirk found on a real
# page, not a guess. MediaWiki's "Appearance" panel toggle and a bare
# "[edit]" section link were both observed leaking in during development.
_NOISE_LINE_PATTERNS = [
    re.compile(r"(?m)^\s*Appearance\s*$"),
    re.compile(r"(?m)^\s*\[edit\]\s*$"),
]


_HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_OG_TITLE_RE = re.compile(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']*)["\']', re.IGNORECASE)
_SITE_SUFFIX_RE = re.compile(r"\s+[-–—|·]\s+[^-–—|·]{2,40}$")


def _page_title(html: str, extracted: Optional[str], markdown: str, url: str) -> str:
    """The article's title, defended against two ways of getting it wrong.

    trafilatura's metadata title is right for a page fetched whole, but a
    provider that hands back only the body (Firecrawl, CRW) leaves it no
    <title> to read and it falls back to the first heading of the body — a
    Wikipedia article arrived as "History" that way. So: take the extracted
    title unless it is just one of the body's own headings; then the markup's
    <title>/og:title if any; then the URL's last path segment made readable
    ("Transformer_(deep_learning_architecture)" → "Transformer (deep learning
    architecture)"); the raw URL only as the very last resort. A trailing
    " - Site Name" is dropped from a <title>.
    """
    candidate = (extracted or "").strip()
    headings = {
        line.lstrip("#").strip().lower()
        for line in (markdown or "").splitlines()
        if line.startswith("#")
    }
    if candidate and candidate.lower() not in headings:
        return candidate
    for rx in (_OG_TITLE_RE, _HTML_TITLE_RE):
        m = rx.search(html or "")
        if m:
            from html import unescape
            t = unescape(re.sub(r"\s+", " ", m.group(1))).strip()
            t = _SITE_SUFFIX_RE.sub("", t).strip()
            if t:
                return t
    from urllib.parse import unquote, urlparse
    slug = unquote(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]).replace("_", " ").replace("-", " ").strip()
    if len(slug) >= 4 and not slug.lower().endswith((".html", ".htm", ".php")):
        return slug
    return candidate or url


def _clean_markdown(markdown: str) -> str:
    for pattern in _NOISE_LINE_PATTERNS:
        markdown = pattern.sub("", markdown)
    return re.sub(r"\n{3,}", "\n\n", markdown).strip()


_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\((\S+?)\)")


def _image_urls_in(markdown: str) -> list[str]:
    seen: list[str] = []
    for m in _MD_IMAGE_RE.finditer(markdown):
        url = m.group(1)
        if url not in seen:
            seen.append(url)
    return seen


def _drop_image_refs(markdown: str, drop: set) -> str:
    """Remove the `![alt](url)` syntax for every URL in `drop`, leaving kept
    images and all other content untouched."""
    def repl(m: re.Match) -> str:
        return "" if m.group(1) in drop else m.group(0)
    return _MD_IMAGE_RE.sub(repl, markdown)


# --- Responsive / lazy-loaded images -------------------------------------
#
# ⚠ On a modern page, an <img>'s `src` is routinely NOT the real image.
#
# Responsive and lazy-loading markup puts a placeholder in `src` and the
# actual asset somewhere else, and trafilatura reads `src` and nothing else.
# Verified on a real page (blog.google's Gemini 3.8 Flash post): 14 article
# images, and 8 of them shipped a *100-pixel-wide* thumbnail as `src`, with
# the full-size file only in `data-loading`. That broke the reader twice
# over, which is why this pass exists rather than a bump to MIN_IMAGE_BYTES:
#
#   1. Those 8 weighed ~700-1600 bytes, so _is_worth_keeping dropped every
#      one of them as an icon or tracking pixel. The reader saw 6 of 14.
#   2. The 6 that did survive would still have been the placeholder, not the
#      figure — and these are benchmark charts, the exact thing the reader
#      opens the lightbox to read numbers off.
#
# So the fix is upstream of both: rewrite each <img>'s `src` to the largest
# variant the page itself declares, BEFORE trafilatura sees the HTML. Then
# the size filter judges the real image (which passes on its own merits) and
# the reader gets the resolution the page actually shipped.
_SRCSET_ATTRS = ("srcset", "data-srcset", "data-lazy-srcset")
# A dedicated lazy-src attribute is, by the convention's own definition, the
# real image — `src` is the stand-in shown until script swaps it in.
_LAZY_SRC_ATTRS = (
    "data-src", "data-original", "data-lazy-src", "data-full-src",
    "data-hi-res-src", "data-image-src", "data-large-src",
)
# Descending preference among the keys of a JSON-valued data attribute
# (blog.google's `data-loading` is {"mobile": ..., "desktop": ...}). Only
# consulted to break a tie when no width hint can be read off the URLs.
_JSON_SIZE_KEYS = ("desktop", "original", "full", "xlarge", "large", "mobile", "small")
# Width declared inside the URL itself, which is how most image CDNs encode
# a variant: `.width-1200.`, `?w=1200`, `/w_1200/`, `-1200x800.`, `/1200/`.
# Only ever used to ORDER variants of the same image against each other, so
# a false positive costs at worst a differently-sized crop of the right
# picture, never a wrong picture.
_URL_WIDTH_HINTS = (
    re.compile(r"width[-_=](\d{2,5})", re.I),
    re.compile(r"[?&]w=(\d{2,5})"),
    re.compile(r"/w_(\d{2,5})", re.I),
    re.compile(r"[-_/](\d{2,5})x\d{2,5}[-_./]", re.I),
)
_SRCSET_ENTRY_RE = re.compile(r"\s*(\S+)(?:\s+([\d.]+)([wx]))?\s*$")
# A candidate has to actually look like a URL before it can become a `src`.
# The data-* JSON scan below is deliberately broad (it has to be — the
# attribute names are per-site inventions), so without this an unrelated
# config blob like `data-opts='{"desktop": "wide"}'` would happily install
# the string "wide" as an image source. An extension is not required: plenty
# of image CDNs serve from extensionless paths.
_URL_SHAPED_RE = re.compile(r"^(?:https?://|//|/[^/])")
_IMAGE_URL_EXT_RE = re.compile(r"\.(jpe?g|png|webp|gif|avif|bmp|svg)(\?|#|$)", re.I)


def _looks_like_image_url(url: str) -> bool:
    return bool(_URL_SHAPED_RE.match(url) or _IMAGE_URL_EXT_RE.search(url))


def _url_width_hint(url: str) -> float:
    for pattern in _URL_WIDTH_HINTS:
        m = pattern.search(url)
        if m:
            return float(m.group(1))
    return 0.0


def _split_srcset(value: str) -> list[str]:
    """Split a srcset attribute value into `url [descriptor]` candidate
    strings, following the shape of the HTML living-standard's own srcset
    parsing: a URL is a run of non-whitespace characters, and a comma only
    separates candidates when it trails a URL directly (no descriptor) or
    terminates the descriptor that follows it.

    A naive `value.split(",")` cuts a candidate apart the moment its URL
    itself contains a comma — common on image CDNs whose transform path
    encodes options that way, e.g. Substack's
    `$s_!oL5G!,w_424,c_limit,f_webp,q_auto:good,fl_progressive:steep/...`.
    That left the "best" candidate resolving to a bare fragment like
    `fl_progressive:steep/https%3A...jpeg`, a 404.
    """
    out: list[str] = []
    i, n = 0, len(value)
    while i < n:
        while i < n and (value[i].isspace() or value[i] == ","):
            i += 1
        if i >= n:
            break
        start = i
        while i < n and not value[i].isspace():
            i += 1
        url = value[start:i]
        descriptor = ""
        if url.endswith(","):
            # No descriptor: this comma ends the candidate, not a URL path
            # segment (a real URL segment never ends a whitespace-delimited
            # token with a bare trailing comma).
            url = url.rstrip(",")
        else:
            while i < n and value[i].isspace():
                i += 1
            desc_start = i
            depth = 0
            while i < n:
                c = value[i]
                if c == "(":
                    depth += 1
                elif c == ")":
                    depth = max(0, depth - 1)
                elif c == "," and depth == 0:
                    break
                i += 1
            descriptor = value[desc_start:i].strip()
            if i < n and value[i] == ",":
                i += 1  # skip the comma that ended this candidate
        if not url:
            continue
        out.append(f"{url} {descriptor}" if descriptor else url)
    return out


def _srcset_candidates(value: str) -> list[tuple[float, str]]:
    """Every `url [descriptor]` pair in a srcset, scored by declared width.

    A `2x` density descriptor is scored as 2000 so that it orders correctly
    against its own siblings; `w` and `x` descriptors are not mixed within a
    single srcset in practice, so the two scales never need to agree.
    """
    out: list[tuple[float, str]] = []
    for part in _split_srcset(value):
        m = _SRCSET_ENTRY_RE.match(part)
        if not m or not m.group(1):
            continue
        url = m.group(1)
        if m.group(2) and m.group(3) == "w":
            score = float(m.group(2))
        elif m.group(2) and m.group(3) == "x":
            score = float(m.group(2)) * 1000.0
        else:
            score = _url_width_hint(url)
        out.append((score, url))
    return out


def _json_attr_candidates(value: str) -> list[tuple[float, str]]:
    """Image URLs out of a JSON-valued data attribute, scored by URL width
    hint, falling back to the attribute's own key order when the URLs carry
    no hint at all."""
    try:
        parsed = json.loads(value)
    except Exception:
        return []
    if not isinstance(parsed, dict):
        return []
    out: list[tuple[float, str]] = []
    for key, url in parsed.items():
        if not isinstance(url, str) or not url.strip():
            continue
        name = key.lower()
        rank = _JSON_SIZE_KEYS.index(name) if name in _JSON_SIZE_KEYS else len(_JSON_SIZE_KEYS)
        # Key order only breaks ties: a real width hint always wins.
        score = _url_width_hint(url) or (len(_JSON_SIZE_KEYS) - rank)
        out.append((score, url.strip()))
    return out


def _best_image_src(img) -> Optional[str]:
    """The largest variant of `img` the page declares, or None to keep `src`."""
    current = (img.get("src") or "").strip()
    candidates: list[tuple[float, str]] = []

    for attr in _SRCSET_ATTRS:
        if img.get(attr):
            candidates += _srcset_candidates(img.get(attr))
    # <picture><source srcset=...><img src=...></picture>: the <source>s are
    # the real art direction and the <img> is the legacy fallback.
    #
    # Found by test: lxml's HTML parser does NOT treat <source> as a void
    # element, so it swallows the following <img> as its own child instead
    # of leaving the two as siblings. Walking up to the nearest <picture>
    # ancestor (rather than checking getparent() for it) is correct under
    # both that parse and the spec-shaped one.
    for picture in img.xpath("ancestor::picture[1]"):
        for source in picture.xpath(".//source[@srcset]"):
            candidates += _srcset_candidates(source.get("srcset"))
    for attr in _LAZY_SRC_ATTRS:
        value = (img.get(attr) or "").strip()
        if value:
            # A lazy-src beats `src` even with no width hint to prove it.
            candidates.append((_url_width_hint(value) or 1.0, value))
    for attr, value in img.attrib.items():
        if attr.startswith("data-") and "{" in (value or ""):
            candidates += _json_attr_candidates(value)

    candidates = [
        (score, url) for score, url in candidates
        if url and not url.startswith("data:") and _looks_like_image_url(url)
    ]
    if not candidates:
        return None
    best_score, best_url = max(candidates, key=lambda c: c[0])
    if best_url == current:
        return None
    # Only upgrade. If `src` already declares a bigger variant than anything
    # else on the tag, it stays — this pass must never shrink an image.
    if best_score <= _url_width_hint(current):
        return None
    return best_url


def upgrade_responsive_images(html: str) -> str:
    """Point every <img>'s `src` at the largest variant the page declares.

    Returns `html` byte-identical when there is nothing to upgrade (the
    common case), so an ordinary page never even pays for a parse/serialize
    round trip, and a page this can't parse is passed through untouched
    rather than lost.
    """
    if "<img" not in html.lower():
        return html
    try:
        tree = lxml_html.fromstring(html)
    except Exception:
        return html

    upgraded = 0
    for img in tree.xpath("//img"):
        best = _best_image_src(img)
        if not best:
            continue
        img.set("src", best)
        # Drop the now-stale responsive attributes: `src` is already the
        # largest variant, and leaving a srcset that disagrees invites a
        # future extractor to quietly undo this.
        for attr in (*_SRCSET_ATTRS, "sizes", "data-sizes"):
            img.attrib.pop(attr, None)
        upgraded += 1

    if not upgraded:
        return html
    logger.info("upgraded %d responsive image(s) to their full-size variant", upgraded)
    return lxml_html.tostring(tree, encoding="unicode")


def _is_worth_keeping(client: httpx.Client, url: str) -> bool:
    """A real figure, plausibly — checked without ever downloading the image
    body. A host that fails the same SSRF check the page itself passed, or
    that reports (or is inferred to have) an implausibly small size, is
    dropped rather than shown."""
    if not url.startswith(("http://", "https://")):
        return False
    # No private-address pre-check here: safe_send_sync re-runs exactly that
    # check on its first hop, and both outcomes end at `return False` below,
    # so a pre-check only buys a second blocking getaddrinfo per image. With
    # MAX_IMAGES at 60 and a HEAD plus a ranged-GET fallback each, that would
    # be up to 120 redundant lookups per article, none of them timeout-bounded
    # (socket.getaddrinfo takes no timeout) — run across a small thread pool
    # rather than serially, but still not worth doubling up on.
    try:
        # ⚠ Same User-Agent as the page fetch — found empirically: Wikimedia's
        # image CDN (and likely others) answers a User-Agent-less HEAD with a
        # 403 and a short text/plain body, whose Content-Length is small
        # enough to look exactly like a real dropped icon. Every real image
        # was being silently discarded for the wrong reason until this was
        # caught by running this code against a live page, not just a mock.
        headers = {"User-Agent": USER_AGENT}
        resp = safe_send_sync(client, "HEAD", url, timeout=IMAGE_CHECK_TIMEOUT, headers=headers)
        length = resp.headers.get("content-length") if resp.is_success else None
        if length is None:
            # Some hosts don't answer HEAD usefully — a 1-byte ranged GET
            # still never pulls the real image body.
            resp = safe_send_sync(
                client, "GET", url, timeout=IMAGE_CHECK_TIMEOUT, stream=True,
                headers={**headers, "Range": "bytes=0-0"},
            )
            resp.close()
            if not resp.is_success:
                return False
            content_range = resp.headers.get("content-range", "")
            length = content_range.split("/")[-1] if "/" in content_range else None
        return length is not None and int(length) >= MIN_IMAGE_BYTES
    except Exception:
        # Includes UnsafeRedirectError: a figure whose link redirects
        # somewhere unsafe is dropped exactly like an unreachable one.
        return False


def _fetch_direct(url: str) -> FetchedResource:
    """This box's own direct fetch — no third party involved. Last tier in
    fetch_resource()'s cascade now, but on its own this is exactly what
    fetch_resource() used to be before Firecrawl/CRW were added in front of
    it: still the free, unlimited, SSRF-guarded path that handles the
    overwhelming majority of ordinary (non-bot-protected) pages.

    Streamed rather than read whole so an oversized response is abandoned
    partway instead of being pulled entirely into memory first, and so the
    size ceiling can be raised the moment the body reveals itself to be a
    PDF (which is a document, not a page of prose).
    """
    resp = None
    try:
        with httpx.Client(timeout=PAGE_FETCH_TIMEOUT, transport=safe_sync_transport()) as client:
            # safe_send_sync walks any redirect chain itself, re-checking the
            # private-address guard before following each hop — see its
            # docstring for why client.stream(..., follow_redirects=True)
            # (the old code here) is not safe to use for an attacker-chosen
            # URL.
            resp = safe_send_sync(
                client, "GET", url, stream=True,
                headers={"User-Agent": USER_AGENT, "Accept-Encoding": ACCEPT_ENCODING},
            )
            resp.raise_for_status()
            content_type_header = resp.headers.get("content-type") or ""
            content_type = content_type_header.split(";")[0].strip().lower()
            charset = _charset_from_content_type(content_type_header)
            final_url = str(resp.url)

            def limit(so_far) -> int:
                # The magic bytes are ground truth and arrive in the first
                # block, so a mislabeled PDF gets the document ceiling too
                # rather than being rejected as an oversized "page".
                if content_type == PDF_CONTENT_TYPE or bytes(so_far[:len(PDF_MAGIC)]) == PDF_MAGIC:
                    return MAX_PDF_BYTES
                return MAX_PAGE_BYTES

            try:
                content = read_capped(resp, limit, PAGE_DOWNLOAD_SECONDS)
            except BodyTooLarge as e:
                raise ArticleExtractionError(
                    "That PDF is too large to import."
                    if e.limit == MAX_PDF_BYTES
                    else "That page is too large to import."
                ) from e
    except TooManyRedirectsError as e:
        # Caught before UnsafeRedirectError (its parent): a chain that simply
        # ran long is not the reader pasting a link to the LAN, and saying so
        # blames them for someone else's redirect config.
        raise ArticleExtractionError("That link redirects too many times to follow.") from e
    except UnsafeRedirectError as e:
        raise ArticleExtractionError("That link redirects somewhere that can't be imported.") from e
    except ssl.SSLCertVerificationError as e:
        raise ArticleExtractionError(TLS_CERTIFICATE_IMPORT_MESSAGE) from e
    except httpx.HTTPStatusError as e:
        # Caught before the broader httpx.HTTPError below (HTTPStatusError is
        # a subclass): a 403/429 almost always means anti-bot protection
        # (Cloudflare, Akamai, PerimeterX, ...), not a real "you can't have
        # this" from the site — and that class of block requires actually
        # running a browser to clear (a JS challenge, sometimes a CAPTCHA),
        # which nothing short of full browser automation gets past. Saying
        # so plainly beats a bare "403 Forbidden" that reads like our bug.
        if e.response.status_code in (403, 429):
            hint = ""
            if e.response.headers.get("cf-mitigated") or "cloudflare" in e.response.headers.get("server", "").lower():
                hint = " (Cloudflare)"
            raise ArticleExtractionError(
                f"That site blocked the request{hint} — this usually means bot/anti-scraping "
                "protection that can't be bypassed without running a real browser. Try pasting "
                "the article text directly, or look for a plain-text/AMP version of the page."
            ) from e
        raise ArticleExtractionError(f"Couldn't fetch that page: {e}") from e
    except httpx.HTTPError as e:
        if _has_tls_certificate_verification_error(e):
            raise ArticleExtractionError(TLS_CERTIFICATE_IMPORT_MESSAGE) from e
        raise ArticleExtractionError(f"Couldn't fetch that page: {e}") from e
    finally:
        if resp is not None:
            resp.close()

    return FetchedResource(content=content, content_type=content_type, final_url=final_url, charset=charset)


def _has_tls_certificate_verification_error(error: BaseException) -> bool:
    """Find a certificate-verification failure wrapped by an HTTP client error."""
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, ssl.SSLCertVerificationError):
            return True
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        if current.__context__ is not None:
            pending.append(current.__context__)
    return False


# Tier 1 of the article-fetch cascade: HTML-capable providers, tried in this
# order, each falling through to the next on any failure. Firecrawl and CRW
# run a real browser on their own infrastructure — they can get past a JS
# challenge (Cloudflare, etc.) this box's own direct fetch never could (see
# the Medium/Cloudflare case in git history, which is why this cascade
# exists at all). _fetch_direct is demoted to last: free and unlimited, but
# it's OUR server making the raw request rather than a managed provider's.
#
# Every entry here ends up as the exact same FetchedResource shape, so every
# existing caller of fetch_resource() — extract_article() below — benefits
# automatically with no changes of its own.
_HTML_PROVIDERS = [
    ("firecrawl", firecrawl_client),
    ("crw", crw_client),
]


def fetch_resource(url: str) -> FetchedResource:
    """Fetch `url` and report what it turned out to be — trying, in order,
    Firecrawl, CRW, then this box's own direct fetch (_fetch_direct), each
    circuit-broken independently so a dead/exhausted provider stops costing
    a round-trip on every call once it's proven itself down.

    Raises ArticleExtractionError only once every tier — including the free
    direct fetch — has failed.
    """
    _check_url_is_fetchable(url)

    last_error: Exception | None = None
    for name, client in _HTML_PROVIDERS:
        if not client.is_configured():
            continue
        if not circuit_breaker.is_open(name):
            try:
                html, final_url, is_pdf_source = client.fetch_html(url)
            except FetchProviderError as e:
                logger.warning(f"{name} fetch failed, falling through: {e}")
                circuit_breaker.record_failure(name)
                last_error = e
                continue
            except Exception as e:
                logger.exception(f"{name} fetch raised unexpectedly, falling through: {e}")
                circuit_breaker.record_failure(name)
                last_error = e
                continue
            circuit_breaker.record_success(name)
            if not is_pdf_source and len(html) > MAX_PAGE_BYTES:
                raise ArticleExtractionError("That page is too large to import.")
            if is_pdf_source:
                # `name` correctly reached the URL and told us the truth —
                # this isn't a provider failure, so its circuit breaker
                # keeps the success recorded above. Its HTML is a lossy
                # server-side PDF-to-HTML conversion (no images; headings
                # fused into the following paragraph — see
                # firecrawl_client.fetch_html's docstring), so it's
                # discarded in favor of the real bytes, fetched directly:
                # a PDF is a static file, essentially never behind the kind
                # of bot/JS challenge this cascade exists for, so the free
                # direct fetch reaching it is the common case, not the
                # exception. That gets is_pdf right and this routes into
                # the real MinerU pipeline exactly like a PDF link found
                # any other way.
                logger.info(f"{name} resolved {url} to a PDF; fetching it directly instead of using its HTML conversion")
                return _fetch_direct(final_url)
            return FetchedResource(
                content=html.encode("utf-8"), content_type="text/html", final_url=final_url, charset="utf-8",
            )

    try:
        return _fetch_direct(url)
    except ArticleExtractionError as e:
        # Only reached if every managed provider (configured or not, tripped
        # or not) also failed to produce anything — the direct fetch's own
        # error is the most informative one to surface, since it's the one
        # that actually touched the real site.
        raise e from (last_error if last_error else None)


def try_tavily_extract_fallback(url: str) -> Optional[ArticleExtraction]:
    """Absolute last resort, called by run_article_pipeline_sync only when
    fetch_resource()'s entire cascade — Firecrawl, CRW, and this box's own
    free direct fetch — has already failed for `url`.

    Tavily Extract (app/scraping/tavily_extract_client.py) returns
    already-extracted markdown, never the page's real HTML, so this skips
    trafilatura entirely and builds an ArticleExtraction straight from what
    Tavily handed back — the article is still readable and chattable, it
    just has no raw HTML for the raw-snapshot save (services/
    article_crawl.py) to work with for this particular fetch.

    Returns None (never raises) on any failure of its own — this is
    optional, best-effort, so a caller reports the ORIGINAL fetch_resource()
    failure instead of this one, which is almost always less informative
    ("every key exhausted" says less than "that site blocked the request").
    """
    try:
        title, markdown, asset_map = tavily_extract_client.extract(url)
    except FetchProviderError as e:
        logger.info(f"Tavily Extract fallback also failed for {url}: {e}")
        return None
    return ArticleExtraction(title=title, markdown=markdown, asset_map=asset_map)


@tracing.traced("article.fetch", tracing.TOOL, output=article_output)
def extract_article(url: str) -> ArticleExtraction:
    """Fetch `url` and extract its readable content.

    Raises ArticleExtractionError on any failure — an unreachable, paywalled,
    or JS-only page fails the ingestion job with a clear message rather than
    silently producing a near-empty document.
    """
    resource = fetch_resource(url)
    if resource.is_pdf:
        # The pipeline routes a PDF away before reaching here; this only
        # fires for a direct caller, and says the real reason rather than
        # letting trafilatura return nothing and blaming a paywall.
        raise ArticleExtractionError(
            "That link is a PDF, not a web page — import it as a document instead."
        )
    # final_url, not url: relative links in the HTML resolve against where
    # the page actually came from, not the link that redirected here. Same
    # reason run_article_pipeline_sync passes it.
    return extract_article_from_html(resource.text, resource.final_url)


# Videos are the one piece of real article content trafilatura reliably
# throws away. It is a text extractor working on a readability-style
# heuristic, and a modern video block is a deeply nested custom-element
# widget with almost no text of its own — indistinguishable, to that
# heuristic, from the nav/share/carousel chrome it is supposed to discard.
# Verified on a real page (blog.google's agentic-video post): three real
# <video> elements, every one dropped, and swapping them for <img> first
# doesn't help because the whole surrounding section goes with them.
#
# So videos are recovered in a second pass over the original HTML and
# spliced back into the markdown. Position comes from the nearest heading
# ABOVE each video that also survived into the extracted text: it is the
# one anchor that exists on both sides, and it puts the video back in the
# section it was actually written for. Videos whose section didn't survive
# at all are appended at the end rather than dropped — a video the reader
# can watch in roughly the right place beats one they never learn exists.
_VIDEO_EXT_RE = re.compile(r"\.(mp4|webm|ogg|ogv|mov|m4v)(\?|#|$)", re.I)
# A poster is only used when the URL actually looks like an image file.
# Found on the real page: every <video> carried
# `poster="<the article's own URL>"` — an originally-empty attribute that
# the upstream scraper helpfully resolved against the page. Emitting that
# would point the browser at an HTML document as if it were an image: one
# guaranteed-failed request per video on every open, for a frame it can
# never show. A missing poster costs nothing (the browser shows the first
# frame or blank until play), so the conservative test is the right one.
_IMAGE_EXT_RE = re.compile(r"\.(jpe?g|png|webp|gif|avif|bmp)(\?|#|$)", re.I)
# Matches a markdown ATX heading, capturing its text, so a video's anchor
# heading can be found in trafilatura's output.
_MD_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.M)

# blog.google's own media-carousel component doesn't emit a <video> element
# at all — it ships a custom <uni-media or-mp4-video-url="https://...mp4"
# alt-text="..."> tag that only becomes a real <video> once the page's own
# JavaScript upgrades it, which this static extractor never runs. Verified
# on a real page (blog.google's "Introducing Gemini 3.8 Flash and 3.8 Flash
# Cyber" post): 5 real videos, every one carrying a live .mp4 URL in this
# attribute and none of them a <video> tag — invisible to a //video search,
# and since these carousel slides carry no <img> fallback either, the slide
# is simply blank in the reading view, not just missing a video.
_VIDEO_URL_ATTR = "or-mp4-video-url"


def _video_source(video) -> Optional[str]:
    """The best playable URL for one <video>: its own src, else the first
    <source> that looks like a video file, else the first <source> at all."""
    direct = (video.get("src") or "").strip()
    if direct:
        return direct
    sources = [s.get("src", "").strip() for s in video.xpath(".//source[@src]")]
    sources = [s for s in sources if s]
    if not sources:
        return None
    for s in sources:
        if _VIDEO_EXT_RE.search(s):
            return s
    return sources[0]


def _extract_videos(html: str) -> list[dict]:
    """Every <video> in `html`, in document order, with the heading it sits
    under and whatever description the page gave it.

    `aria-label` is the description of choice: a page that ships video
    accessibly already wrote a real sentence about what is on screen (the
    real page's read "video of side by side comparison of how Gemini 3.7
    flash performs with and without agentic video understanding"), which is
    exactly the caption a reader wants and is far better than any filename.
    """
    try:
        tree = lxml_html.fromstring(html)
    except Exception:
        return []

    nodes = list(tree.iter())
    index = {id(n): i for i, n in enumerate(nodes)}
    headings = [
        (i, " ".join(n.itertext()).strip())
        for i, n in enumerate(nodes)
        if n.tag in ("h1", "h2", "h3", "h4", "h5", "h6")
    ]

    candidates = tree.xpath("//video") + tree.xpath(f"//*[@{_VIDEO_URL_ATTR}]")
    candidates.sort(key=lambda n: index.get(id(n), 0))

    out: list[dict] = []
    for node in candidates:
        if node.tag == "video":
            src = _video_source(node)
            caption = (node.get("aria-label") or node.get("title") or "").strip()
            poster = (node.get("poster") or "").strip()
        else:
            src = (node.get(_VIDEO_URL_ATTR) or "").strip()
            # alt-text is the real sentence a-la aria-label ("an MP4 showing
            # how Gemini 3.8 Flash built a game"); video-title is a short
            # fallback name ("Chronomancers blog") when alt-text is empty.
            caption = (node.get("alt-text") or node.get("video-title") or "").strip()
            poster = ""
        if not src or not src.startswith(("http://", "https://")):
            continue
        pos = index.get(id(node), 0)
        heading = ""
        for i, text in headings:
            if i < pos and text:
                heading = text
        usable_poster = (
            poster.startswith(("http://", "https://")) and bool(_IMAGE_EXT_RE.search(poster))
        )
        out.append({
            "src": src,
            "poster": poster if usable_poster else "",
            "caption": caption,
            "heading": heading,
        })
    return out


def _video_markup(video: dict) -> str:
    """One <video> block for the markdown, rendered by the frontend's
    existing rehype-raw pipeline (the same path MinerU's tables already
    take — see frontend/src/lib/markdown.ts).

    `controls` and nothing else: no autoplay, and `preload="metadata"` so
    opening an article never pulls whole video files down for something
    that may never be watched.
    """
    poster = f' poster="{video["poster"]}"' if video["poster"] else ""
    tag = (
        f'<video controls preload="metadata"{poster} '
        f'src="{video["src"]}"></video>'
    )
    caption = video["caption"]
    return f"{tag}\n\n*{caption}*" if caption else tag


def splice_videos_into_markdown(markdown: str, html: str) -> str:
    """Put the page's videos back into `markdown`, under the heading each
    one appeared beneath. See the note above for why they have to be
    recovered separately at all."""
    videos = _extract_videos(html)
    if not videos:
        return markdown

    # Where each surviving heading ends, so a video can be appended to the
    # bottom of its own section rather than jammed against the heading.
    heading_spans = [(m.group(1).strip(), m.start()) for m in _MD_HEADING_RE.finditer(markdown)]

    def section_end(heading: str) -> Optional[int]:
        for i, (text, start) in enumerate(heading_spans):
            if text == heading:
                return heading_spans[i + 1][1] if i + 1 < len(heading_spans) else len(markdown)
        return None

    # Insert from the bottom up so earlier offsets stay valid.
    planned: list[tuple[int, str]] = []
    trailing: list[str] = []
    for video in videos:
        at = section_end(video["heading"]) if video["heading"] else None
        if at is None:
            trailing.append(_video_markup(video))
        else:
            planned.append((at, _video_markup(video)))

    for at, markup in sorted(planned, key=lambda p: p[0], reverse=True):
        markdown = markdown[:at].rstrip() + "\n\n" + markup + "\n\n" + markdown[at:].lstrip()

    if trailing:
        markdown = markdown.rstrip() + "\n\n" + "\n\n".join(trailing)
    return markdown


@tracing.traced("article.extract", tracing.CHAIN, input=lambda html, url: {"url": url, "html_chars": len(html)}, output=article_output)
def extract_article_from_html(html: str, url: str) -> ArticleExtraction:
    """Extract readable content from already-fetched HTML."""
    # Before anything reads the HTML: point every <img> at the real image
    # rather than its responsive placeholder (see upgrade_responsive_images).
    # Done here, once, so the metadata read and the video splice below both
    # work on the same tree trafilatura saw.
    html = upgrade_responsive_images(html)
    markdown = trafilatura.extract(
        html,
        url=url,
        output_format="markdown",
        include_images=True,
        # Kept as real [text](url) markdown links, which the frontend's
        # existing markdown pipeline (remark-gfm) already renders as
        # ordinary clickable <a> tags with no extra plumbing — this is the
        # reader's own way to explore further, rather than this app trying
        # to pre-fetch/snapshot everything a page links to (see
        # services/article_crawl.py's docstring for why that idea was
        # dropped in favor of this simpler one).
        include_links=True,
        # NOT with_metadata=True: that makes trafilatura PREPEND a YAML
        # frontmatter block ("---\ntitle: ...\nauthor: ...\nurl: ...\n---")
        # directly into the returned markdown string — confirmed empirically
        # identical body either way, this is the only difference. Every
        # article in the library had that block sitting as its own first
        # chunk, shown to the reader like ordinary body text: rendered as
        # markdown, a run of non-blank "key: value" lines with no blank line
        # between them collapses into a single paragraph — one unreadable
        # run-on line at the top of every article. The title this app
        # actually uses already comes from the separate extract_metadata()
        # call below, so with_metadata here bought nothing but the bug.
        with_metadata=False,
    )
    if not markdown or len(markdown.strip()) < MIN_EXTRACTED_CHARS:
        raise ArticleExtractionError(
            "Couldn't extract readable content from that page — it may require "
            "a login, a subscription, or JavaScript to render."
        )

    meta = trafilatura.extract_metadata(html, default_url=url)
    title = _page_title(html, (meta.title if meta else None), markdown, url)

    markdown = _clean_markdown(markdown)

    candidates = _image_urls_in(markdown)[:MAX_IMAGES]
    # follow_redirects is deliberately NOT set here — safe_send_sync (used
    # inside _is_worth_keeping) forces it off on every call and walks
    # redirects itself, hop by hop, re-checked; a client-level True here
    # would be dead configuration that reads as if it still did something.
    #
    # The checks themselves run concurrently — httpx.Client is thread-safe,
    # and with MAX_IMAGES now at 60 a fully serial HEAD-then-maybe-ranged-GET
    # per image would be a long, and pointless, wait: none of these requests
    # depend on each other.
    with httpx.Client(transport=safe_sync_transport()) as client:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            checked = pool.map(lambda u: (u, _is_worth_keeping(client, u)), candidates)
            kept = {u for u, worth_keeping in checked if worth_keeping}

    all_refs = _image_urls_in(markdown)
    markdown = _drop_image_refs(markdown, {u for u in all_refs if u not in kept})
    markdown = _clean_markdown(markdown)

    # After the image pass, so a video block is never mistaken for an image
    # reference and size-checked (a video legitimately weighs megabytes) or
    # dropped by _drop_image_refs.
    markdown = splice_videos_into_markdown(markdown, html)

    # Same key shape create_chunks_from_markdown's own _image_refs() derives
    # per chunk (the last path segment) — this is what lets the chunker's
    # existing image-reference extraction line up with these URLs without
    # any change to the chunker itself.
    asset_map = {u.rsplit("/", 1)[-1]: u for u in kept}

    return ArticleExtraction(title=title, markdown=markdown, asset_map=asset_map)
