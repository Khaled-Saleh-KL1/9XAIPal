"""Shared SSRF guard: does a URL's host resolve only to public address space?

Used anywhere the server fetches a URL supplied (directly or indirectly) by a
client — a reader-chosen image (services/image_service.py), a web article to
import, or an image found inside one (services/article_extraction.py). A host
that resolves to private/loopback/link-local/reserved/multicast space is
refused outright; DNS failure is treated as unsafe too, since a host we can't
resolve is a host we shouldn't fetch from.

Two variants, one classifier: async for FastAPI request handlers, sync
(blocking) for Celery's worker, which runs everything synchronously — see
core/celery_app.py's module docstring.

safe_send_sync/safe_send_async close a second hole in the same guard: every
caller used to check only the URL it was GIVEN, then fetch it with httpx's
own follow_redirects=True. httpx never re-runs a caller's check against
where a redirect actually leads, so a host that legitimately resolves to a
public address can 302 the request anywhere it likes afterward — the cloud
metadata address, localhost, an internal service — and the check that just
ran is worthless. These walk the redirect chain themselves, hop by hop,
re-validating before following each one.
"""

import zlib
import time
import asyncio
import ipaddress
import socket
from typing import Union
from urllib.parse import urlparse

import httpcore
import httpx

IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]


# Ranges Python's own flags have missed on some versions (the stdlib tables
# changed between 3.11 and 3.12), listed explicitly so the answer does not
# depend on the interpreter: shared/CGNAT, "this network", IETF protocol
# assignments, benchmarking, reserved/broadcast, unique-local, link-local.
_EXTRA_BLOCKED = tuple(
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",
        "100.64.0.0/10",
        "192.0.0.0/24",
        "198.18.0.0/15",
        "240.0.0.0/4",
        "fc00::/7",
        "fe80::/10",
        "::/128",
    )
)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _embedded_ipv4(ip: IPAddress):
    """The IPv4 address hidden inside an IPv6 one (mapped, NAT64, 6to4,
    Teredo server), or None. Those forms reach the IPv4 host they wrap."""
    if ip.version != 6:
        return None
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip in _NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip.teredo is not None:
        return ip.teredo[0]
    return None


def _is_unsafe_ip(ip: IPAddress) -> bool:
    inner = _embedded_ipv4(ip)
    if inner is not None and _is_unsafe_ip(inner):
        return True
    return (
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or any(ip in net for net in _EXTRA_BLOCKED if net.version == ip.version)
    )


def _any_unsafe(infos) -> bool:
    """True if any resolved address is unsafe, or couldn't even be parsed —
    an address this module can't classify is not one it should call safe."""
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return True
        if _is_unsafe_ip(ip):
            return True
    return False


async def resolves_to_private_address(url: str) -> bool:
    """Async variant, for FastAPI request handlers.

    Uses the loop's async getaddrinfo so DNS lookups never block the event
    loop.
    """
    host = urlparse(url).hostname
    if not host:
        return True
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, None, type=socket.SOCK_STREAM
        )
    except OSError:
        return True
    return _any_unsafe(infos)


async def _resolve_public_address(host: str) -> str:
    """Resolve once and return an address that is safe to connect to.

    The returned address is passed directly to the TCP backend. That binds
    validation to the connection itself instead of validating one DNS answer
    and letting the HTTP client resolve the hostname a second time.
    """
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, None, type=socket.SOCK_STREAM
        )
    except OSError as e:
        raise UnsafeRedirectError(f"could not resolve host: {host}") from e
    if not infos or _any_unsafe(infos):
        raise UnsafeRedirectError(f"refusing to fetch from private/internal address: {host}")
    return str(infos[0][4][0])


def resolves_to_private_address_sync(url: str) -> bool:
    """Sync/blocking variant, for the Celery worker (sync throughout)."""
    host = urlparse(url).hostname
    if not host:
        return True
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return True
    return _any_unsafe(infos)


def _resolve_public_address_sync(host: str) -> str:
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as e:
        raise UnsafeRedirectError(f"could not resolve host: {host}") from e
    if not infos or _any_unsafe(infos):
        raise UnsafeRedirectError(f"refusing to fetch from private/internal address: {host}")
    return str(infos[0][4][0])


