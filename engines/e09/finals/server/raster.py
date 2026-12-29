"""A marker seen as pixels: where is the wasted fabric, and how much of it lies in wide gaps (issue #94).

The pieces of one marker are rasterised on a grid of about `res` mm over the fabric rectangle [0, L] x [0, W]; a Euclidean
distance transform of the free cells then tells, for every free point, how far the nearest piece or fabric edge is.
Two definitions that matter:
  * the outside of the fabric rectangle counts as occupied (also beyond x = L), so a strip between a piece and the selvedge is
    as narrow as it looks, and a free cell at the border is not "infinitely roomy";
  * L is the marker length (max x of the pieces), so the ragged free area at the right end is paid fabric: it counts as free,
    and as wide wherever the disc fits.
Arrays are indexed [row j, column i]; the centre of a cell is ((i + .5) * rx, (j + .5) * ry). The cell size (rx, ry) is `res`
adjusted so that the grid tiles the rectangle exactly (areas add up to L * W).
"""

from __future__ import annotations
import numpy as np
from scipy import ndimage


def rasterise(polys, W, L, res=4.0):
    """(occupied [ny, nx] bool, (rx, ry)). A cell is occupied when its centre is inside a piece (non-zero winding), so the
    occupied area is unbiased. Scan-line: only the crossings of each edge with the rows it spans are computed (a piece costs
    its own height in rows, never the whole grid), then one cumulative sum along x."""
    nx, ny = max(1, int(round(L / res))), max(1, int(round(W / res)))
    rx, ry = L / nx, W / ny
    P = [np.asarray(v, float) for v in polys if len(v) >= 3]
    if not P:
        return np.zeros((ny, nx), bool), (rx, ry)
    a = np.concatenate(P)
    b = np.concatenate([np.roll(p, -1, axis=0) for p in P])
    u1, u2 = a[:, 0] / rx, b[:, 0] / rx
    v1, v2 = a[:, 1] / ry - 0.5, b[:, 1] / ry - 0.5  # row centres at integers
    j0 = np.clip(np.ceil(np.minimum(v1, v2)), 0, ny).astype(np.int64)
    j1 = np.clip(np.ceil(np.maximum(v1, v2)), 0, ny).astype(np.int64)
    cnt = np.maximum(j1 - j0, 0)
    tot = int(cnt.sum())
    if not tot:
        return np.zeros((ny, nx), bool), (rx, ry)
    e = np.repeat(np.arange(len(cnt)), cnt)
    j = j0[e] + np.arange(tot) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    u = u1[e] + (j - v1[e]) / (v2[e] - v1[e]) * (u2[e] - u1[e])
    k = np.clip(np.ceil(u - 0.5), 0, nx).astype(np.int64)  # first cell centre to the right
    d = np.bincount(j * (nx + 1) + k, weights=np.where(v2[e] > v1[e], 1.0, -1.0), minlength=ny * (nx + 1)).reshape(
        ny, nx + 1
    )
    return np.rint(np.cumsum(d, axis=1)[:, :nx]) != 0, (rx, ry)


def gap_map(polys, W, L, res=4.0):
    """(occupied, dist, (rx, ry)): dist[j, i] = clearance in mm of a free cell centre to the nearest piece or fabric edge
    (0 in occupied cells). The transform measures centre to centre; half a cell is subtracted, which is exact against the fabric
    edge and against axis-parallel piece edges on the grid, and right on average elsewhere (error up to about res / 2)."""
    occ, (rx, ry) = rasterise(polys, W, L, res)
    d = ndimage.distance_transform_edt(~np.pad(occ, 1, constant_values=True), sampling=(ry, rx))[1:-1, 1:-1]
    return occ, np.maximum(d - 0.25 * (rx + ry), 0.0), (rx, ry)


def wide_mask(occ, dist, cell, wide=20.0):
    """Free cells covered by some disc of diameter `wide` that lies in free space (morphological opening of the free space).
    A disc centre is accepted a quarter of a cell early; without it the test sits on the few values a grid distance can take and
    the answer depends on the direction of the gap. Measured on straight slits at 0-45 degrees: a slit starts to count as wide at
    about 20.5 mm with res 1-2, and at about 18 mm with res 4 (the same at every angle). Use res 2 for reports; res 4 is the fast
    setting for comparing markers with each other."""
    core = dist >= wide / 2 - 0.125 * (cell[0] + cell[1])
    if not core.any():
        return np.zeros_like(occ)
    return ~occ & (ndimage.distance_transform_edt(~core, sampling=(cell[1], cell[0])) <= wide / 2 + 1e-9)


def gap_stats(polys, W, L=None, res=4.0, wide=20.0, top=5, full=False):
    """Waste of one marker. polys: lists of [x, y] in mm (exam frame); L defaults to the largest x.
    Returns free_area, wide_area (mm2), wide_share = wide / free, wide_fabric = wide / (L * W), occupied_area, n_holes and
    `holes`: the `top` largest connected parts of the wide region, each {area, centroid (x, y), bbox (x0, y0, x1, y1), radius =
    largest inscribed radius}. full=True adds the arrays occ, dist, labels (hole number, 1 = largest, 0 = none) and cell."""
    if L is None:
        L = max(float(np.asarray(v, float)[:, 0].max()) for v in polys)
    occ, dist, (rx, ry) = gap_map(polys, W, L, res)
    cell = rx * ry
    wm = wide_mask(occ, dist, (rx, ry), wide)
    free = float((~occ).sum()) * cell
    wa = float(wm.sum()) * cell
    lab, m = ndimage.label(wm)
    holes = []
    order = []
    if m:
        cnt = np.bincount(lab.ravel(), minlength=m + 1)[1:]
        order = np.argsort(-cnt, kind="stable")
        box = ndimage.find_objects(lab)
        for h in order[:top]:
            sj, si = box[h]
            jj, ii = np.nonzero(lab[sj, si] == h + 1)
            holes.append(
                {
                    "area": float(cnt[h]) * cell,
                    "centroid": ((si.start + ii.mean() + 0.5) * rx, (sj.start + jj.mean() + 0.5) * ry),
                    "bbox": (si.start * rx, sj.start * ry, si.stop * rx, sj.stop * ry),
                    "radius": float(dist[sj, si][jj, ii].max()),
                }
            )
    out = {
        "L": float(L),
        "W": float(W),
        "free_area": free,
        "wide_area": wa,
        "wide_share": wa / free if free else 0.0,
        "wide_fabric": wa / (L * W),
        "occupied_area": float(occ.sum()) * cell,
        "n_holes": int(m),
        "holes": holes,
    }
    if full:
        rank = np.zeros(m + 1, np.int32)
        rank[np.asarray(order, int) + 1] = np.arange(1, m + 1)
        out.update(occ=occ, dist=dist, labels=rank[lab], cell=(rx, ry))
    return out


def cont_scale(w, ws, k, lo=0.3, hi=3.0):
    """Factor on the expected gain of compressing a marker further: above 1 when it has more wide-gap waste (w = wide_fabric)
    than the other usable markers (ws), below 1 when it has less. k = 0 (CFG gap_cont, the default) gives exactly 1."""
    ws = [v for v in ws if v == v]
    if not k or not ws or w != w:
        return 1.0
    m = sum(ws) / len(ws)
    return float(min(hi, max(lo, 1 + k * (w - m) / max(m, 1e-4))))
