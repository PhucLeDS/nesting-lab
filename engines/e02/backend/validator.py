"""Strict Final Round Validator & 8-Metrics Engine (IT Hackathon 2026).

Single source of truth implementing all validation rules, geometry tolerances
(eps = 0.01 mm), 3 direction modes, set completeness, exact order matching,
optional user constraint enforcement, and all 8 official metrics.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any

import numpy as np
from shapely import STRtree
from shapely.geometry import Point, Polygon

EPS = 0.01  # mm (official Final Round tolerance)
VALID_DIRECTION_MODES = ("all_one_way", "per_set_one_way", "free_180")
DIRECTION_LABELS_VI = {
    "all_one_way": "Tất cả 1 chiều",
    "per_set_one_way": "Mỗi bộ 1 chiều",
    "free_180": "Tự do (xoay 180°)",
}
SIZE_ORDER = ("XXS", "XS", "S", "M", "L", "XL", "XXL", "2XL", "3XL", "4XL", "5XL")
_SIZE_RANK = {s: i for i, s in enumerate(SIZE_ORDER)}


def _natural_key(s: str) -> tuple[tuple[int, Any], ...]:
    return tuple(
        (0, int(p)) if p.isdigit() else (1, p.lower())
        for p in re.split(r"(\d+)", str(s))
        if p
    )


def sort_sizes(sizes: list[str] | set[str]) -> list[str]:
    def _key(s: str) -> tuple[int, int, tuple[tuple[int, Any], ...], str]:
        up = str(s).strip().upper()
        if up in _SIZE_RANK:
            return (0, _SIZE_RANK[up], (), str(s))
        return (1, 999, _natural_key(str(s)), str(s))

    return sorted((str(x) for x in sizes), key=_key)


def polygon_area_mm2(verts: list[list[float]] | np.ndarray) -> float:
    arr = np.asarray(verts, dtype=np.float64)
    if arr.ndim != 2 or len(arr) < 3:
        return 0.0
    x = arr[:, 0]
    y = arr[:, 1]
    return float(0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def validate_input_schema(inp: Any) -> list[str]:
    """Validate Final Round Input JSON schema."""
    errs: list[str] = []
    if not isinstance(inp, dict):
        return ["File đầu vào phải là JSON object."]

    for key in ("W", "order", "pieces"):
        if key not in inp:
            errs.append(f"Thiếu trường bắt buộc '{key}'.")
    if errs:
        return errs

    try:
        W = float(inp["W"])
        if not (math.isfinite(W) and W > 0):
            errs.append("Khổ vải W phải là số dương hữu hạn.")
    except (TypeError, ValueError):
        errs.append("Khổ vải W phải là số.")

    order = inp.get("order")
    if not isinstance(order, dict) or len(order) == 0:
        errs.append("Trường 'order' phải là object không rỗng ánh xạ cỡ -> số lượng.")
    else:
        total_ord = 0
        for s, q in order.items():
            if not isinstance(s, str) or not s.strip():
                errs.append("Tên cỡ trong 'order' phải là chuỗi không rỗng.")
            if isinstance(q, bool) or not isinstance(q, int) or q < 0:
                errs.append(f"Số lượng đặt của cỡ '{s}' phải là số nguyên >= 0.")
            else:
                total_ord += q
        if total_ord <= 0:
            errs.append("Tổng số lượng đặt hàng trong 'order' phải > 0.")

    pieces = inp.get("pieces")
    if not isinstance(pieces, list) or len(pieces) == 0:
        errs.append("Trường 'pieces' phải là danh sách không rỗng.")
        return errs

    seen: set[tuple[str, str]] = set()
    sizes_in_pieces: set[str] = set()
    for idx, p in enumerate(pieces):
        if not isinstance(p, dict):
            errs.append(f"pieces[{idx}] phải là object.")
            continue
        pid = p.get("id")
        sz = p.get("size")
        qty = p.get("quantity")
        verts = p.get("vertices")
        if not isinstance(pid, str) or not pid.strip():
            errs.append(f"pieces[{idx}].id không hợp lệ.")
        if not isinstance(sz, str) or not sz.strip():
            errs.append(f"pieces[{idx}].size không hợp lệ.")
        if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
            errs.append(f"pieces[{idx}].quantity phải là số nguyên >= 1.")
        if isinstance(pid, str) and isinstance(sz, str):
            key = (sz, pid)
            if key in seen:
                errs.append(f"Trùng chi tiết (size='{sz}', id='{pid}').")
            seen.add(key)
            sizes_in_pieces.add(sz)

        if "radius" in p and p["radius"] is not None:
            errs.append(f"pieces[{idx}]: Vòng chung kết chỉ hỗ trợ đa giác (không hỗ trợ hình tròn).")
        if not isinstance(verts, list) or len(verts) < 3:
            errs.append(f"pieces[{idx}].vertices phải có ít nhất 3 đỉnh.")
            continue
        bad = False
        for v in verts:
            if (
                not isinstance(v, (list, tuple))
                or len(v) != 2
                or not all(
                    isinstance(c, (int, float))
                    and not isinstance(c, bool)
                    and math.isfinite(float(c))
                    for c in v
                )
            ):
                bad = True
                break
        if bad:
            errs.append(f"pieces[{idx}].vertices chứa tọa độ không hợp lệ.")
        else:
            poly = Polygon(verts)
            if not poly.is_valid:
                poly = poly.buffer(0)
            if poly.area <= 0:
                errs.append(f"pieces[{idx}] có diện tích bằng 0.")

    if isinstance(order, dict):
        for s, q in order.items():
            if isinstance(q, int) and not isinstance(q, bool) and q > 0 and s not in sizes_in_pieces:
                errs.append(f"Cỡ '{s}' có trong đơn hàng (SL={q}) nhưng không có chi tiết trong 'pieces'.")

    return errs


def summarize_input(inp: dict[str, Any]) -> dict[str, Any]:
    """Compute concise summary stats (fixed W, active sizes, piece counts, areas per size)."""
    W = float(inp["W"])
    order = {str(s): int(q) for s, q in inp.get("order", {}).items()}
    active_sizes = sort_sizes([s for s, q in order.items() if q > 0])

    size_stats: dict[str, dict[str, Any]] = {}
    piece_groups: dict[str, dict[str, Any]] = {}
    for p in inp.get("pieces", []):
        sz = str(p["size"])
        pid = str(p["id"])
        qty = int(p["quantity"])
        area = polygon_area_mm2(p["vertices"])
        st = size_stats.setdefault(
            sz,
            {"size": sz, "piece_types": 0, "total_pieces": 0, "area_mm2": 0.0, "order_qty": order.get(sz, 0)},
        )
        st["piece_types"] += 1
        st["total_pieces"] += qty
        st["area_mm2"] += area * qty

        pg = piece_groups.setdefault(
            pid,
            {"id": pid, "sizes": [], "qty_by_size": {}, "max_qty": 0, "area_sum": 0.0, "area_cnt": 0},
        )
        if sz not in pg["sizes"]:
            pg["sizes"].append(sz)
        pg["qty_by_size"][sz] = qty
        pg["max_qty"] = max(pg["max_qty"], qty)
        pg["area_sum"] += area
        pg["area_cnt"] += 1

    for sz in active_sizes:
        if sz in size_stats:
            size_stats[sz]["order_qty"] = order.get(sz, 0)

    piece_catalog = [
        {
            "id": pg["id"],
            "sizes": sort_sizes(pg["sizes"]),
            "qty_by_size": pg["qty_by_size"],
            "max_qty": pg["max_qty"],
            "avg_area_mm2": round(pg["area_sum"] / max(1, pg["area_cnt"]), 1),
        }
        for pg in sorted(piece_groups.values(), key=lambda item: _natural_key(item["id"]))
    ]

    total_order = sum(order.get(s, 0) for s in active_sizes)
    return {
        "W": W,
        "order": {s: order.get(s, 0) for s in sort_sizes(list(order.keys()))},
        "active_sizes": active_sizes,
        "total_order": total_order,
        "total_piece_definitions": len(inp.get("pieces", [])),
        "sizes": {s: size_stats[s] for s in sort_sizes(list(size_stats.keys()))},
        "piece_catalog": piece_catalog,
    }


def detect_rigid_0_or_180(
    orig_verts: np.ndarray, placed_verts: np.ndarray, eps: float = EPS
) -> tuple[int | None, float, tuple[float, float]]:
    """Verify placed_verts is an exact rigid 0° or 180° copy of orig_verts (NO flipping).

    0°:   x' = tx + x, y' = ty + y
    180°: x' = tx - x, y' = ty - y

    Returns (angle_deg_or_None, max_vertex_error_mm, (tx, ty)).
    """
    if len(orig_verts) != len(placed_verts) or len(orig_verts) < 3:
        return None, float("inf"), (0.0, 0.0)

    # Test 0°
    d0 = placed_verts - orig_verts
    t0 = d0.mean(axis=0)
    res0 = placed_verts - (orig_verts + t0)
    err0 = float(np.hypot(res0[:, 0], res0[:, 1]).max())

    # Test 180°
    d180 = placed_verts + orig_verts
    t180 = d180.mean(axis=0)
    res180 = placed_verts - (t180 - orig_verts)
    err180 = float(np.hypot(res180[:, 0], res180[:, 1]).max())

    if err0 <= eps and err0 <= err180:
        return 0, err0, (float(t0[0]), float(t0[1]))
    if err180 <= eps:
        return 180, err180, (float(t180[0]), float(t180[1]))
    return None, min(err0, err180), (0.0, 0.0)


def _make_clean_polygon(coords: np.ndarray) -> Polygon:
    poly = Polygon(coords)
    if not poly.is_valid:
        fixed = poly.buffer(0)
        if isinstance(fixed, Polygon) and fixed.area > 0:
            return fixed
    return poly


def _resolve_piece_angle(piece_angles: dict[str, int] | None, size: str, piece_id: str) -> int | None:
    if not piece_angles:
        return None
    for key in (f"{size}:{piece_id}", f"{piece_id}:{size}", piece_id):
        if key in piece_angles and piece_angles[key] in (0, 180):
            return int(piece_angles[key])
    return None


def validate_marker_placements(
    inp: dict[str, Any],
    placements: list[dict[str, Any]],
    direction_mode: str = "free_180",
    max_table_length: float | None = None,
    max_sets_per_marker: int | None = None,
    expected_marker_id: int | None = None,
    piece_angles: dict[str, int] | None = None,
    min_gap_mm: float = 0.0,
) -> dict[str, Any]:
    """Validate a single marker's placements (used by both full plan checker & manual editor)."""
    W = float(inp["W"])
    min_gap_mm = max(0.0, float(min_gap_mm or 0.0))
    errors: list[str] = []
    warnings: list[str] = []
    overlaps: list[dict[str, Any]] = []
    clearance_violations: list[dict[str, Any]] = []
    incomplete_sets: list[dict[str, Any]] = []
    set_status: list[dict[str, Any]] = []
    min_actual_gap_mm: float | None = None

    if direction_mode not in VALID_DIRECTION_MODES:
        errors.append(f"Chế độ chiều hướng không hợp lệ: '{direction_mode}'.")

    # Build template lookup: (size, piece_id) -> {orig_np, qty, area}
    templates: dict[tuple[str, str], dict[str, Any]] = {}
    size_templates: dict[str, dict[str, int]] = defaultdict(dict)
    size_areas: dict[str, float] = defaultdict(float)
    for p in inp.get("pieces", []):
        sz = str(p["size"])
        pid = str(p["id"])
        qty = int(p["quantity"])
        arr = np.asarray(p["vertices"], dtype=np.float64)
        area = polygon_area_mm2(arr)
        templates[(sz, pid)] = {"orig": arr, "qty": qty, "area": area}
        size_templates[sz][pid] = qty
        size_areas[sz] += area * qty

    if not placements:
        errors.append("Sơ đồ không có chi tiết nào.")
        return {
            "valid": False,
            "marker_length_mm": 0.0,
            "marker_length_m": 0.0,
            "efficiency_pct": 0.0,
            "pieces_area_mm2": 0.0,
            "total_sets": 0,
            "ratio": {},
            "max_fit_error_mm": 0.0,
            "min_gap_mm": min_gap_mm,
            "min_actual_gap_mm": None,
            "errors": errors,
            "warnings": warnings,
            "overlaps": overlaps,
            "clearance_violations": clearance_violations,
            "incomplete_sets": incomplete_sets,
            "set_status": set_status,
            "placement_angles": [],
        }

    geoms: list[Polygon] = []
    verts_list: list[np.ndarray] = []
    shrunk_cache: dict[int, Any] = {}
    meta: list[dict[str, Any]] = []
    set_sizes: dict[int, set[str]] = defaultdict(set)
    set_counts: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    set_angles: dict[int, set[int]] = defaultdict(set)

    max_x = 0.0
    max_fit_err = 0.0
    total_area = 0.0
    placement_angles: list[int | None] = []

    for idx, pl in enumerate(placements):
        if not isinstance(pl, dict):
            errors.append(f"Placement #{idx} không phải object.")
            placement_angles.append(None)
            continue

        mid = pl.get("marker_id")
        sid = pl.get("set_id")
        sz = pl.get("size")
        pid = pl.get("piece_id")
        verts = pl.get("vertices")

        if expected_marker_id is not None and mid != expected_marker_id:
            errors.append(f"Placement #{idx}: marker_id={mid} không khớp marker {expected_marker_id}.")
        if isinstance(sid, bool) or not isinstance(sid, int) or sid < 1:
            errors.append(f"Placement #{idx}: set_id ({sid}) phải là số nguyên >= 1.")
            placement_angles.append(None)
            continue
        if not isinstance(sz, str) or not isinstance(pid, str) or (sz, pid) not in templates:
            errors.append(f"Placement #{idx}: không tìm thấy mẫu chi tiết (size={sz}, piece_id={pid}).")
            placement_angles.append(None)
            continue

        tmpl = templates[(sz, pid)]
        if not isinstance(verts, list) or len(verts) != len(tmpl["orig"]):
            errors.append(
                f"Placement #{idx} ({sz}-S{sid}-{pid}): số đỉnh không khớp "
                f"({len(verts) if isinstance(verts, list) else 'invalid'} != {len(tmpl['orig'])})."
            )
            placement_angles.append(None)
            continue

        try:
            q_arr = np.asarray(verts, dtype=np.float64)
            if q_arr.ndim != 2 or q_arr.shape[1] != 2 or not np.all(np.isfinite(q_arr)):
                raise ValueError("Non-finite coordinates")
        except Exception:
            errors.append(f"Placement #{idx} ({sz}-S{sid}-{pid}): tọa độ vertices không hợp lệ.")
            placement_angles.append(None)
            continue

        # Rigid 0° / 180° check (forbids flipping and arbitrary angles)
        angle, fit_err, _ = detect_rigid_0_or_180(tmpl["orig"], q_arr, eps=EPS)
        placement_angles.append(angle)
        if fit_err > max_fit_err and math.isfinite(fit_err):
            max_fit_err = fit_err
        if angle is None:
            errors.append(
                f"Chi tiết #{idx} ({sz}-S{sid}-{pid}): không phải phép quay cứng 0°/180° hoặc bị lật gương "
                f"(sai lệch {fit_err:.4f} mm > {EPS} mm)."
            )
        else:
            if direction_mode == "all_one_way" and angle != 0:
                errors.append(
                    f"Chi tiết #{idx} ({sz}-S{sid}-{pid}): góc {angle}° vi phạm chế độ 'Tất cả 1 chiều' (chỉ cho phép 0°)."
                )
            if direction_mode == "free_180" and piece_angles:
                req_ang = _resolve_piece_angle(piece_angles, sz, pid)
                if req_ang is not None and angle != req_ang:
                    errors.append(
                        f"Chi tiết #{idx} ({sz}-S{sid}-{pid}): góc {angle}° không khớp góc khóa {req_ang}°."
                    )
            set_angles[sid].add(angle)

        # Fabric boundary check
        min_x_p = float(q_arr[:, 0].min())
        max_x_p = float(q_arr[:, 0].max())
        min_y_p = float(q_arr[:, 1].min())
        max_y_p = float(q_arr[:, 1].max())
        if max_x_p > max_x:
            max_x = max_x_p

        if min_x_p < -EPS or min_y_p < -EPS or max_y_p > W + EPS:
            errors.append(
                f"Chi tiết #{idx} ({sz}-S{sid}-{pid}): vượt ngoài khổ vải "
                f"(x=[{min_x_p:.3f}, {max_x_p:.3f}], y=[{min_y_p:.3f}, {max_y_p:.3f}], W={W:g})."
            )
        if max_table_length is not None and max_x_p > max_table_length + EPS:
            errors.append(
                f"Chi tiết #{idx} ({sz}-S{sid}-{pid}): vượt chiều dài bàn cắt "
                f"({max_x_p:.2f} mm > {max_table_length:g} mm)."
            )

        poly = _make_clean_polygon(q_arr)
        if poly.area <= 0:
            errors.append(f"Chi tiết #{idx} ({sz}-S{sid}-{pid}): đa giác suy biến (area <= 0).")

        geoms.append(poly)
        verts_list.append(q_arr)
        meta.append({"idx": idx, "set_id": sid, "size": sz, "piece_id": pid})
        set_sizes[sid].add(sz)
        set_counts[sid][pid] += 1
        total_area += tmpl["area"]

    # Direction mode: per_set_one_way
    if direction_mode == "per_set_one_way":
        for sid, angs in sorted(set_angles.items()):
            if len(angs) > 1:
                errors.append(
                    f"Bộ set_id={sid} có chi tiết vừa 0° vừa 180°, vi phạm chế độ 'Mỗi bộ 1 chiều'."
                )

    # Overlap check (gap = 0 allowed; touching allowed; overlap depth > EPS = 0.01 mm forbidden)
    # Plus optional min_gap_mm clearance threshold check & exact min inter-piece distance telemetry!
    if len(geoms) >= 2:
        tree = STRtree(geoms)
        checked: set[tuple[int, int]] = set()
        overlap_pairs: set[tuple[int, int]] = set()
        shrink_d = EPS * 0.5  # 0.005 mm each side -> total 0.01 mm overlap tolerance
        boundary_cache: dict[int, Any] = {}

        def _get_shrunk(i: int):
            if i not in shrunk_cache:
                shrunk_cache[i] = geoms[i].buffer(-shrink_d)
            return shrunk_cache[i]

        def _get_boundary(i: int):
            if i not in boundary_cache:
                boundary_cache[i] = geoms[i].boundary
            return boundary_cache[i]

        for i, gi in enumerate(geoms):
            for j_raw in tree.query(gi, predicate="intersects"):
                j = int(j_raw)
                if j <= i:
                    continue
                pair = (i, j)
                if pair in checked:
                    continue
                checked.add(pair)
                gj = geoms[j]
                if gi.touches(gj):
                    continue
                inter = gi.intersection(gj)
                if inter.area <= 1e-9:
                    continue
                si = _get_shrunk(i)
                sj = _get_shrunk(j)
                if si.is_empty or sj.is_empty:
                    # Ultra-thin sliver fallback: disallow overlap > 0.01 mm^2
                    overlap_bad = inter.area > (EPS * EPS)
                else:
                    deep_inter = si.intersection(sj)
                    overlap_bad = (not deep_inter.is_empty) and (deep_inter.area > 1e-7)

                # Sharp-tip vertex penetration check (> EPS = 0.01 mm) with fast bbox pre-filter
                # against inter.bounds so live drag validation stays sub-millisecond.
                if not overlap_bad:
                    ib_minx, ib_miny, ib_maxx, ib_maxy = inter.bounds
                    ib_minx -= 1e-9
                    ib_miny -= 1e-9
                    ib_maxx += 1e-9
                    ib_maxy += 1e-9
                    for v_arr, target_idx, target_geom in (
                        (verts_list[i], j, gj),
                        (verts_list[j], i, gi),
                    ):
                        mask = (
                            (v_arr[:, 0] >= ib_minx)
                            & (v_arr[:, 0] <= ib_maxx)
                            & (v_arr[:, 1] >= ib_miny)
                            & (v_arr[:, 1] <= ib_maxy)
                        )
                        if not np.any(mask):
                            continue
                        tb = _get_boundary(target_idx)
                        for vx, vy in v_arr[mask]:
                            pt = Point(float(vx), float(vy))
                            if target_geom.contains(pt) and tb.distance(pt) > EPS:
                                overlap_bad = True
                                break
                        if overlap_bad:
                            break
                if overlap_bad:
                    overlap_pairs.add(pair)
                    mi, mj = meta[i], meta[j]
                    msg = (
                        f"Chồng lấn ({inter.area:.2f} mm²) giữa "
                        f"#{mi['idx']} ({mi['size']}-S{mi['set_id']}-{mi['piece_id']}) và "
                        f"#{mj['idx']} ({mj['size']}-S{mj['set_id']}-{mj['piece_id']})."
                    )
                    errors.append(msg)
                    overlaps.append(
                        {
                            "idx_1": mi["idx"],
                            "idx_2": mj["idx"],
                            "piece_1": f"{mi['size']}-S{mi['set_id']}-{mi['piece_id']}",
                            "piece_2": f"{mj['size']}-S{mj['set_id']}-{mj['piece_id']}",
                            "overlap_area_mm2": round(float(inter.area), 4),
                        }
                    )

        if min_gap_mm > 0.0:
            gap_checked: set[tuple[int, int]] = set()
            for i, gi in enumerate(geoms):
                for j_raw in tree.query(gi, predicate="dwithin", distance=min_gap_mm + EPS):
                    j = int(j_raw)
                    if j <= i:
                        continue
                    pair = (i, j)
                    if pair in overlap_pairs or pair in gap_checked:
                        continue
                    gap_checked.add(pair)
                    dist = float(gi.distance(geoms[j]))
                    if dist < min_gap_mm - EPS:
                        mi, mj = meta[i], meta[j]
                        msg = (
                            f"Vi phạm khoảng cách ({dist:.3f} mm < ngưỡng {min_gap_mm:g} mm) giữa "
                            f"#{mi['idx']} ({mi['size']}-S{mi['set_id']}-{mi['piece_id']}) và "
                            f"#{mj['idx']} ({mj['size']}-S{mj['set_id']}-{mj['piece_id']})."
                        )
                        errors.append(msg)
                        clearance_violations.append(
                            {
                                "idx_1": mi["idx"],
                                "idx_2": mj["idx"],
                                "piece_1": f"{mi['size']}-S{mi['set_id']}-{mi['piece_id']}",
                                "piece_2": f"{mj['size']}-S{mj['set_id']}-{mj['piece_id']}",
                                "distance_mm": round(dist, 4),
                                "required_mm": round(min_gap_mm, 4),
                            }
                        )

        if overlap_pairs:
            min_actual_gap_mm = 0.0
        else:
            try:
                _, dists = tree.query_nearest(
                    geoms, exclusive=True, return_distance=True, all_matches=False
                )
                if len(dists) > 0:
                    min_actual_gap_mm = round(float(np.min(dists)), 4)
            except Exception:
                min_actual_gap_mm = None

    # Set completeness check
    ratio: dict[str, int] = defaultdict(int)
    for sid in sorted(set_sizes.keys()):
        sz_set = set_sizes[sid]
        if len(sz_set) != 1:
            msg = f"Bộ set_id={sid} chứa nhiều hơn 1 cỡ ({sorted(sz_set)})."
            errors.append(msg)
            incomplete_sets.append({"set_id": sid, "sizes": sorted(sz_set), "reason": msg})
            set_status.append(
                {
                    "set_id": sid,
                    "size": "/".join(sorted(sz_set)),
                    "complete": False,
                    "placed_pieces": sum(set_counts[sid].values()),
                    "required_pieces": 0,
                    "missing": [],
                    "extra": [],
                }
            )
            continue
        sz = next(iter(sz_set))
        req_map = size_templates.get(sz, {})
        got_map = set_counts[sid]
        missing = []
        extra = []
        for pid, req_q in req_map.items():
            got_q = got_map.get(pid, 0)
            if got_q < req_q:
                missing.append(f"{pid} ({got_q}/{req_q})")
            elif got_q > req_q:
                extra.append(f"{pid} ({got_q}/{req_q})")
        is_complete = not (missing or extra)
        set_status.append(
            {
                "set_id": sid,
                "size": sz,
                "complete": is_complete,
                "placed_pieces": sum(got_map.values()),
                "required_pieces": sum(req_map.values()),
                "missing": missing,
                "extra": extra,
            }
        )
        if not is_complete:
            parts = []
            if missing:
                parts.append("thiếu " + ", ".join(missing))
            if extra:
                parts.append("thừa " + ", ".join(extra))
            reason = f"Bộ {sz} (set_id={sid}) không đủ chi tiết: {'; '.join(parts)}."
            errors.append(reason)
            incomplete_sets.append(
                {"set_id": sid, "size": sz, "missing": missing, "extra": extra, "reason": reason}
            )
        else:
            ratio[sz] += 1

    total_sets = len(set_sizes)
    if max_sets_per_marker is not None and total_sets > max_sets_per_marker:
        errors.append(
            f"Số bộ trên sơ đồ ({total_sets}) vượt giới hạn cho phép ({max_sets_per_marker})."
        )

    if max_table_length is not None and max_x > max_table_length + EPS:
        errors.append(
            f"Chiều dài sơ đồ ({max_x:.2f} mm) vượt chiều dài bàn cắt ({max_table_length:g} mm)."
        )

    eff_pct = (total_area / (max_x * W) * 100.0) if (max_x > 0 and W > 0) else 0.0
    sorted_ratio = {s: ratio[s] for s in sort_sizes(list(ratio.keys()))}

    return {
        "valid": len(errors) == 0,
        "marker_length_mm": max_x,
        "marker_length_m": max_x / 1000.0,
        "efficiency_pct": eff_pct,
        "pieces_area_mm2": total_area,
        "total_sets": total_sets,
        "ratio": sorted_ratio,
        "max_fit_error_mm": max_fit_err,
        "min_gap_mm": min_gap_mm,
        "min_actual_gap_mm": min_actual_gap_mm,
        "errors": errors,
        "warnings": warnings,
        "overlaps": overlaps,
        "clearance_violations": clearance_violations,
        "incomplete_sets": incomplete_sets,
        "set_status": set_status,
        "placement_angles": placement_angles,
    }