# httpx's own default is 20. A shorter budget is deliberate: every hop costs
# a DNS lookup plus a full request timeout, and on the --concurrency=1 worker
# that time is taken from every other document queued behind this one. 10
# still clears the longest legitimate chain seen in practice — a DOI resolver
# landing on a publisher, then its CDN, then a paywall check, then the PDF —
# which 5 did not.
MAX_SAFE_REDIRECTS = 10


class UnsafeRedirectError(Exception):
    """A redirect chain led to (or couldn't be confirmed clear of) a
    private/internal address, or named a target this module refuses to
    resolve at all."""


class TooManyRedirectsError(UnsafeRedirectError):
    """The chain never landed within `max_redirects` hops.

    A subclass so every existing `except UnsafeRedirectError` keeps catching
    it, while a caller that wants to tell a reader the difference can catch
    this first: a long-but-legitimate chain is not the same finding as a link
    pointing at the LAN, and reporting the second for the first blames the
    reader for someone else's redirect config (see
    article_extraction.fetch_resource).
    """


class _PinnedAsyncNetworkBackend(httpcore.AsyncNetworkBackend):
    """Connect to the DNS answer just vetted, while httpcore keeps the host.

    httpcore uses the original request hostname for Host and TLS SNI; only
    the socket destination is substituted. That retains virtual-host routing
    and certificate verification while removing the DNS TOCTOU window.
    """

    def __init__(self) -> None:
        self._backend = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        address = await _resolve_public_address(str(host))
        return await self._backend.connect_tcp(
            address, port, timeout=timeout, local_address=local_address, socket_options=socket_options
        )

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        return await self._backend.connect_unix_socket(path, timeout=timeout, socket_options=socket_options)

    async def sleep(self, seconds):
        await self._backend.sleep(seconds)


class _PinnedSyncNetworkBackend(httpcore.NetworkBackend):
    def __init__(self) -> None:
        self._backend = httpcore.SyncBackend()

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        address = _resolve_public_address_sync(str(host))
        return self._backend.connect_tcp(
            address, port, timeout=timeout, local_address=local_address, socket_options=socket_options
        )

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        return self._backend.connect_unix_socket(path, timeout=timeout, socket_options=socket_options)

    def sleep(self, seconds):
        self._backend.sleep(seconds)


def safe_async_transport() -> httpx.AsyncHTTPTransport:
    """HTTPX transport whose TCP connections are pinned to vetted DNS IPs."""
    transport = httpx.AsyncHTTPTransport(trust_env=False)
    transport._pool._network_backend = _PinnedAsyncNetworkBackend()  # type: ignore[attr-defined]
    return transport


def safe_sync_transport() -> httpx.HTTPTransport:
    """Synchronous counterpart for Celery's article-fetching worker."""
    transport = httpx.HTTPTransport(trust_env=False)
    transport._pool._network_backend = _PinnedSyncNetworkBackend()  # type: ignore[attr-defined]
    return transport


# A malformed Location header reaches this code as a URL-parsing failure, not
# an HTTP one: idna.IDNAError (a UnicodeError) for a broken A-label such as
# `http://xn--/`, UnicodeEncodeError for a raw non-ASCII byte, httpx.InvalidURL
# for the rest. None of them is an httpx.HTTPError, so uncaught they escape
# every call site's `except httpx.HTTPError` and surface to the reader as an
# internal server failure — for a header on someone else's page that they have
# no control over and cannot act on.
#
# ⚠ They surface from client.send(), NOT from url.join(): httpx parses the
# Location eagerly while building `response.next_request`, even when the send
# passes follow_redirects=False. Guarding only the join — the obvious-looking
# place, and where this was first written — catches none of them. Verified
# against httpx 0.28.1: url.join('http://xn--/') returns a URL happily and the
# IDNAError comes out of the send that produced the redirect.
_URL_PARSE_ERRORS = (UnicodeError, httpx.InvalidURL)


