"""Core model for the cutting-plan problem: input parsing, engine instance building, independent validation."""

from __future__ import annotations
import json, math, os, subprocess, threading
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
import numpy as np
import shapely
from shapely.geometry import LinearRing, LineString, MultiPolygon, Point, Polygon
from .sizes import sort_sizes, unify

SIZES = [
    "S",
    "M",
    "L",
    "XL",
]  # only what an order with no size names of its own looks like (assistant default); an order uses its own names
MODES = ("one_way", "per_set", "free")
ROOT = Path(__file__).resolve().parents[1]
# Fewer circles per piece in the engine's overlap measure: more moves per second, +0.47 points on whole orders (issue #72).
os.environ.setdefault("KAS_POLES", "32:0,8:0.8,4:0.9")
ENGINE = os.environ.get("ENGINE_BIN", str(ROOT / "engine/target/release/marker"))


def area(v):
    return abs(sum(v[i][0] * v[(i + 1) % len(v)][1] - v[(i + 1) % len(v)][0] * v[i][1] for i in range(len(v)))) / 2


@dataclass
class Order:
    W: float
    order: dict  # size -> int (only sizes > 0)
    pieces: list  # raw piece dicts
    name: str = ""
    by_size: dict = field(default_factory=dict)
    kit_area: dict = field(default_factory=dict)

    @staticmethod
    def parse(d: dict, name="") -> "Order":
        d = unify(d)  # one name per size from here on (harmless when the request model has done it already)
        W = float(d["W"])
        order = {s: int(q) for s, q in d["order"].items() if int(q) > 0}
        if not order:
            raise ValueError("Đơn hàng trống")
        o = Order(W, order, d["pieces"], name)
        for s in order:
            o.by_size[s] = [p for p in d["pieces"] if p["size"] == s and int(p["quantity"]) > 0]
            if not o.by_size[s]:
                raise ValueError(f"Cỡ {s} có trong đơn hàng nhưng không có rập")
            o.kit_area[s] = sum(area(p["vertices"]) * int(p["quantity"]) for p in o.by_size[s])
        return o

    @property
    def sizes(self):
        return sort_sizes(self.order)


def rot(v, deg):
    return [[-x, -y] for x, y in v] if deg == 180 else [[x, y] for x, y in v]


@dataclass
class Item:
    """One engine item type. `slots` lists the set_id of each copy, so demand = len(slots)."""

    size: str
    piece: dict
    angles: list
    slots: list


def build_items(o: Order, counts: dict, mode: str, flips: dict | None = None, piece_rot: dict | None = None):
    """counts: size->sets. flips: size->number of sets turned 180° (per_set mode; the last ones of each size).
    piece_rot: (size,id)->0|180 fixed by the user (free mode)."""
    items, sid = [], 0
    for s in o.sizes:
        n = counts.get(s, 0)
        if not n:
            continue
        ids = list(range(sid + 1, sid + n + 1))
        sid += n
        f = (flips or {}).get(s, 0) if mode == "per_set" else 0
        for p in o.by_size[s]:
            q = int(p["quantity"])
            if mode == "free":
                fixed = (piece_rot or {}).get((s, p["id"]))
                items.append(
                    Item(s, p, [0.0, 180.0] if fixed is None else [float(fixed)], [i for i in ids for _ in range(q)])
                )
            else:
                if n - f:
                    items.append(Item(s, p, [0.0], [i for i in ids[: n - f] for _ in range(q)]))
                if f:
                    items.append(Item(s, p, [180.0], [i for i in ids[n - f :] for _ in range(q)]))
    return items


# ---- outlines the engine cannot take as they are
# It works in f32, wants a strictly simple polygon and needs a little room to place a piece. Pieces that break one of these get an outline
# of their own for the engine only; everything outside MarkerRun keeps the original vertices and the same (item, deg, tx, ty).
FAR = (
    8192.0  # f32 steps are 0.0005 mm up to here and grow beyond: outlines further from the origin are moved next to it
)
CUT = 0.004  # width (mm) of the slit that joins a hole to the outside: a square corner gets 0.002 mm into it, far below SAFE_OVERLAP; sharper tips are left to accept()
GROW = (0.0, 0.001, 0.002, 0.004)  # outward offsets (mm) tried in turn to close a touching or almost touching place


