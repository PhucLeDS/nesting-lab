"""Blobs and hashes. JSON text keeps every float exactly (Python writes the shortest repr that reads back to the same bits),
so a stored layout comes back bit-identical; zlib only makes it smaller."""

from __future__ import annotations
import hashlib, json, zlib


def pack(value) -> bytes:
    return zlib.compress(json.dumps(value, separators=(",", ":"), allow_nan=True).encode("utf-8"), 6)


def unpack(blob: bytes | None):
    return None if blob is None else json.loads(zlib.decompress(blob).decode("utf-8"))


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(value) -> str:
    """Same order content -> same hash, whatever the key order."""
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":")))