def _next_hop(response: httpx.Response, location: str) -> str:
    """Resolve a Location header against the URL that returned it.

    The http/https allowlist each caller applies to the URL it was GIVEN has
    to hold for every hop too, or a redirect walks straight out of it. httpx
    would refuse a `gopher://` hop by itself today (UnsupportedProtocol,
    raised before any I/O), but that is luck rather than a guarantee this
    module should rest a security check on.
    """
    try:
        target = str(response.url.join(location))
    except _URL_PARSE_ERRORS as e:
        raise UnsafeRedirectError(f"unusable redirect target: {location!r}") from e
    if not target.lower().startswith(("http://", "https://")):
        raise UnsafeRedirectError(f"refusing to follow a non-HTTP redirect: {target}")
    return target


def safe_send_sync(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    stream: bool = False,
    max_redirects: int = MAX_SAFE_REDIRECTS,
    **kwargs,
) -> httpx.Response:
    """Sync variant of the redirect-safe fetch — see the module docstring.

    Forces follow_redirects=False on every hop regardless of how `client`
    itself was constructed, so a caller's existing `httpx.Client(...)` needs
    no changes. On a stream=True call, the caller owns closing the returned
    response (this function only closes the intermediate redirect responses
    it consumes itself) — same contract as calling client.send() directly.
    """
    current = url
    for _ in range(max_redirects + 1):
        if resolves_to_private_address_sync(current):
            raise UnsafeRedirectError(f"refusing to fetch from private/internal address: {current}")
        try:
            request = client.build_request(method, current, **kwargs)
            response = client.send(request, follow_redirects=False, stream=stream)
        except _URL_PARSE_ERRORS as e:
            raise UnsafeRedirectError(f"unusable redirect target from {current}: {e}") from e
        if not response.is_redirect:
            return response
        location = response.headers.get("location")
        if not location:
            # A 3xx carrying no Location. httpx's is_redirect is status-code
            # only (300/304/305 all land here), so this is reachable rather
            # than theoretical. There is nothing to follow and nothing to
            # validate, so hand it back UNREAD — closing it first would give
            # a stream=True caller a response whose body can never be read —
            # and let the caller's own raise_for_status() or is_success check
            # decide what a bare 3xx means to it.
            return response
        response.close()
        current = _next_hop(response, location)
    raise TooManyRedirectsError(f"too many redirects: {url}")


async def safe_send_async(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    stream: bool = False,
    max_redirects: int = MAX_SAFE_REDIRECTS,
    **kwargs,
) -> httpx.Response:
    """Async variant of safe_send_sync, for FastAPI request handlers."""
    current = url
    for _ in range(max_redirects + 1):
        if await resolves_to_private_address(current):
            raise UnsafeRedirectError(f"refusing to fetch from private/internal address: {current}")
        try:
            request = client.build_request(method, current, **kwargs)
            response = await client.send(request, follow_redirects=False, stream=stream)
        except _URL_PARSE_ERRORS as e:
            raise UnsafeRedirectError(f"unusable redirect target from {current}: {e}") from e
        if not response.is_redirect:
            return response
        location = response.headers.get("location")
        if not location:
            # See the sync variant: returned unread, deliberately not closed.
            return response
        await response.aclose()
        current = _next_hop(response, location)
    raise TooManyRedirectsError(f"too many redirects: {url}")


# ── Reading a stranger's response ───────────────────────────────────────────
#
# httpx unpacks a compressed body one network chunk at a time with no ceiling,
# so 64 KB on the wire can become gigabytes before a length check runs. These
# read the bytes as sent and unpack them only up to the caller's limit.

# What to ask a server for: the two encodings unpacked below.
ACCEPT_ENCODING = "gzip, deflate"


MAX_MEMBERS = 1000      # gzip streams in one body
_STEP = 4096


class BodyTooLarge(ValueError):
    def __init__(self, limit: int):
        super().__init__(f"response body is larger than {limit} bytes")
        self.limit = limit