def validate_cutting_plan(
    inp: dict[str, Any],
    out: Any,
    direction_mode: str = "free_180",
    max_plies_per_spread: int | None = None,
    max_sets_per_marker: int | None = None,
    max_table_length: float | None = None,
    runtime_seconds: float = 0.0,
    piece_angles: dict[str, int] | None = None,
    min_gap_mm: float = 0.0,
) -> dict[str, Any]:
    """Validate an entire Final Round Cutting Plan output and compute all 8 official metrics."""
    input_errs = validate_input_schema(inp)
    if input_errs:
        return {
            "valid": False,
            "errors": input_errs,
            "error_count": len(input_errs),
            "metrics": None,
            "marker_details": [],
            "order_check": {},
        }

    if not isinstance(out, dict) or not isinstance(out.get("markers"), list) or not isinstance(out.get("placements"), list):
        err = ["Output JSON phải là object chứa danh sách 'markers' và 'placements'."]
        return {
            "valid": False,
            "errors": err,
            "error_count": 1,
            "metrics": None,
            "marker_details": [],
            "order_check": {},
        }

    W = float(inp["W"])
    order = {str(s): int(q) for s, q in inp["order"].items() if int(q) > 0}
    active_sizes = sort_sizes(list(order.keys()))

    # Precompute piece area per size
    size_area: dict[str, float] = defaultdict(float)
    for p in inp["pieces"]:
        size_area[str(p["size"])] += polygon_area_mm2(p["vertices"]) * int(p["quantity"])

    errors: list[str] = []
    markers_raw = out["markers"]
    placements_raw = out["placements"]

    if len(markers_raw) == 0:
        errors.append("Danh sách 'markers' rỗng.")

    # Parse markers
    marker_map: dict[int, list[int]] = {}
    marker_order: list[int] = []
    for idx, m in enumerate(markers_raw):
        if not isinstance(m, dict):
            errors.append(f"markers[{idx}] không phải object.")
            continue
        mid = m.get("marker_id")
        spreads = m.get("spreads")
        if isinstance(mid, bool) or not isinstance(mid, int):
            errors.append(f"markers[{idx}].marker_id phải là số nguyên.")
            continue
        if mid in marker_map:
            errors.append(f"Trùng marker_id={mid} trong 'markers'.")
            continue
        if not isinstance(spreads, list) or len(spreads) == 0:
            errors.append(f"Marker {mid}: 'spreads' phải là danh sách số nguyên dương không rỗng.")
            continue
        valid_spreads: list[int] = []
        for s_idx, sp in enumerate(spreads):
            if isinstance(sp, bool) or not isinstance(sp, int) or sp < 1:
                errors.append(f"Marker {mid}: spreads[{s_idx}] ({sp}) phải là số nguyên >= 1.")
            else:
                if max_plies_per_spread is not None and sp > max_plies_per_spread:
                    errors.append(
                        f"Marker {mid}: bàn trải #{s_idx + 1} có {sp} lớp > giới hạn {max_plies_per_spread} lớp/bàn."
                    )
                valid_spreads.append(sp)
        marker_map[mid] = valid_spreads
        marker_order.append(mid)

    # Group placements by marker_id
    by_marker: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for idx, pl in enumerate(placements_raw):
        if not isinstance(pl, dict):
            errors.append(f"placements[{idx}] không phải object.")
            continue
        mid = pl.get("marker_id")
        if isinstance(mid, bool) or not isinstance(mid, int) or mid not in marker_map:
            errors.append(f"placements[{idx}]: marker_id={mid} không tồn tại trong 'markers'.")
            continue
        by_marker[mid].append(pl)

    # Validate each marker
    marker_details: list[dict[str, Any]] = []
    cut_counts: dict[str, int] = defaultdict(int)

    sum_area_x_plies = 0.0
    sum_L_x_plies = 0.0
    total_fabric_m = 0.0
    total_spreads = 0
    alloc_fabric_by_size: dict[str, float] = defaultdict(float)

    for mid in marker_order:
        spreads = marker_map[mid]
        plies = sum(spreads)
        total_spreads += len(spreads)
        m_pls = by_marker.get(mid, [])

        m_res = validate_marker_placements(
            inp=inp,
            placements=m_pls,
            direction_mode=direction_mode,
            max_table_length=max_table_length,
            max_sets_per_marker=max_sets_per_marker,
            expected_marker_id=mid,
            piece_angles=piece_angles,
            min_gap_mm=min_gap_mm,
        )
        for e in m_res["errors"]:
            errors.append(f"[Sơ đồ {mid}] {e}")

        L_mm = m_res["marker_length_mm"]
        L_m = L_mm / 1000.0
        area_m = m_res["pieces_area_mm2"]
        fabric_m = L_m * plies

        sum_area_x_plies += area_m * plies
        sum_L_x_plies += L_mm * plies
        total_fabric_m += fabric_m

        # Accumulate cut counts and proportional per-size fabric allocation
        ratio = m_res["ratio"]
        denom_area = sum(cnt * size_area.get(sz, 0.0) for sz, cnt in ratio.items())
        for sz, cnt in ratio.items():
            cut_counts[sz] += cnt * plies
            if denom_area > 0:
                alloc_fabric_by_size[sz] += fabric_m * ((cnt * size_area.get(sz, 0.0)) / denom_area)

        marker_details.append(
            {
                "marker_id": mid,
                "ratio": {s: ratio.get(s, 0) for s in active_sizes},
                "total_sets": m_res["total_sets"],
                "spreads": spreads,
                "num_spreads": len(spreads),
                "total_plies": plies,
                "length_mm": round(L_mm, 3),
                "length_m": round(L_m, 4),
                "fabric_m": round(fabric_m, 4),
                "efficiency_pct": round(m_res["efficiency_pct"], 2),
                "pieces_area_mm2": round(area_m, 2),
                "valid": m_res["valid"],
                "min_actual_gap_mm": m_res["min_actual_gap_mm"],
                "overlaps": m_res["overlaps"],
                "clearance_violations": m_res["clearance_violations"],
                "incomplete_sets": m_res["incomplete_sets"],
            }
        )

    # Exact Order Match (zero surplus, zero deficit)
    all_sizes_seen = sort_sizes(list(set(active_sizes) | set(cut_counts.keys())))
    order_check: dict[str, dict[str, int]] = {}
    for sz in all_sizes_seen:
        req = order.get(sz, 0)
        got = cut_counts.get(sz, 0)
        diff = got - req
        order_check[sz] = {"required": req, "cut": got, "diff": diff}
        if diff != 0:
            status_txt = f"thừa +{diff}" if diff > 0 else f"thiếu {diff}"
            errors.append(f"Sai khớp đơn hàng cỡ {sz}: yêu cầu {req}, cắt {got} ({status_txt}).")

    # Compute all 8 official metrics
    total_garments = sum(order.values())
    overall_eff_pct = (
        (sum_area_x_plies / (sum_L_x_plies * W)) * 100.0 if (sum_L_x_plies > 0 and W > 0) else 0.0
    )
    avg_norm = total_fabric_m / total_garments if total_garments > 0 else 0.0
    per_size_norm: dict[str, float] = {}
    for sz in active_sizes:
        req = order[sz]
        per_size_norm[sz] = round(alloc_fabric_by_size.get(sz, 0.0) / req, 4) if req > 0 else 0.0

    used_piece_linear_m = sum_area_x_plies / (W * 1000.0) if W > 0 else 0.0
    waste_fabric_m = max(0.0, total_fabric_m - used_piece_linear_m)

    marker_gaps = [m["min_actual_gap_mm"] for m in marker_details if m.get("min_actual_gap_mm") is not None]
    min_plan_gap = round(min(marker_gaps), 4) if marker_gaps else None

    metrics = {
        # 1. Số lượng sơ đồ
        "num_markers": len(marker_details),
        # 2. Số bàn trải (số bàn vải độc lập)
        "num_spreads": total_spreads,
        "independent_spreads": total_spreads,
        # 3. Chiều dài từng sơ đồ (m)
        "marker_lengths_m": {str(m["marker_id"]): m["length_m"] for m in marker_details},
        "max_marker_length_mm": max((m["length_mm"] for m in marker_details), default=0.0),
        "max_marker_length_m": max((m["length_m"] for m in marker_details), default=0.0),
        # 4. Hiệu suất giác sơ đồ (%)
        "overall_efficiency_pct": round(overall_eff_pct, 2),
        # 5. Tổng lượng vải sử dụng (m)
        "total_fabric_m": round(total_fabric_m, 4),
        # 6. Định mức bình quân & định mức từng cỡ (m/sản phẩm)
        "avg_norm_m_per_unit": round(avg_norm, 4),
        "per_size_norm_m_per_unit": per_size_norm,
        # 7. Lượng vải thừa (m)
        "waste_fabric_m": round(waste_fabric_m, 4),
        # 8. Thời gian xử lý (Phút)
        "runtime_seconds": round(float(runtime_seconds), 3),
        "runtime_minutes": round(float(runtime_seconds) / 60.0, 4),
        # Clearance telemetry
        "min_gap_mm": round(max(0.0, float(min_gap_mm or 0.0)), 4),
        "min_actual_gap_mm": min_plan_gap,
    }

    return {
        "valid": len(errors) == 0,
        "errors": errors[:100],
        "error_count": len(errors),
        "metrics": metrics,
        "marker_details": marker_details,
        "order_check": order_check,
    }
