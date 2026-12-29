"""Final shortening of finished markers by sequential linear programming (issue #51).

The engine moves one piece at a time on slightly simplified outlines; here every piece of a marker moves at once on the exact
outlines. Non-overlap is linearised around the current layout (each vertex against the nearest boundary point of its neighbours)
inside a trust region, and a step is taken only after an exact check. Pieces are translated, never turned, so all three
direction modes stay valid, and a marker never gets longer.

`items` / `placed` are in the engine frame (core.build_items, MarkerRun.best): placed = [(item, deg, tx, ty)].
"""

from __future__ import annotations
import time
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import shapely
from shapely.geometry import Polygon
from scipy.optimize import linprog
from scipy.sparse import coo_matrix
from .core import outline, rot

SAFE = 0.004  # accepted overlap depth (mm); planner.accept allows 0.006, the exam 0.01


def _polys(items, placed):
    out = []
    for i, deg, tx, ty in placed:
        v = rot(
            outline(items[int(i)].piece["vertices"]), int(round(deg)) % 360
        )  # one simple polygon, also for outlines that touch or cross themselves
        out.append(Polygon([(x + tx, y + ty) for x, y in v]))
    return out


def _check(polys, W):
    """(max overlap depth, outside) in mm; same measure as core.max_overlap."""
    from shapely import STRtree

    t = STRtree(polys)
    worst = 0.0
    a, b = t.query(polys, predicate="intersects")
    for i, j in zip(a, b):
        if i < j:
            x = polys[i].intersection(polys[j])
            if x.area > 0:
                worst = max(worst, 2 * x.area / max(x.length, 1e-9))
                pts = shapely.points(
                    shapely.get_coordinates(x)
                )  # sharp tips: depth of the overlap's corners inside either piece
                worst = max(
                    worst,
                    float(
                        np.max(
                            np.maximum(
                                shapely.distance(pts, polys[i].exterior), shapely.distance(pts, polys[j].exterior)
                            )
                        )
                    ),
                )
    out = max(max(max(-p.bounds[1], p.bounds[3] - W) for p in polys), 0.0)
    return worst, out


def _length(polys):
    return max(p.bounds[2] for p in polys) - min(p.bounds[0] for p in polys)


def _constraints(polys, thr, maxv=8):
    """Rows (p, q, mx, my, d): m.(delta_p - delta_q) >= -d, m = unit vector from the nearest boundary point of q to a vertex of p
    that is within thr of q (d = that distance); rows for both directions of every neighbouring pair. Vectorised."""
    tree = shapely.STRtree(polys)
    a, b = tree.query(polys, predicate="dwithin", distance=thr)
    m = a < b
    a, b = a[m], b[m]
    if not len(a):
        return []
    PA = np.array(polys, dtype=object)
    pp = np.concatenate([a, b])
    qq = np.concatenate([b, a])
    xy = [np.asarray(polys[i].exterior.coords)[:-1] for i in range(len(polys))]
    cnt = np.array([len(x) for x in xy])[pp]
    rep = np.repeat(np.arange(len(pp)), cnt)
    pts = shapely.points(np.concatenate([xy[i] for i in pp]))
    qg = PA[qq[rep]]
    d = shapely.distance(pts, qg)
    keep = d < thr
    # keep the maxv nearest vertices per (p, q) task
    idx = np.where(keep)[0]
    idx = idx[np.lexsort((d[idx], rep[idx]))]
    r = rep[idx]
    first = np.r_[0, np.where(np.diff(r) != 0)[0] + 1]
    rank = np.arange(len(r)) - np.repeat(first, np.diff(np.r_[first, len(r)]))
    idx = idx[rank < maxv]
    ln = shapely.shortest_line(pts[idx], qg[idx])
    c = shapely.get_coordinates(ln).reshape(-1, 2, 2)
    v = c[:, 0] - c[:, 1]
    n = np.hypot(v[:, 0], v[:, 1])
    rows = []
    for k, i in enumerate(idx):
        P_, Q_ = pp[rep[i]], qq[rep[i]]
        if n[k] < 1e-7:  # on / in the boundary: use the nearest edge normal of q
            ec = np.asarray(polys[Q_].exterior.coords)
            e = ec[1:] - ec[:-1]
            mid = (ec[1:] + ec[:-1]) / 2
            kk = int(np.argmin(np.hypot(*(mid - c[k, 0]).T)))
            nv = np.array([e[kk][1], -e[kk][0]])
            nv /= max(np.hypot(*nv), 1e-12)
            if not polys[Q_].exterior.is_ccw:
                nv = -nv
            rows.append((P_, Q_, nv[0], nv[1], 0.0))
        else:
            rows.append((P_, Q_, v[k, 0] / n[k], v[k, 1] / n[k], float(n[k])))
    return rows


