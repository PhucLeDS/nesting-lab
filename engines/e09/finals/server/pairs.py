"""Interlocking pairs of large pieces (issue #110).

Two concave pieces that fit into each other (hull of the union smaller than the two hulls) are given to the engine as ONE item, the
marker is nested, the pairs are split into pieces again and the engine compresses all pieces freely from that warm start. The pair table
depends on the pieces only: it is computed once per order, in a thread of its own, and a job without it is a plain job.
"""

from __future__ import annotations
import hashlib, json, random, threading, time
from types import SimpleNamespace
import numpy as np, shapely
from shapely import affinity as af
from shapely.geometry import Polygon
from .core import Item, MarkerRun, max_overlap, outline, to_placements

BIG = 0.25  # a piece takes part when its area is at least this share of the largest piece of its size
MAX_PIECES = 10  # at most this many pieces per size (the largest), so that the table stays cheap
FLOOR = -0.05  # pairs worse than this are not even stored
_CACHE: dict = {}
_LOCK = threading.Lock()


def _poly(v):
    g = Polygon(outline(v)).buffer(0)
    if g.geom_type != "Polygon":
        g = max(getattr(g, "geoms", []), key=lambda p: p.area, default=None)
    return g if g is not None and g.geom_type == "Polygon" and g.area > 0 else None


def best_pair(A, B, W):
    """B (already turned) next to A: (hull gain in mm2 as hull(A)+hull(B)-hull(union), offset) of the best non-overlapping offset, or None."""
    a = A.buffer(0.05, join_style="mitre").simplify(1.5)
    b = B.simplify(1.5)
    if a.geom_type != "Polygon" or b.geom_type != "Polygon":
        return None
    a = np.array(shapely.segmentize(a, 60).exterior.coords)[:-1]
    b = np.array(b.exterior.coords)[:-1, :2]
    t = (a[:, None, :] - b[None, :, :]).reshape(-1, 2)
    y0 = np.minimum(A.bounds[1], B.bounds[1] + t[:, 1])
    y1 = np.maximum(A.bounds[3], B.bounds[3] + t[:, 1])
    t = t[y1 - y0 <= W - 2]
    if not len(t):
        return None
    hc = np.array(B.convex_hull.exterior.coords)[:-1]
    ha = np.array(A.convex_hull.exterior.coords)[:-1]
    pts = np.concatenate([np.repeat(ha[None], len(t), 0), hc[None] + t[:, None, :]], 1)
    h = shapely.area(
        shapely.convex_hull(shapely.multipoints(pts.reshape(-1, 2), indices=np.repeat(np.arange(len(t)), pts.shape[1])))
    )
    shapely.prepare(A)
    o = np.argsort(h)
    bc = np.array(B.exterior.coords)
    for s in range(0, min(len(o), 6000), 200):
        k = o[s : s + 200]
        ok = ~shapely.intersects(A, shapely.polygons(bc[None] + t[k][:, None, :]))
        if ok.any():
            i = k[np.argmax(ok)]
            return float(h[i]), tuple(map(float, t[i]))
    return None


def _union(A, B):
    for r in (1.0, 3.0):
        U = shapely.union_all([A, B]).buffer(r, join_style="mitre").buffer(-r, join_style="mitre")
        if U.geom_type == "Polygon":
            U = shapely.union_all([U, A, B])
            if U.geom_type == "Polygon":
                return [list(c) for c in Polygon(U.exterior).simplify(0.02).exterior.coords[:-1]]
    return None


def compute(o, seconds=20.0):
    """{(size, i, j, r): (gain, (u, v), union outline)} over pieces i <= j of one size (indices of o.by_size[size]); r = 0 or 180 turns j.
    gain = share of the two pieces' area saved in the hull. Stops after `seconds` with what it has."""
    end = time.time() + seconds
    out = {}
    for s in o.sizes:
        P = {i: g for i, p in enumerate(o.by_size[s]) if (g := _poly(p["vertices"])) is not None}
        if not P:
            continue
        top = max(g.area for g in P.values())
        I = sorted([i for i, g in P.items() if g.area >= BIG * top], key=lambda i: -P[i].area)[:MAX_PIECES]
        for x, i in enumerate(sorted(I)):
            for j in sorted(I)[x:]:
                for r in (0, 180):
                    if time.time() > end:
                        return out
                    try:
                        B = af.rotate(P[j], 180, origin=(0, 0)) if r else P[j]
                        z = best_pair(P[i], B, o.W)
                        if not z:
                            continue
                        g = (P[i].convex_hull.area + P[j].convex_hull.area - z[0]) / (P[i].area + P[j].area)
                        if g > FLOOR:
                            u = _union(P[i], af.translate(B, *z[1]))
                            if u:
                                out[(s, i, j, r)] = (g, z[1], u)
                    except Exception:
                        continue
    return out


def key(o):
    return hashlib.md5(json.dumps([o.W, o.order, o.pieces], sort_keys=True, default=str).encode()).hexdigest()


def table(o, seconds=20.0):
    """compute() cached by the content of the order (the same order is planned again for every set of limits and every mode)."""
    k = key(o)
    with _LOCK:
        hit = _CACHE.get(k)
    if hit is None:
        hit = compute(o, seconds)
        with _LOCK:
            _CACHE[k] = hit
            [_CACHE.pop(next(iter(_CACHE))) for _ in range(max(0, len(_CACHE) - 8))]
    return hit