def _room(W):
    return min(
        0.005, max(0.001, 1e-6 * W)
    )  # vertical play (mm) for a piece as high as the cloth; f32 steps are 1.2e-4 mm at 1500


def _polygonal(g):
    """Polygon parts only, like the validator: zero-width spikes and bridges have no area."""

    def parts(g):
        return [g] if g.geom_type == "Polygon" else [p for q in getattr(g, "geoms", ()) for p in parts(q)]

    found = [p for p in parts(g) if not p.is_empty]
    return found[0] if len(found) == 1 else MultiPolygon(found)


def solid(v):
    """The area a piece covers. An outline that touches itself keeps its holes, as in validate.py; one that crosses itself is ambiguous, so
    everything it encloses counts (never less than what validate.py measures)."""
    g = Polygon(v)
    if g.is_valid:
        return g
    x0, y0 = v[0]
    ring = LinearRing(v)
    g = _polygonal(shapely.make_valid(g))
    if abs(g.area - area([[x - x0, y - y0] for x, y in v])) <= CUT * ring.length:
        return g  # no part is wound twice or backwards: it only touches itself
    return _polygonal(shapely.union_all(shapely.get_parts(shapely.polygonize([shapely.node(ring)]))))


def _engine_takes(v) -> bool:
    """The engine's own test (jagua-rs SPolygon::new): f32, edges under 1e-5 of the diameter dropped, then no two edges may touch."""
    a = np.asarray(v, dtype=np.float32).astype(float)
    if len(a) > 1 and (a[0] == a[-1]).all():
        a = a[:-1]
    short = 1e-5 * 2 * shapely.minimum_bounding_radius(shapely.multipoints(a))
    kept = []
    for p in a.tolist():
        if not kept or math.dist(p, kept[-1]) >= short:
            kept.append(p)
    while len(kept) > 1 and math.dist(kept[-1], kept[0]) < short:
        kept.pop()
    if len(kept) < 3:
        return False
    g = Polygon(kept)
    return g.is_valid and shapely.minimum_clearance(g) > 4 * float(
        np.spacing(np.float32(np.abs(a).max()))
    )  # it moves the piece around in f32: a gap of an f32 step or two can close


def _open_holes(g):
    """Cut every hole open to the outside where the wall is thinnest; None when that does not leave one piece."""
    while g.interiors:
        line = min((shapely.shortest_line(h, g.exterior) for h in g.interiors), key=lambda t: t.length)
        (x1, y1), (x2, y2) = line.coords
        n = math.hypot(x2 - x1, y2 - y1)
        if n < 1e-6:
            cut = Point(x1, y1).buffer(CUT, quad_segs=2)
        else:
            ux, uy = (
                (x2 - x1) / n * CUT,
                (y2 - y1) / n * CUT,
            )  # a little past both ends, so slanted walls are cut through
            cut = LineString([(x1 - ux, y1 - uy), (x2 + ux, y2 + uy)]).buffer(CUT / 2, cap_style="flat")
        parts = [p for p in shapely.get_parts(g.difference(cut)) if p.area > CUT * CUT]
        if len(parts) != 1 or len(parts[0].interiors) >= len(g.interiors):
            return None
        g = parts[0]
    return g


def _simple(v):
    """One simple polygon (vertex list) that nearly equals or contains the piece, for an outline the engine refuses."""
    whole = solid(v)
    line = LineString([*v, v[0]]).difference(whole.buffer(1e-6))  # zero-width spikes and bridges outside the area
    for grow in GROW:
        g = whole if line.length < CUT else whole.union(line.buffer(max(grow, GROW[1]), cap_style="square"))
        if grow:
            g = g.buffer(grow, join_style="mitre")
        if g.geom_type != "Polygon":
            continue
        for h in (_open_holes(g), Polygon(g.exterior)):
            if h is not None and _engine_takes(w := [list(p) for p in h.exterior.coords[:-1]]):
                return w
    return [list(p) for p in whole.convex_hull.exterior.coords[:-1]]


@lru_cache(maxsize=4096)
def _near_outline(key):
    """((dx, dy), outline moved by -(dx, dy), whether it was redrawn)."""
    v = [list(p) for p in key]
    d = (0.0, 0.0)
    if max(abs(c) for p in v for c in p) > FAR:
        d = (min(x for x, _ in v), min(y for _, y in v))
        v = [[x - d[0], y - d[1]] for x, y in v]
    ok = _engine_takes(v)
    return d, v if ok else _simple(v), not ok


