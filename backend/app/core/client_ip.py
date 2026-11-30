"""The real client address of a request, safe to use as a rate-limit key.

Behind the host's nginx every request reaches the API from the docker
network gateway (the published 127.0.0.1:8000 port is NAT-ed), so
`request.client.host` is the same address for every user. nginx puts the
real peer in X-Real-IP (and appends it to X-Forwarded-For); those headers are
believed ONLY when the direct peer is a trusted proxy, because anyone else
could send them with any value.
"""

import ipaddress

from app.core.config import settings


def _trusted_networks():
    nets = []
    for part in settings.trusted_proxy_cidrs.split(","):
        part = part.strip()
        if part:
            nets.append(ipaddress.ip_network(part, strict=False))
    return nets


def _parse(value: str | None):
    try:
        return ipaddress.ip_address((value or "").strip())
    except ValueError:
        return None


def client_ip(request) -> str:
    peer = request.client.host if request.client else None
    if not peer:
        return "unknown"
    peer_ip = _parse(peer)
    if peer_ip is None or not any(peer_ip in net for net in _trusted_networks() if net.version == peer_ip.version):
        return peer
    real = _parse(request.headers.get("x-real-ip"))
    if real is None:
        xff = request.headers.get("x-forwarded-for", "")
        # nginx appends the address it saw LAST; earlier entries are whatever
        # the client claimed.
        real = _parse(xff.split(",")[-1]) if xff else None
    return str(real) if real is not None else peer
