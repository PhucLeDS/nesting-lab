"""Independent validator for cutting-plan results (exam section 6).

Written from the exam text only; it shares no code with the solver.

Overlap definition ("penetration depth")
----------------------------------------
For two pieces A, B let I = A ∩ B (polygonal part only).  The penetration is

    depth(A, B) = max( max over p in S(I) of max(dist(p, ∂A), dist(p, ∂B)),
                       2 * r_max(I) )

where S(I) = vertices of I, midpoints of its edges and a representative
interior point, and r_max(I) is the radius of the largest disc inside I
(found by bisection on the morphological erosion of I; this equals "do the
pieces still intersect after both are eroded by r").  The first term catches
sharp tips (tiny area, deep), the second catches wedges / sloped long edges
whose deepest point sits at a corner of I.  Every point of I lies inside both pieces, so dist(p,∂B) is
how far p is inside B.  For a long flat edge overlapping by d the value is d
(not the area/length), for a sharp tip that pokes 0.5 mm into another piece it
is 0.5 even though the area is tiny.  Pieces that only touch give an empty or
degenerate I and depth 0.  No polygon erosion (buffer) is used, hence no
mitre/round artefacts; intersection of invalid (self-touching) input is done
after shapely.make_valid.  A pair is illegal when depth > 0.01 mm.

Vertex check
------------
For each rotation theta in {0, 180} the translation T is the per-coordinate
median of Q_i - Rot(theta) P_i (robust to a single bad vertex) and every
vertex must be within 0.01 mm (per coordinate) of T + Rot(theta) P_i.
Both rotations may be feasible (tiny/degenerate pieces); any feasible
orientation is accepted, and for per_set the sets only need a common one.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict

import numpy as np

from .sizes import SizeError, size_key, size_name, sort_sizes

try:
    import shapely
    from shapely.geometry import MultiPolygon, Polygon
    from shapely.strtree import STRtree
except Exception:  # pragma: no cover
    shapely = None

TOL = 0.01  # mm, exam section 6
EPS = 1e-9  # float slack
LENGTH_SLACK = 1e-6  # limits are checked strictly (see report)
MAX_ERRORS = 300
MODES = ("one_way", "per_set", "free")


class _Errs:
    def __init__(self):
        self.items = []
        self.truncated = False

    def add(self, code, message, marker_id=None, set_id=None, piece_index=None):
        if len(self.items) >= MAX_ERRORS:
            self.truncated = True
            return
        e = {"code": code, "message": message}
        if marker_id is not None:
            e["marker_id"] = marker_id
        if set_id is not None:
            e["set_id"] = set_id
        if piece_index is not None:
            e["piece_index"] = piece_index
        self.items.append(e)


def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _isint(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _hashable_id(v):
    return _isint(v) or isinstance(v, str)


def _names(inp):
    """size_key -> the name the input uses (the keys of `order` first, then the pieces). Files write one size in several ways ("M", "m", 41, "41"),
    so every size of the input and of the result is read through this, and sizes are compared by name afterwards."""
    names = {}
    try:
        src = list(inp["order"]) + [p["size"] for p in inp["pieces"]]
    except Exception:
        return names
    for x in src:
        try:
            names.setdefault(size_key(x), size_name(x))
        except SizeError:
            pass
    return names


def _sz(x, names):
    """The input's name for the size x (text or number); None when x cannot be a size name at all. A size the input does not have keeps its own name."""
    if isinstance(x, bool) or not isinstance(x, (str, int, float)):
        return None
    try:
        n = size_name(x)
    except SizeError:
        return None
    return names.get(size_key(n), n)


def _parse_vertices(v):
    """-> (np.ndarray (n,2) or None, problem string or None)"""
    if not isinstance(v, (list, tuple)) or len(v) < 3:
        return None, "vertices phải là danh sách ít nhất 3 đỉnh"
    out = []
    for pt in v:
        if not isinstance(pt, (list, tuple)) or len(pt) != 2 or not _isnum(pt[0]) or not _isnum(pt[1]):
            return None, "đỉnh phải là [x, y] với số hữu hạn"
        out.append((float(pt[0]), float(pt[1])))
    return np.asarray(out, dtype=float), None