def outline(v):
    """The piece as one simple polygon, in its own coordinates: `v` itself unless it touches or crosses itself."""
    (dx, dy), w, redrawn = _near_outline(tuple(map(tuple, v)))
    return [[x + dx, y + dy] for x, y in w] if redrawn else v


@dataclass(frozen=True)
class EngineShape:
    """`data` = the engine's outline of a piece, moved by -(dx, dy). A piece as high as the cloth is made a hair lower and always stands in
    the middle: its middle is at height `mid` in `data` and `mid0` in the original."""

    data: list
    dx: float = 0.0
    dy: float = 0.0
    mid: float | None = None
    mid0: float = 0.0


def engine_shape(v, W) -> EngineShape | None:
    """None: the engine takes the original vertices unchanged."""
    (dx, dy), w, redrawn = _near_outline(tuple(map(tuple, v)))
    y0, y1 = min(y for _, y in w), max(y for _, y in w)
    most = W - _room(W)
    if y1 - y0 <= most:
        return EngineShape(w, dx, dy) if redrawn or dx or dy else None
    mid = (y0 + y1) / 2
    k = most / (y1 - y0)
    return EngineShape(
        [[x, mid + (y - mid) * k] for x, y in w], dx, dy, mid, (min(y for _, y in v) + max(y for _, y in v)) / 2
    )


def _move(shapes, placed, W, back=False):
    """placed list from original vertices to engine outlines, or back."""
    out = []
    for t in placed:
        s = shapes[int(t[0])]
        if s is not None:
            i, deg, tx, ty = t
            r = -1 if int(round(deg)) % 360 == 180 else 1
            b = -1 if back else 1
            t = (
                i,
                deg,
                tx + b * r * s.dx,
                ty + b * r * s.dy if s.mid is None else W / 2 - r * (s.mid0 if back else s.mid),
            )
        out.append(t)
    return out


def engine_instance(o: Order, items, shapes=None):
    shapes = shapes or [engine_shape(it.piece["vertices"], o.W) for it in items]
    return {
        "name": "m",
        "strip_height": o.W,
        "items": [
            {
                "id": i,
                "demand": len(it.slots),
                "orientation": {"rotation": {"mode": "discrete", "angles": it.angles}},
                "shape": {"type": "simple_polygon", "data": s.data if s else it.piece["vertices"]},
                "min_quality": None,
            }
            for i, (it, s) in enumerate(zip(items, shapes))
        ],
    }