def cluster(o, items, tab, rng, share, gmin):
    """Replace pairs of engine items by one union item each. Returns (items, back, pieces in pairs); back[k] = ("s", i) for item i kept, or
    ("c", i, j, r, (u, v)) for a union of items i and j, whose second piece is turned by r relative to the first and offset by (u, v)."""
    where = {id(p): (s, i) for s in o.sizes for i, p in enumerate(o.by_size[s])}
    left = [len(it.slots) for it in items]
    cand = []
    for a, A in enumerate(items):
        for b in range(a, len(items)):
            B = items[b]
            ka, kb = where.get(id(A.piece)), where.get(id(B.piece))
            if ka is None or kb is None or ka[0] != kb[0]:
                continue
            for r in (0, 180):
                z = tab.get((ka[0], ka[1], kb[1], r)) if ka[1] <= kb[1] else None
                if z is None or z[0] <= gmin:
                    continue
                ang = [d for d in A.angles if (d + r) % 360 in B.angles]
                if ang:
                    cand.append((z, a, b, r, ang))
    cand.sort(key=lambda c: -(c[0][0] - gmin) * rng.uniform(0.6, 1.0))
    used = {a for _, a, *_ in cand} | {b for _, _, b, *_ in cand}
    budget = share * sum(left[i] for i in used)
    new = []
    for (g, t, u), a, b, r, ang in cand:
        k = left[a] // 2 if a == b else min(left[a], left[b])
        k = min(k, int(budget // 2))
        if k < 1:
            continue
        new.append(
            (
                Item("", {"id": f"p{a}_{b}", "vertices": u, "quantity": k}, [float(d) for d in ang], [0] * k),
                (a, b, r, t),
            )
        )
        left[a] -= k
        left[b] -= k
        budget -= 2 * k
    its = [c for c, _ in new]
    back = [("c",) + m for _, m in new]
    for i, it in enumerate(items):
        if left[i]:
            its.append(Item(it.size, it.piece, it.angles, it.slots[: left[i]]))
            back.append(("s", i))
    return its, back, 2 * sum(len(c.slots) for c in its[: len(new)])


def open_up(placed, back):
    """The layout of the clustered items as a layout of the original items."""
    out = []
    for k, d, x, y in placed:
        m = back[int(k)]
        d = int(round(d)) % 360
        if m[0] == "s":
            out.append((m[1], float(d), x, y))
            continue
        _, i, j, r, (u, v) = m
        s = -1 if d == 180 else 1
        out += [(i, float(d), x, y), (j, float((d + r) % 360), x + s * u, y + s * v)]
    return out


class PairRun:
    """One fresh job through pairs: nest with union items, split, compress freely. Same interface as MarkerRun (run, stop, err). A step that
    fails gives the plain job for the time that is left, so the result is never worse off than without pairs."""

    def __init__(self, pl, n, fl, seconds, seed, tab, share, gmin, split):
        self.pl, self.n, self.fl, self.T, self.seed, self.tab, self.share, self.gmin, self.split = (
            pl,
            n,
            fl,
            seconds,
            seed,
            tab,
            share,
            gmin,
            split,
        )
        self.cur = None
        self.stopped = False
        self.err = ""
        self.used = 0
        self.lock = threading.Lock()

    def stage(self, items, seconds, explore, warm=None, on_improve=None):
        run = MarkerRun(self.pl.o, items, max(0.3, seconds), self.seed, 1, explore, warm)
        with self.lock:
            if self.stopped:
                return None
            self.cur = run
        res = run.run(on_improve)
        self.err = run.err or self.err
        return res

    def check(self, items, placed):
        pl = to_placements(items, placed)
        ov, out = max_overlap(pl, self.pl.o.W)
        return max(ov, out) <= 0.004

    def run(self, on_improve=None):
        """on_improve(run) as in MarkerRun; the layouts of the pair step are handed over with the pairs opened, in the original items."""
        t0 = time.time()
        items = self.pl.items(self.n, self.fl)
        try:
            its, back, used = cluster(self.pl.o, items, self.tab, random.Random(self.seed), self.share, self.gmin)
            self.used = used
            if used:
                opened = on_improve and (
                    lambda r: on_improve(SimpleNamespace(best=(r.best[0], open_up(r.best[1], back))))
                )
                a = self.stage(its, self.T * self.split, 0.6, None, opened)
                if a and not self.stopped:
                    first = open_up(a[1], back)
                    best = (a[0], first) if self.check(items, first) else None
                    warm = {"strip_width": a[0] + 0.3, "items": self.pl.shifted(_Col(self.n, self.fl, first))}
                    b = self.stage(items, self.T - (time.time() - t0), 0.2, warm, on_improve)
                    if b and (best is None or b[0] <= best[0]) and self.check(items, b[1]):
                        best = b
                    if best:
                        return best
        except Exception as e:
            self.err = "pair: " + repr(e)
        if self.stopped:
            return None
        self.used = 0
        return self.stage(items, self.T - (time.time() - t0), 0.5, None, on_improve)  # the plain job, for what is left

    def stop(self):
        with self.lock:
            self.stopped = True
            if self.cur:
                self.cur.stop()


class _Col:
    def __init__(self, n, flips, placed):
        self.n, self.flips, self.placed = n, flips, placed