# ----------------------------------------------------------------- input
def _parse_input(inp, errs, names):
    """-> (W, order, defs) or None. defs[size][piece_id] = (qty, [vertex arrays])"""
    if not isinstance(inp, dict):
        errs.add("bad_input", "Dữ liệu đầu vào không phải đối tượng JSON")
        return None
    W = inp.get("W")
    if not _isnum(W) or W <= 0:
        errs.add("bad_input", "Khổ vải W không hợp lệ")
        return None
    order = inp.get("order")
    ok = isinstance(order, dict)
    if ok:
        for k, v in order.items():
            if not _isint(v) or v < 0 or _sz(k, names) is None:
                ok = False
    if not ok:
        errs.add("bad_input", "order phải là {cỡ: số nguyên không âm}")
        return None
    pieces = inp.get("pieces")
    if not isinstance(pieces, list):
        errs.add("bad_input", "pieces phải là danh sách")
        return None
    defs = defaultdict(dict)
    for i, p in enumerate(pieces):
        if not isinstance(p, dict) or _sz(p.get("size"), names) is None or not _hashable_id(p.get("id")):
            errs.add("bad_input", f"Chi tiết rập #{i} sai định dạng")
            return None
        q = p.get("quantity", 1)
        arr, prob = _parse_vertices(p.get("vertices"))
        if not _isint(q) or q < 1 or arr is None:
            errs.add("bad_input", f"Chi tiết rập #{i} ({p.get('size')}/{p.get('id')}): quantity/vertices không hợp lệ")
            return None
        ent = defs[_sz(p["size"], names)].setdefault(p["id"], [0, []])
        ent[0] += q
        ent[1].append(arr)
    named = {}
    for s, n in order.items():
        s = _sz(s, names)
        if s in named:
            errs.add("bad_input", f"Cỡ {s} được ghi hai lần trong order")
            return None
        named[s] = n
        if n > 0 and s not in defs:
            errs.add("bad_input", f"Cỡ {s} có đơn hàng nhưng không có chi tiết rập")
            return None
    return float(W), named, defs


# -------------------------------------------------------------- geometry
def _devs(P, Q):
    """Deviation (max per-coordinate, from the median translation) for rot 0 and 180."""
    d0 = Q - P
    t0 = np.median(d0, axis=0)
    dev0 = float(np.max(np.abs(d0 - t0)))
    d1 = Q + P
    t1 = np.median(d1, axis=0)
    dev1 = float(np.max(np.abs(d1 - t1)))
    return dev0, dev1


def _dev_reflect(P, Q):
    best = math.inf
    for sx, sy in ((1.0, -1.0), (-1.0, 1.0)):
        R = P * np.array([sx, sy])
        d = Q - R
        best = min(best, float(np.max(np.abs(d - np.median(d, axis=0)))))
    return best


def _to_polygon(arr):
    try:
        g = Polygon(arr)
        if g.is_empty:
            return g
        if not g.is_valid:
            g = shapely.make_valid(g)
        return _polys_only(g)
    except Exception:
        return Polygon()


def _polys_only(g):
    if g is None or g.is_empty:
        return Polygon()
    parts = [p for p in shapely.get_parts(g) if p.geom_type == "Polygon" and not p.is_empty]
    # get_parts is one level; handle nested collections
    if not parts:
        for sub in shapely.get_parts(g):
            if sub.geom_type in ("GeometryCollection", "MultiPolygon"):
                parts += [p for p in shapely.get_parts(sub) if p.geom_type == "Polygon" and not p.is_empty]
    if not parts:
        return Polygon()
    return parts[0] if len(parts) == 1 else MultiPolygon(parts)


def _sample_points(geom):
    pts = []
    for poly in shapely.get_parts(geom):
        if poly.geom_type != "Polygon" or poly.is_empty:
            continue
        rings = [np.asarray(poly.exterior.coords)] + [np.asarray(r.coords) for r in poly.interiors]
        for r in rings:
            pts.append(r)
            pts.append((r[:-1] + r[1:]) / 2.0)
        rp = poly.representative_point()
        pts.append(np.array([[rp.x, rp.y]]))
    if not pts:
        return np.zeros((0, 2))
    return np.vstack(pts)


