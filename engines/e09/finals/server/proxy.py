"""Which address a request really comes from. X-Forwarded-For is a header any client can write, so it is believed only when the
TCP peer is a proxy the operator named (CUTPLAN_TRUSTED_PROXIES, default none). Otherwise rate limits could be dodged by sending a new fake address each time."""

from __future__ import annotations
import ipaddress
from typing import Iterable

_nets: list = []
_names: set[str] = set()


def configure(entries: Iterable[str]):
    """Replace the trusted proxy list: IP addresses or CIDR ranges (a plain name is compared as text)."""
    _nets.clear()
    _names.clear()
    for e in entries:
        e = e.strip()
        if not e:
            continue
        try:
            _nets.append(ipaddress.ip_network(e, strict=False))
        except ValueError:
            _names.add(e)


def _trusted(address: str) -> bool:
    if address in _names:
        return True
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in n for n in _nets)


def client_address(peer: str | None, forwarded: str = "") -> str:
    """The caller's address. With a trusted peer, the right-most X-Forwarded-For entry that is not itself a trusted proxy; otherwise the peer."""
    peer = peer or "?"
    if not forwarded or not _trusted(peer):
        return peer
    for hop in reversed([h.strip() for h in forwarded.split(",") if h.strip()]):
        if not _trusted(hop):
            return hop
    return peer