class MarkerRun:
    """One engine process. `best` = (length, placed) is updated live by run(); stop() ends it early, keeping `best`."""

    exe = None  # a binary to use instead of ENGINE (the start-up self-test of the v3 build)

    def __init__(self, o, items, seconds, seed=0, workers=1, explore_frac=0.5, warm=None, pinned=()):
        self.shapes = [engine_shape(it.piece["vertices"], o.W) for it in items]
        self.W = o.W
        if warm and any(self.shapes):
            warm = {**warm, "items": _move(self.shapes, warm["items"], o.W)}
        self.job = {
            "instance": engine_instance(o, items, self.shapes),
            "seed": seed,
            "workers": workers,
            "explore": seconds * explore_frac,
            "compress": seconds * (1 - explore_frac),
            "warm": warm,
            "pinned": list(pinned),
        }
        self.best = None
        self.proc = None
        self.stopped = False
        self.trace = []
        self.err = ""

    def run(self, on_improve=None):
        self.proc = subprocess.Popen(
            ["nice", "-n", "5", self.exe or ENGINE],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            if self.stopped:
                self.proc.kill()
            self.proc.stdin.write(json.dumps(self.job))
            self.proc.stdin.close()
        except BrokenPipeError:
            pass
        for line in self.proc.stdout:
            try:
                d = json.loads(line)
            except ValueError:
                continue  # line cut by a kill
            self.best = (d["w"], _move(self.shapes, [tuple(x) for x in d["items"]], self.W, back=True))
            self.trace.append((d["t"], d["w"]))
            if on_improve:
                on_improve(self)
        self.err = self.proc.stderr.read()[-2000:]
        self.proc.wait()
        self.proc.stdout.close()
        self.proc.stderr.close()
        return self.best

    def stop(self):
        self.stopped = True
        if self.proc and self.proc.poll() is None:
            self.proc.kill()


def to_placements(items, placed, marker_id=1, shift=True):
    """Exact f64 placements in the exam's output format (+ rotation); the layout is shifted so that min x = 0."""
    out, cnt = [], {}
    for i, deg, tx, ty in placed:
        it = items[int(i)]
        deg = int(round(deg)) % 360
        k = cnt.get(i, 0)
        cnt[i] = k + 1
        out.append(
            {
                "marker_id": marker_id,
                "set_id": it.slots[k],
                "size": it.size,
                "piece_id": it.piece["id"],
                "rotation": deg,
                "vertices": [[x + tx, y + ty] for x, y in rot(it.piece["vertices"], deg)],
            }
        )
    x0 = min(x for q in out for x, _ in q["vertices"]) if shift else 0.0
    for q in out:
        q["vertices"] = [[round(x - x0, 6), round(y, 6)] for x, y in q["vertices"]]
    return out


def length(pl):
    return max(x for q in pl for x, _ in q["vertices"])


def max_overlap(pl, W):
    """(max penetration depth in mm, max outside-of-cloth in mm). Depth: the larger of 2 * overlap area / perimeter (long flat overlaps)
    and the depth of the corners of the overlap inside either piece (sharp tips), as in validate.py."""
    from shapely import STRtree, distance, get_coordinates, points

    P = [solid(q["vertices"]) for q in pl]
    t = STRtree(P)
    worst = 0.0
    a, b = t.query(P, predicate="intersects")
    for i, j in zip(a, b):
        if i < j:
            x = P[i].intersection(P[j])
            if x.area > 0:
                worst = max(worst, 2 * x.area / x.length)
                tips = points(get_coordinates(x))  # sharp tips: small area, but deep
                worst = max(
                    worst, max(max(u, v) for u, v in zip(distance(tips, P[i].boundary), distance(tips, P[j].boundary)))
                )
    out = max(
        max(-min(y for _, y in q["vertices"]), max(y for _, y in q["vertices"]) - W, -min(x for x, _ in q["vertices"]))
        for q in pl
    )
    return worst, out


# ---- engine choice at start: a build for x86-64-v3 (AVX2) next to the baseline one is +27 to +34 % search speed (issue F38, F53)
V3_FLAGS = (
    "avx2",
    "bmi1",
    "bmi2",
    "fma",
    "movbe",
    "f16c",
    ("abm", "lzcnt"),
)  # the x86-64-v3 level; in /proc/cpuinfo lzcnt shows as abm


def cpu_has_v3(cpuinfo="/proc/cpuinfo") -> bool:
    import platform

    if platform.system() != "Linux" or platform.machine() not in ("x86_64", "AMD64"):
        return False
    try:
        for line in open(cpuinfo):
            if line.startswith("flags"):
                fl = set(line.split(":", 1)[1].split())
                return all((f in fl) if isinstance(f, str) else any(x in fl for x in f) for f in V3_FLAGS)
    except OSError:
        pass
    return False


def v3_runs(path: str) -> bool:
    """The binary solves a tiny order (a crash with an illegal instruction, a hang or no layout means no)."""
    try:
        rect = lambda w, h: [[0, 0], [w, 0], [w, h], [0, h]]
        o = Order.parse(
            {
                "W": 500,
                "order": {"S": 1},
                "pieces": [{"id": "a", "size": "S", "quantity": 2, "vertices": rect(200, 100)}],
            },
            "selftest",
        )
        r = MarkerRun(o, build_items(o, {"S": 1}, "free"), 0.4, 0, 1, 0.5)
        r.exe = path
        t = threading.Timer(20, lambda: r.proc and r.proc.kill())
        t.start()
        try:
            r.run()
        finally:
            t.cancel()
        return r.best is not None and r.proc.returncode == 0
    except Exception:
        return False


def choose_engine(base: str) -> str:
    """base + '-v3' when that file is there, the CPU has the v3 flags and the binary passes the self-test; otherwise base (unchanged behaviour)."""
    v3 = base + "-v3"
    return v3 if os.path.isfile(v3) and os.access(v3, os.X_OK) and cpu_has_v3() and v3_runs(v3) else base


ENGINE = choose_engine(ENGINE)