def _depth(ga, gb, inter):
    pts = _sample_points(inter)
    if len(pts) == 0:
        return 0.0
    P = shapely.points(pts)
    da = shapely.distance(P, shapely.boundary(ga))
    db = shapely.distance(P, shapely.boundary(gb))
    d = float(np.max(np.maximum(da, db)))
    if d > 5.0:
        return d
    return max(d, 2.0 * _inscribed_radius(inter, d))


def _inscribed_radius(inter, hint):
    """Radius of the largest disc inside `inter`, by bisection on erosion (round joins).

    Only used for the (rare) pieces that actually overlap, so cost is irrelevant.
    """
    minx, miny, maxx, maxy = inter.bounds
    hi = 0.5 * min(maxx - minx, maxy - miny)
    if hi <= 0:
        return 0.0
    lo = 0.0
    for _ in range(40):
        if hi - lo < 1e-4 * max(hi, 1e-6) or hi - lo < 1e-7:
            break
        mid = 0.5 * (lo + hi)
        try:
            empty = shapely.buffer(inter, -mid, quad_segs=16).is_empty
        except Exception:
            return hi  # be conservative
        if empty:
            hi = mid
        else:
            lo = mid
    return lo


def _marker_overlaps(geoms):
    """geoms: list of polygons. -> list of (i, j, depth, ok_flag)."""
    n = len(geoms)
    if n < 2:
        return []
    arr = np.empty(n, dtype=object)
    for k, g in enumerate(geoms):
        arr[k] = g
    tree = STRtree(arr)
    qi, qj = tree.query(arr, predicate="intersects")
    m = qi < qj
    qi, qj = qi[m], qj[m]
    if len(qi) == 0:
        return []
    try:
        inters = shapely.intersection(arr[qi], arr[qj])
    except Exception:
        inters = np.empty(len(qi), dtype=object)
        for k in range(len(qi)):
            try:
                inters[k] = shapely.intersection(arr[qi[k]], arr[qj[k]])
            except Exception:
                try:
                    inters[k] = shapely.intersection(shapely.buffer(arr[qi[k]], 0), shapely.buffer(arr[qj[k]], 0))
                except Exception:
                    inters[k] = None
    out = []
    for k in range(len(qi)):
        i, j = int(qi[k]), int(qj[k])
        inter = inters[k]
        if inter is None:
            out.append((i, j, math.inf, False))
            continue
        try:
            inter = _polys_only(inter)
            if inter.is_empty or inter.area <= 1e-12:
                continue
            out.append((i, j, _depth(arr[i], arr[j], inter), True))
        except Exception:
            out.append((i, j, math.inf, False))
    return out


# ------------------------------------------------------------------ main
def validate(input, result, mode, limits=None, piece_rot=None):  # noqa: A002
    errs = _Errs()
    out = {"ok": False, "errors": errs.items, "max_overlap_mm": 0.0, "max_outside_mm": 0.0}
    try:
        _validate(input, result, mode, limits, piece_rot, errs, out)
    except Exception as e:  # never throw
        errs.add("internal_error", f"Lỗi nội bộ khi kiểm tra: {type(e).__name__}: {e}")
    if errs.truncated:
        errs.items.append({"code": "too_many_errors", "message": f"Còn nhiều lỗi khác (đã cắt ở {MAX_ERRORS})"})
    out["ok"] = len(errs.items) == 0
    for k in ("max_overlap_mm", "max_outside_mm"):
        v = out[k]
        out[k] = (
            float(v) if isinstance(v, (int, float)) and math.isfinite(v) else (float("inf") if v == math.inf else 0.0)
        )
    return out


