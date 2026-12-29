"""Size names of the other parts of a request (counts, piece_rot, placements) matched to the names of the order, by size_key (see sizes.py)."""

from __future__ import annotations
from .sizes import SizeError, size_key, size_name, sort_sizes


def names_of(inp: dict) -> dict:
    """size_key -> the name used in `inp` (already unified: the order's names, then sizes that only the pieces have)."""
    names = {}
    for n in list(inp["order"]) + [p["size"] for p in inp["pieces"]]:
        names.setdefault(size_key(n), size_name(n))
    return names


def match(x, names: dict) -> str:
    """The order's name for the size x (any spelling); SizeError (Vietnamese message) when the input has no such size."""
    n = size_name(x)
    if (k := size_key(n)) in names:
        return names[k]
    raise SizeError(f"Cỡ «{n}» không có trong dữ liệu đầu vào (các cỡ có: {', '.join(sort_sizes(names.values()))}).")


def match_counts(counts: dict, names: dict) -> dict:
    out = {}
    for s, v in counts.items():
        k = match(s, names)
        if k in out:
            raise SizeError(f"Cỡ «{k}» được ghi hai lần.")
        out[k] = v
    return out