class _CappedBody:
    def __init__(self, response: httpx.Response, limit, seconds: float):
        encoding = response.headers.get("content-encoding", "").strip().lower()
        self.gzip = encoding in ("gzip", "x-gzip")
        self.tail, self.done, self.received = b"", False, False
        self.raw, self.members = 0, 1
        if encoding in ("", "identity"):
            self.unpack = None
        elif encoding in ("gzip", "x-gzip"):
            self.unpack = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif encoding == "deflate":
            self.unpack = zlib.decompressobj()
        else:
            raise httpx.DecodingError(f"unsupported content encoding: {encoding}")
        self.limit_for = limit if callable(limit) else lambda _so_far: limit
        # Each read has its own timeout; this one stops a sender that trickles.
        self.deadline = time.monotonic() + seconds
        self.content = bytearray()

    def _next_member(self, rest) -> bool:
        """A gzip body may be several streams one after another. Anything else after the end is dropped, and not
        kept: zlib would hold every later byte in memory. True when another stream starts at ``rest``."""
        if not self.gzip or self.done:
            return False
        if len(rest) < 2:
            self.tail = bytes(rest)
            return False
        if rest[:2] != b"\x1f\x8b":
            self.done = True
            return False
        self.members += 1
        if self.members > MAX_MEMBERS:
            raise BodyTooLarge(self.limit_for(self.content))
        self.unpack = zlib.decompressobj(16 + zlib.MAX_WBITS)
        return True

    def finish(self) -> bytes:
        if self.unpack is not None and self.received and not self.unpack.eof:
            raise httpx.DecodingError("the compressed body was cut off")
        return bytes(self.content)

    def _check(self) -> None:
        if time.monotonic() > self.deadline:
            raise httpx.ReadTimeout("the response took too long to arrive")

    def feed(self, chunk: bytes) -> None:
        self._check()
        self.received = self.received or bool(chunk)
        if self.unpack is None:
            self.content += chunk
            limit = self.limit_for(self.content)
            if len(self.content) > limit:
                raise BodyTooLarge(limit)
            return
        # The bytes as sent have a ceiling too: compression adds almost nothing to what it cannot shrink.
        self.raw += len(chunk)
        if self.tail:
            chunk, self.tail = self.tail + chunk, b""
        data, at = memoryview(chunk), 0
        while at < len(data):
            if self.unpack.eof and not self._next_member(data[at:]):
                break
            self._check()
            piece = data[at:at + _STEP]          # a slice at a time, so what is left over is never copied whole
            room = max(1, self.limit_for(self.content) - len(self.content) + 1)
            try:
                self.content += self.unpack.decompress(piece, room)
            except zlib.error as error:
                raise httpx.DecodingError(f"unreadable compressed body: {error}") from error
            left = self.unpack.unused_data if self.unpack.eof else self.unpack.unconsumed_tail
            at += len(piece) - len(left)
            limit = self.limit_for(self.content)
            if len(self.content) > limit:
                raise BodyTooLarge(limit)
        limit = self.limit_for(self.content)
        if self.raw > limit + limit // 100 + 64 * 1024:
            raise BodyTooLarge(limit)


def read_capped(response: httpx.Response, limit, seconds: float = 300.0) -> bytes:
    """The body of a ``stream=True`` response. ``limit`` is a byte count, or a
    function of the bytes read so far that returns one."""
    body = _CappedBody(response, limit, seconds)
    # As received (no chunk size, which would wait to fill it). Unpacked here when compressed.
    for chunk in (response.iter_raw() if body.unpack else response.iter_bytes()):
        body.feed(chunk)
    return body.finish()


async def aread_capped(response: httpx.Response, limit, seconds: float = 300.0) -> bytes:
    body = _CappedBody(response, limit, seconds)
    async for chunk in (response.aiter_raw() if body.unpack else response.aiter_bytes()):
        body.feed(chunk)
    return body.finish()


class CappedTransport(httpx.BaseTransport):
    """For a client that reads whole responses (a JSON API): no answer larger than ``limit`` bytes, unpacked."""

    def __init__(self, limit: int, inner: httpx.BaseTransport | None = None):
        self.limit, self.inner = limit, inner or httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        request.headers["Accept-Encoding"] = ACCEPT_ENCODING
        response = self.inner.handle_request(request)
        try:
            content = read_capped(response, self.limit)
        finally:
            response.close()
        headers = [(k, v) for k, v in response.headers.multi_items()
                   if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")]
        return httpx.Response(response.status_code, headers=headers, content=content, extensions=response.extensions)

    def close(self) -> None:
        self.inner.close()
