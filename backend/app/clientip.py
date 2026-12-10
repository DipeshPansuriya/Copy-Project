"""Client IP resolution that only trusts X-Forwarded-For from configured proxies.

CLIP_TRUSTED_PROXIES is a comma-separated list of IPs/CIDRs of the reverse
proxy (nginx, or the Docker bridge gateway). The header is honoured only when
the direct peer is one of them; the client is then the right-most hop that is
not itself a trusted proxy, so a client-supplied left-hand value cannot spoof
the address. Empty (default) means never trust forwarded headers.
"""

from __future__ import annotations

import ipaddress
from functools import lru_cache

from starlette.requests import Request

from .config import settings

_Net = ipaddress.IPv4Network | ipaddress.IPv6Network


@lru_cache(maxsize=16)
def parse_trusted_proxies(raw: str) -> tuple[_Net, ...]:
    """Parse the setting. Rejects wildcards and any match-everything network."""
    nets: list[_Net] = []
    for part in (p.strip() for p in raw.split(",")):
        if not part:
            continue
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError as exc:
            raise ValueError(
                f"CLIP_TRUSTED_PROXIES: invalid entry {part!r} (use IPs or CIDRs, never '*')"
            ) from exc
        if net.prefixlen == 0:
            raise ValueError("CLIP_TRUSTED_PROXIES must not trust every address (/0)")
        nets.append(net)
    return tuple(nets)


def _is_trusted(ip: str, nets: tuple[_Net, ...]) -> bool:
    addr = ipaddress.ip_address(ip)
    return any(addr in net for net in nets)


def client_ip(request: Request) -> str:
    """Real client address, honouring X-Forwarded-For only from trusted proxies."""
    peer = request.client.host if request.client else None
    if peer is None:
        return "unknown"
    nets = parse_trusted_proxies(settings.trusted_proxies)
    if not nets:
        return peer
    try:
        if not _is_trusted(peer, nets):
            return peer
    except ValueError:
        return peer
    xff = request.headers.get("x-forwarded-for")
    if not xff:
        return peer
    hops = [h.strip() for h in xff.split(",")]
    for hop in reversed(hops):
        try:
            if not _is_trusted(hop, nets):
                return hop
        except ValueError:
            return peer  # unparsable hop: do not trust the header at all
    return hops[0]