def slp(items, placed, W, seconds=20.0, tr=3.0, tol=SAFE, log=None, min_gain=5e-5):
    """Sequential LP. Returns (placed', length) with length <= input length."""
    t0 = time.time()
    P = [list(p) for p in placed]
    polys = _polys(items, placed)
    N = len(polys)
    best_len = _length(polys)
    hist = [best_len]
    tr0 = tr
    stall = 0
    slowest = 0.0
    t1 = t0
    while (
        time.time() - t0 + slowest < seconds
    ):  # no round that would end after the deadline (very detailed outlines: seconds per round)
        thr = 3.0 * tr + 1.0
        rows = _constraints(polys, thr)
        B = np.array([p.bounds for p in polys])
        xmin = B[:, 0].min()
        nv = 2 * N + 1
        ri, ci, vv, rhs = [], [], [], []
        r = 0
        for p, q, mx, my, d in rows:  # m.(dp - dq) >= -d   ->  -m.dp + m.dq <= d
            ri += [r] * 4
            ci += [2 * p, 2 * p + 1, 2 * q, 2 * q + 1]
            vv += [-mx, -my, mx, my]
            rhs.append(d - 1e-4)
            r += 1
        for k in range(N):  # dx_k - L <= -maxx_k ; right edge as variable L (relative to xmin)
            ri += [r, r]
            ci += [2 * k, 2 * N]
            vv += [1.0, -1.0]
            rhs.append(-(B[k, 2] - xmin))
            r += 1
        A = coo_matrix((vv, (ri, ci)), shape=(r, nv)).tocsr()
        lo = np.empty(nv)
        hi = np.empty(nv)
        for k in range(N):
            lo[2 * k], hi[2 * k] = max(-tr, -(B[k, 0] - xmin)), tr
            lo[2 * k + 1] = max(-tr, -B[k, 1])
            hi[2 * k + 1] = min(tr, W - B[k, 3])
            if lo[2 * k + 1] > hi[2 * k + 1]:
                lo[2 * k + 1] = hi[2 * k + 1] = 0.0  # a piece as high as the cloth stays at its height
        lo[2 * N] = 0
        hi[2 * N] = best_len + 1
        c = np.zeros(nv)
        c[2 * N] = 1
        res = linprog(c, A_ub=A, b_ub=np.array(rhs), bounds=list(zip(lo, hi)), method="highs")
        if res.status != 0:
            tr *= 0.5
        else:
            dl = res.x[: 2 * N]
            ok = False
            for lam in (1.0, 0.5, 0.25, 0.1):
                np_ = [shapely.affinity.translate(p, lam * dl[2 * k], lam * dl[2 * k + 1]) for k, p in enumerate(polys)]
                L = _length(np_)
                if L < best_len - 1e-4 and max(_check(np_, W)) <= tol:
                    polys = np_
                    for k in range(N):
                        P[k][2] += lam * dl[2 * k]
                        P[k][3] += lam * dl[2 * k + 1]
                    best_len = L
                    ok = True
                    break
            hist.append(best_len)
            stall = (stall + 1 if hist[-2] - hist[-1] < min_gain * hist[-2] else 0) if ok else stall
            if stall >= 2:
                break
            if log:
                log(
                    f"  slp len {best_len:.3f} lp {res.x[2 * N]:.3f} lam {lam if ok else 0} tr {tr:.2f} rows {len(rows)}"
                )
            tr = min(tr0 * 4, tr * 1.5) if ok else tr * 0.5
        now = time.time()
        slowest = max(slowest, now - t1)
        t1 = now
        if tr < 0.02:
            break
    return [tuple(p) for p in P], best_len, hist


def polish_columns(planner, mixes, seconds):
    """slp() on the given markers of a finished Planner, in parallel. planner.accept() takes a layout only if it is shorter and valid.
    Returns how many markers got shorter."""
    usable = planner.usable()
    mixes = [n for n in mixes if n in usable]
    if not mixes or seconds < 0.5:
        return 0

    def one(n):
        c = usable[n]
        try:
            return planner.accept(n, c.flips, slp(planner.items(n, c.flips), c.placed, planner.o.W, seconds)[0])
        except Exception as e:
            planner.last_err = f"polish {e!r}"
            return False  # the engine's layout stays

    with ThreadPoolExecutor(min(len(mixes), planner.procs)) as pool:
        return sum(pool.map(one, mixes))