def _validate(inp, res, mode, limits, piece_rot, errs, out):
    if mode not in MODES:
        errs.add("bad_mode", f"Chế độ không hợp lệ: {mode!r}")
        return
    if shapely is None:
        errs.add("internal_error", "Thiếu thư viện shapely")
        return
    names = _names(inp)
    parsed = _parse_input(inp, errs, names)
    # limits
    lim = {"max_layers": None, "max_sets": None, "max_length": None}
    if limits is not None:
        if not isinstance(limits, dict):
            errs.add("bad_limits", "limits phải là đối tượng")
        else:
            for k in lim:
                v = limits.get(k)
                if v is None:
                    continue
                if not _isnum(v) or v < 0:
                    errs.add("bad_limits", f"Giới hạn {k} không hợp lệ: {v!r}")
                else:
                    lim[k] = v
    # piece_rot
    prot = {}
    if piece_rot:
        if not isinstance(piece_rot, (list, tuple)):
            errs.add("bad_piece_rot", "piece_rot phải là danh sách")
        else:
            for e in piece_rot:
                if (
                    not isinstance(e, dict)
                    or _sz(e.get("size"), names) is None
                    or not _hashable_id(e.get("id"))
                    or e.get("angle") not in (0, 180)
                    or isinstance(e.get("angle"), bool)
                ):
                    errs.add("bad_piece_rot", f"Mục piece_rot không hợp lệ: {e!r}")
                else:
                    prot[(_sz(e["size"], names), e["id"])] = int(e["angle"])

    # ---- schema of result
    if (
        not isinstance(res, dict)
        or not isinstance(res.get("markers"), list)
        or not isinstance(res.get("placements"), list)
    ):
        errs.add("bad_schema", "Kết quả phải có markers (danh sách) và placements (danh sách)")
        return
    markers = {}
    for k, m in enumerate(res["markers"]):
        if not isinstance(m, dict) or not _isint(m.get("marker_id")):
            errs.add("bad_schema", f"markers[{k}] thiếu marker_id nguyên")
            continue
        mid = m["marker_id"]
        if mid in markers:
            errs.add("duplicate_marker", f"marker_id {mid} bị trùng", marker_id=mid)
            continue
        sp = m.get("spreads")
        if not isinstance(sp, list) or not sp or any((not _isint(x) or x < 1) for x in sp):
            errs.add("bad_spreads", f"Sơ đồ {mid}: spreads phải là danh sách số nguyên dương không rỗng", marker_id=mid)
            sp = None
        markers[mid] = {"spreads": sp, "pl": []}

    pls = res["placements"]
    recs = []  # valid-schema placements
    for idx, p in enumerate(pls):
        if (
            not isinstance(p, dict)
            or not _isint(p.get("marker_id"))
            or not _hashable_id(p.get("set_id"))
            or _sz(p.get("size"), names) is None
            or not _hashable_id(p.get("piece_id"))
        ):
            errs.add(
                "bad_schema", f"placements[{idx}] thiếu/sai marker_id, set_id, size hoặc piece_id", piece_index=idx
            )
            continue
        arr, prob = _parse_vertices(p.get("vertices"))
        if arr is None:
            errs.add(
                "bad_schema",
                f"placements[{idx}]: {prob}",
                marker_id=p["marker_id"],
                set_id=p["set_id"],
                piece_index=idx,
            )
            continue
        if p["marker_id"] not in markers:
            errs.add(
                "unknown_marker",
                f"Chi tiết tham chiếu sơ đồ {p['marker_id']} không tồn tại",
                marker_id=p["marker_id"],
                set_id=p["set_id"],
                piece_index=idx,
            )
            continue
        r = {
            "idx": idx,
            "mid": p["marker_id"],
            "sid": p["set_id"],
            "size": _sz(p["size"], names),
            "pid": p["piece_id"],
            "V": arr,
        }
        recs.append(r)
        markers[r["mid"]]["pl"].append(r)

    for mid, m in markers.items():
        if not m["pl"]:
            errs.add("empty_marker", f"Sơ đồ {mid} không có chi tiết nào", marker_id=mid)

    if parsed is None:
        return
    W, order, defs = parsed

    # ---- piece identity, shape, orientation
    for r in recs:
        r["rots"] = None
        d = defs.get(r["size"])
        if d is None:
            errs.add(
                "unknown_size",
                f"Cỡ {r['size']!r} không có trong dữ liệu rập",
                marker_id=r["mid"],
                set_id=r["sid"],
                piece_index=r["idx"],
            )
            continue
        ent = d.get(r["pid"])
        if ent is None:
            errs.add(
                "unknown_piece",
                f"Chi tiết {r['pid']!r} không có ở cỡ {r['size']}",
                marker_id=r["mid"],
                set_id=r["sid"],
                piece_index=r["idx"],
            )
            continue
        r["known"] = True
        cands = [P for P in ent[1] if len(P) == len(r["V"])]
        if not cands:
            errs.add(
                "bad_vertex_count",
                f"Số đỉnh {len(r['V'])} khác dữ liệu rập ({sorted({len(P) for P in ent[1]})})",
                marker_id=r["mid"],
                set_id=r["sid"],
                piece_index=r["idx"],
            )
            continue
        rots = set()
        best = math.inf
        refl = math.inf
        for P in cands:
            d0, d1 = _devs(P, r["V"])
            best = min(best, d0, d1)
            if d0 <= TOL + EPS:
                rots.add(0)
            if d1 <= TOL + EPS:
                rots.add(180)
            refl = min(refl, _dev_reflect(P, r["V"]))
        if not rots:
            if refl <= TOL + EPS:
                errs.add(
                    "reflected",
                    "Chi tiết bị lật (đối xứng gương), không được phép",
                    marker_id=r["mid"],
                    set_id=r["sid"],
                    piece_index=r["idx"],
                )
            else:
                errs.add(
                    "bad_shape",
                    f"Hình dạng/thứ tự đỉnh không khớp rập ở góc 0° hoặc 180° (sai lệch nhỏ nhất {best:.4g} mm > {TOL})",
                    marker_id=r["mid"],
                    set_id=r["sid"],
                    piece_index=r["idx"],
                )
            continue
        r["rots"] = rots
        # mode rules
        if mode == "one_way":
            if 0 not in rots:
                errs.add(
                    "orientation",
                    "Chế độ 'tất cả 1 chiều': chi tiết phải ở góc 0°",
                    marker_id=r["mid"],
                    set_id=r["sid"],
                    piece_index=r["idx"],
                )
        elif mode == "free":
            want = prot.get((r["size"], r["pid"]))
            if want is not None and want not in rots:
                errs.add(
                    "piece_rot",
                    f"Chi tiết bị người dùng cố định góc {want}° nhưng đặt ở góc khác",
                    marker_id=r["mid"],
                    set_id=r["sid"],
                    piece_index=r["idx"],
                )

    # ---- per_set orientation consistency
    if mode == "per_set":
        groups = defaultdict(list)
        for r in recs:
            if r["rots"]:
                groups[(r["mid"], r["sid"])].append(r)
        for (mid, sid), g in groups.items():
            common = set.intersection(*[x["rots"] for x in g])
            if not common:
                errs.add(
                    "orientation",
                    "Chế độ 'mỗi bộ 1 chiều': các chi tiết trong cùng một bộ không cùng góc",
                    marker_id=mid,
                    set_id=sid,
                )

    # ---- inside cloth, length
    marker_len = {}
    for mid, m in markers.items():
        mx = 0.0
        for r in m["pl"]:
            V = r["V"]
            x0, x1 = float(V[:, 0].min()), float(V[:, 0].max())
            y0, y1 = float(V[:, 1].min()), float(V[:, 1].max())
            out_d = max(0.0, -x0, -y0, y1 - W)
            out["max_outside_mm"] = max(out["max_outside_mm"], out_d)
            if out_d > TOL + EPS:
                errs.add(
                    "outside",
                    f"Chi tiết nằm ngoài vải {out_d:.4g} mm (cho phép {TOL})",
                    marker_id=mid,
                    set_id=r["sid"],
                    piece_index=r["idx"],
                )
            mx = max(mx, x1)
        marker_len[mid] = mx
        if lim["max_length"] is not None and mx > lim["max_length"] + LENGTH_SLACK:
            errs.add(
                "limit_length", f"Sơ đồ {mid} dài {mx:.4f} mm vượt chiều dài bàn cắt {lim['max_length']}", marker_id=mid
            )
        if lim["max_layers"] is not None and m["spreads"]:
            for x in m["spreads"]:
                if x > lim["max_layers"]:
                    errs.add(
                        "limit_layers",
                        f"Sơ đồ {mid}: bàn trải {x} lớp vượt số lớp tối đa {lim['max_layers']}",
                        marker_id=mid,
                    )
                    break

    # ---- sets: one size, completeness, counts
    produced = Counter()
    for mid, m in markers.items():
        sets = defaultdict(list)
        for r in m["pl"]:
            sets[r["sid"]].append(r)
        if lim["max_sets"] is not None and len(sets) > lim["max_sets"]:
            errs.add("limit_sets", f"Sơ đồ {mid} có {len(sets)} bộ vượt số bộ tối đa {lim['max_sets']}", marker_id=mid)
        for sid, g in sets.items():
            sizes = {r["size"] for r in g}
            if len(sizes) != 1:
                errs.add("mixed_size_set", f"Bộ {sid} chứa nhiều cỡ: {sorted(sizes)}", marker_id=mid, set_id=sid)
                continue
            size = next(iter(sizes))
            d = defs.get(size)
            if d is None:
                continue  # unknown_size already reported
            cnt = Counter(r["pid"] for r in g)
            complete = True
            for pid, (q, _) in d.items():
                if cnt.get(pid, 0) != q:
                    complete = False
                    errs.add(
                        "incomplete_set",
                        f"Bộ {sid} cỡ {size}: chi tiết {pid} có {cnt.get(pid, 0)}/{q}",
                        marker_id=mid,
                        set_id=sid,
                    )
            extra = [p for p in cnt if p not in d]
            if extra:
                complete = False  # unknown_piece already reported
            if complete and m["spreads"]:
                produced[size] += sum(m["spreads"])
    for s in set(order) | set(produced):
        want = order.get(s, 0)
        got = produced.get(s, 0)
        if got != want:
            errs.add("order_mismatch", f"Cỡ {s}: cắt được {got}, đơn hàng {want}")
    out["produced"] = {s: produced.get(s, 0) for s in sort_sizes(set(order) | set(produced))}
    out["marker_length_mm"] = {str(k): v for k, v in marker_len.items()}

    # ---- overlaps
    worst = 0.0
    for mid, m in markers.items():
        pl = m["pl"]
        if len(pl) < 2:
            continue
        geoms = [_to_polygon(r["V"]) for r in pl]
        for i, j, dep, okf in _marker_overlaps(geoms):
            if not okf:
                errs.add(
                    "overlap_check_failed",
                    "Không kiểm tra được chồng lấn của một cặp chi tiết (coi là vi phạm)",
                    marker_id=mid,
                    piece_index=pl[i]["idx"],
                )
                worst = math.inf
                continue
            worst = max(worst, dep)
            if dep > TOL + EPS:
                errs.add(
                    "overlap",
                    f"Chi tiết #{pl[i]['idx']} (bộ {pl[i]['sid']}) và #{pl[j]['idx']} (bộ {pl[j]['sid']}) "
                    f"chồng lên nhau {dep:.4g} mm (cho phép {TOL})",
                    marker_id=mid,
                    set_id=pl[i]["sid"],
                    piece_index=pl[i]["idx"],
                )
    out["max_overlap_mm"] = worst


# ------------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="python -m server.validate", description="Validate a cutting-plan result (exam section 6)"
    )
    ap.add_argument("input")
    ap.add_argument("result")
    ap.add_argument("--mode", default="free", choices=MODES)
    ap.add_argument("--max-layers", type=int, default=None)
    ap.add_argument("--max-sets", type=int, default=None)
    ap.add_argument("--max-length", type=float, default=None)
    a = ap.parse_args(argv)
    try:
        with open(a.input, encoding="utf-8-sig") as f:
            inp = json.load(f)
        with open(a.result, encoding="utf-8-sig") as f:
            res = json.load(f)
    except Exception as e:
        print(
            json.dumps(
                {
                    "ok": False,
                    "errors": [{"code": "bad_file", "message": f"Không đọc được file: {e}"}],
                    "max_overlap_mm": 0.0,
                    "max_outside_mm": 0.0,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1
    v = validate(inp, res, a.mode, {"max_layers": a.max_layers, "max_sets": a.max_sets, "max_length": a.max_length})
    print(json.dumps(v, ensure_ascii=False, indent=2))
    return 0 if v["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
