"""The sample exam inputs shipped in finals/data."""

from __future__ import annotations
import json
from pathlib import Path
from shapely.geometry import Polygon

N_THUMBS = 3


def thumbnails(pieces: list[dict]) -> list[dict]:
    """Rough outlines of the largest pieces of the first size, for the order list only (never used for nesting)."""
    shapes = [(p["id"], Polygon(p["vertices"])) for p in pieces if p["size"] == pieces[0]["size"]]
    out = []
    for piece_id, shape in sorted(shapes, key=lambda t: -t[1].area)[:N_THUMBS]:
        x0, y0, x1, y1 = shape.bounds
        ring = shape.simplify(max(x1 - x0, y1 - y0) / 150).exterior.coords[:-1]
        out.append({"id": piece_id, "vertices": [[round(x - x0), round(y - y0)] for x, y in ring]})
    return out


class Samples:
    def __init__(self, folder: Path):
        self._data = {p.stem: json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))}

        self._listing = [
            {"name": n, "W": d["W"], "order": d["order"], "thumbs": thumbnails(d["pieces"])}
            for n, d in self._data.items()
        ]

    def listing(self) -> list[dict]:
        return self._listing

    def get(self, name: str):
        return self._data.get(name)
