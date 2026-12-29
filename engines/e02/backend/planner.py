"""3-Phase Cut Order Planning Engine (Smart Candidate Pool + HiGHS MILP + Deep Polish).

Generates at least 3 distinct, 100% validated Cutting Plan strategies:
  1. Phương án 1 — Thuần tối ưu hiệu suất vải (Pure Fabric Efficiency)
  2. Phương án 2 — Cân bằng hiệu suất & số lượng sơ đồ (Balanced Pareto)
  3. Phương án 3 — Ít sơ đồ nhất (hiệu suất vẫn tốt) (Minimal Markers)

Also implements Secondary Feature (Section 1.3): Single-Marker Nesting by Known or
Auto-Suggested Size Ratio.
"""

from __future__ import annotations

import itertools
import math
import threading
import time
import uuid
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import reduce
import json
from typing import Any, Callable

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, linprog, milp

from backend.solver_engine import (
    FINALS_NEST_BIN,
    _build_items_for_ratio,
    _deterministic_shelf_fallback,
    compute_pattern_hash,
    get_cached_marker,
    get_cluster_workers,
    get_cpu_count,
    get_orchestrator_client,
    nest_markers_batch,
    nest_one_marker_direct,
    nest_single_marker,
    ratio_to_tuple,
)
from executor import HttpClusterExecutor, LocalExecutor
from backend.validator import (
    EPS,
    polygon_area_mm2,
    sort_sizes,
    summarize_input,
    validate_cutting_plan,
    validate_input_schema,
    validate_marker_placements,
)


def _largest_remainder_round(weights: list[float], target_sum: int, caps: list[int]) -> list[int]:
    """Allocate `target_sum` integer sets proportionally to `weights`, respecting per-size `caps`."""
    n = len(weights)
    if target_sum <= 0 or n == 0:
        return [0] * n
    tot_w = sum(weights)
    if tot_w <= 0:
        return [0] * n
    exact = [w / tot_w * target_sum for w in weights]
    vals = [min(caps[i], int(math.floor(exact[i]))) for i in range(n)]
    rem = target_sum - sum(vals)
    # Assign remainder to largest fractional parts with remaining capacity
    fracs = sorted(range(n), key=lambda i: -(exact[i] - vals[i]))
    while rem > 0:
        progressed = False
        for i in fracs:
            if rem <= 0:
                break
            if vals[i] < caps[i]:
                vals[i] += 1
                rem -= 1
                progressed = True
        if not progressed:
            break
    return vals


def _compute_size_areas(inp: dict[str, Any]) -> dict[str, float]:
    areas: dict[str, float] = defaultdict(float)
    for p in inp["pieces"]:
        areas[str(p["size"])] += polygon_area_mm2(p["vertices"]) * int(p["quantity"])
    return dict(areas)


def _gcd_list(vals: list[int]) -> int:
    nonzero = [v for v in vals if v > 0]
    if not nonzero:
        return 1
    return reduce(math.gcd, nonzero)


def generate_candidate_ratios(
    inp: dict[str, Any],
    effective_max_sets: int,
    max_table_length: float | None = None,
    max_pool_size: int = 64,
    max_pieces_cap: int = 128,
) -> list[dict[str, int]]:
    """Phase A: Build an exhaustive short-mix + compact-backbone candidate pool.

    For multi-size orders (D >= 2), prioritizes ALL valid 1..3-set mixes (capturing every
    asymmetric cross-fabric Y-width fit such as 2S+XL, L+2M, 2L+S) plus (1,...,1) and a few
    compact order-aligned backbones for Minimal-Marker plans. Larger 4..6-set mixes are then
    discovered dynamically via LP Dual Shadow-Price Column Generation + `--stitch`!
    """
    W = float(inp["W"])
    order_raw = {str(s): int(q) for s, q in inp["order"].items() if int(q) > 0}
    sizes = sort_sizes(list(order_raw.keys()))
    D = len(sizes)
    ord_vec = [order_raw[s] for s in sizes]
    total_order = sum(ord_vec)
    size_areas = _compute_size_areas(inp)
    area_vec = [size_areas[s] for s in sizes]
    pcs_per_size_map: dict[str, int] = defaultdict(int)
    for p in inp["pieces"]:
        sz = str(p["size"])
        if sz in order_raw:
            pcs_per_size_map[sz] += int(p["quantity"])
    pcs_vec = [pcs_per_size_map[s] for s in sizes]

    cap_sets = max(1, min(int(effective_max_sets), total_order))

    def _est_len(vec: tuple[int, ...]) -> float:
        a = sum(vec[i] * area_vec[i] for i in range(D))
        return a / (0.80 * W) if W > 0 else float("inf")

    def _n_pcs(vec: tuple[int, ...]) -> int:
        return sum(vec[i] * pcs_vec[i] for i in range(D))

    def _valid_vec(vec: tuple[int, ...], allow_borderline: bool = True, check_pieces: bool = True) -> bool:
        s = sum(vec)
        if s < 1 or s > cap_sets:
            return False
        for i in range(D):
            if vec[i] < 0 or vec[i] > ord_vec[i]:
                return False
        if check_pieces and s > 1 and _n_pcs(vec) > max_pieces_cap:
            return False
        if max_table_length is not None and s > 1:
            margin = 1.15 if allow_borderline else 1.02
            if _est_len(vec) > max_table_length * margin:
                return False
        return True

    tier1: list[tuple[int, ...]] = []  # Guaranteed feasibility (1-set) + ALL 2..3-set short mixes
    tier2: list[tuple[int, ...]] = []  # (1,...,1) + compact order-aligned backbones (for Plan 3)
    tier3: list[tuple[int, ...]] = []  # Extra residual / 0-1 fallbacks if pool has room

    # Always include all 1-set mixes first (guaranteed exact-order feasibility!)
    for i in range(D):
        tier1.append(tuple(1 if j == i else 0 for j in range(D)))

    if D == 1:
        # Single-size orders (e.g., dev3-105-pcs): prioritize exact divisors (15, 21, 7, 5...) first!
        q = ord_vec[0]
        for d in sorted(range(1, min(q, cap_sets) + 1), reverse=True):
            if q % d == 0 and _valid_vec((d,)):
                tier1.append((d,))
        for m in range(min(cap_sets, q), 0, -1):
            if _valid_vec((m,)):
                tier2.append((m,))
    else:
        if D <= 5:
            # Exhaustive 2-set mixes + 3-set mixes ONLY for D <= 4 (for D == 5, warmup 1..2-set mixes
            # in 1 fast wave so LP Dual Shadow Pricing immediately focuses on winning 3..6-set mixes!)
            short_max = min(cap_sets, 3 if D <= 4 else 2)
            for total_m in range(2, short_max + 1):
                for comb in itertools.combinations_with_replacement(range(D), total_m):
                    v_list = [0] * D
                    for idx in comb:
                        v_list[idx] += 1
                    v = tuple(v_list)
                    if _valid_vec(v):
                        tier1.append(v)
        else:
            # Many sizes (D >= 6): ensure balanced 2-set coverage across ALL sizes instead of
            # lexicographically truncating to only the first 2-3 sizes!
            if cap_sets >= 2:
                # 1. Same-size doubles (2*e_i)
                for i in range(D):
                    v = tuple(2 if j == i else 0 for j in range(D))
                    if _valid_vec(v):
                        tier1.append(v)
                # 2. Extreme-opposite pairs (small + large interlock nicely!)
                for i in range(D // 2):
                    j = D - 1 - i
                    if j != i:
                        v = tuple(1 if (k == i or k == j) else 0 for k in range(D))
                        if _valid_vec(v):
                            tier1.append(v)
                # 3. Adjacent pairs (i, i+1)
                for i in range(D - 1):
                    v = tuple(1 if (k == i or k == i + 1) else 0 for k in range(D))
                    if _valid_vec(v):
                        tier1.append(v)
                # 4. Remaining 2-set pairs prioritized by largest combined order demand
                all_pairs = []
                for i in range(D):
                    for j in range(i + 1, D):
                        all_pairs.append((-(ord_vec[i] + ord_vec[j]), i, j))
                all_pairs.sort()
                for _, i, j in all_pairs:
                    v = tuple(1 if (k == i or k == j) else 0 for k in range(D))
                    if _valid_vec(v):
                        tier1.append(v)

        # All-ones mix (1, 1, ..., 1) if D >= 4
        if D >= 4:
            all_ones = tuple(1 for _ in range(D))
            if _valid_vec(all_ones):
                tier2.append(all_ones)

        # Compact order-aligned backbones + GCD (helps Plan 3 Minimal Markers find 2-3 marker plans)
        g = _gcd_list(ord_vec)
        gcd_vec = tuple(v // g for v in ord_vec)
        if _valid_vec(gcd_vec):
            tier2.append(gcd_vec)

        avg_pcs = sum(pcs_vec[i] * ord_vec[i] for i in range(D)) / max(1, total_order)
        bb_hi = min(cap_sets, max(4, int(max_pieces_cap // max(1.0, avg_pcs))))
        seen_bb: list[tuple[int, ...]] = []
        for m in range(bb_hi, 3, -1):
            lr = tuple(_largest_remainder_round([float(x) for x in ord_vec], m, ord_vec))
            if _valid_vec(lr) and lr not in seen_bb:
                tier2.append(lr)
                seen_bb.append(lr)
            if len(seen_bb) >= 3:
                break

        # Residual peeling from top 2 compact backbones
        for bb in seen_bb[:2]:
            max_plies = min(ord_vec[i] // bb[i] for i in range(D) if bb[i] > 0)
            if max_plies >= 1:
                rem = [ord_vec[i] - max_plies * bb[i] for i in range(D)]
                tot_rem = sum(rem)
                if tot_rem > 0:
                    gr = _gcd_list(rem)
                    rem_gcd = tuple(r // gr for r in rem)
                    if _valid_vec(rem_gcd):
                        tier3.append(rem_gcd)
                    rv = tuple(_largest_remainder_round([float(r) for r in rem], min(bb_hi, tot_rem), rem))
                    if _valid_vec(rv):
                        tier3.append(rv)

    # Always keep ALL D 1-set mixes so MILP exact-order feasibility is guaranteed for ANY D!
    eff_pool_cap = max(int(max_pool_size), D + min(36, D * 3))
    final_vecs: list[tuple[int, ...]] = []
    seen: set[tuple[int, ...]] = set()
    for tier in (tier1, tier2, tier3):
        for v in tier:
            if v not in seen:
                seen.add(v)
                final_vecs.append(v)
                if len(final_vecs) >= eff_pool_cap and sum(v) > 1:
                    break
        if len(final_vecs) >= eff_pool_cap:
            break

    return [{sizes[i]: v[i] for i in range(D) if v[i] > 0} for v in final_vecs]


def _split_plies_into_spreads(total_plies: int, max_plies_per_spread: int | None) -> list[int]:
    """Split total plies into valid spreads <= max_plies_per_spread (e.g., 100, cap=80 -> [80, 20])."""
    if total_plies <= 0:
        return []
    if max_plies_per_spread is None or total_plies <= max_plies_per_spread:
        return [int(total_plies)]
    cap = max(1, int(max_plies_per_spread))
    full, rem = divmod(int(total_plies), cap)
    spreads = [cap] * full
    if rem > 0:
        spreads.append(rem)
    return spreads


def _solve_milp_instance(
    sizes: list[str],
    ord_vec: list[int],
    cand_vecs: list[list[int]],
    cand_lengths: list[float],
    cost_p: np.ndarray,
    cost_y: np.ndarray,
    max_fabric: float | None = None,
    max_markers: int | None = None,
    excluded_marker_sets: list[frozenset[int]] | None = None,
    banned_indices: set[int] | None = None,
    time_limit: float = 3.0,
    mip_rel_gap: float = 1e-5,
) -> tuple[list[int], float, int] | None:
    """Solve single MILP over candidate markers using SciPy HiGHS."""
    K = len(cand_vecs)
    D = len(sizes)
    if K == 0:
        return None

    # Upper bound U_k on plies for each candidate
    U = []
    for k in range(K):
        if banned_indices and k in banned_indices:
            U.append(0)
            continue
        ub = min(ord_vec[s] // cand_vecs[k][s] for s in range(D) if cand_vecs[k][s] > 0)
        U.append(max(0, int(ub)))

    # Variables: [p_0..p_{K-1}, y_0..y_{K-1}]
    c = np.concatenate([cost_p, cost_y]).astype(np.float64)
    integrality = np.ones(2 * K, dtype=np.int32)
    lb = np.zeros(2 * K, dtype=np.float64)
    ub = np.concatenate([np.array(U, dtype=np.float64), np.ones(K, dtype=np.float64)])

    rows: list[np.ndarray] = []
    row_lb: list[float] = []
    row_ub: list[float] = []

    # 1. Exact order equality: sum_k a_{k,s} * p_k == ord_vec[s]
    for s in range(D):
        r = np.zeros(2 * K, dtype=np.float64)
        for k in range(K):
            r[k] = float(cand_vecs[k][s])
        rows.append(r)
        row_lb.append(float(ord_vec[s]))
        row_ub.append(float(ord_vec[s]))

    # 2. Linking constraints: p_k - U_k * y_k <= 0  AND  y_k <= p_k (so y_k=1 iff p_k>=1)
    for k in range(K):
        r_hi = np.zeros(2 * K, dtype=np.float64)
        r_hi[k] = 1.0
        r_hi[K + k] = -float(max(1, U[k]))
        rows.append(r_hi)
        row_lb.append(-np.inf)
        row_ub.append(0.0)

        r_lo = np.zeros(2 * K, dtype=np.float64)
        r_lo[k] = -1.0
        r_lo[K + k] = 1.0
        rows.append(r_lo)
        row_lb.append(-np.inf)
        row_ub.append(0.0)

    # 3. Optional total fabric upper bound
    if max_fabric is not None:
        r_f = np.zeros(2 * K, dtype=np.float64)
        for k in range(K):
            r_f[k] = float(cand_lengths[k])
        rows.append(r_f)
        row_lb.append(-np.inf)
        row_ub.append(float(max_fabric))

    # 4. Optional marker count upper bound
    if max_markers is not None:
        r_m = np.zeros(2 * K, dtype=np.float64)
        r_m[K:] = 1.0
        rows.append(r_m)
        row_lb.append(-np.inf)
        row_ub.append(float(max_markers))

    # 5. No-good cuts to exclude previously selected binary marker supports
    for ex_set in excluded_marker_sets or []:
        if not ex_set:
            continue
        # sum_{k in ex_set} y_k - sum_{k not in ex_set} y_k <= |ex_set| - 1
        r_ng = np.zeros(2 * K, dtype=np.float64)
        for k in range(K):
            r_ng[K + k] = 1.0 if k in ex_set else -1.0
        rows.append(r_ng)
        row_lb.append(-np.inf)
        row_ub.append(float(len(ex_set) - 1))

    A = np.vstack(rows)
    res = milp(
        c=c,
        integrality=integrality,
        bounds=Bounds(lb, ub),
        constraints=LinearConstraint(A, row_lb, row_ub),
        options={"time_limit": float(time_limit), "mip_rel_gap": float(mip_rel_gap)},
    )
    # Accept valid integer incumbents even when HiGHS hits `time_limit` (status=1, res.success=False)
    if res.x is None:
        return None
    if not res.success and getattr(res, "status", None) != 1:
        return None

    plies = [int(round(res.x[k])) for k in range(K)]
    if any(p < 0 or p > U[k] for k, p in enumerate(plies)):
        return None
    # Verify exact order equality after rounding
    for s in range(D):
        got = sum(cand_vecs[k][s] * plies[k] for k in range(K))
        if got != ord_vec[s]:
            return None

    total_fab = sum(cand_lengths[k] * plies[k] for k in range(K))
    n_markers = sum(1 for p in plies if p > 0)
    if max_fabric is not None and total_fab > float(max_fabric) + 1e-3:
        return None
    if max_markers is not None and n_markers > int(max_markers):
        return None
    sup = frozenset(k for k, p in enumerate(plies) if p > 0)
    for ex_set in excluded_marker_sets or []:
        if ex_set and sup == ex_set:
            return None
    return plies, total_fab, n_markers


def _build_plan_output_json(
    plies_by_cand: list[tuple[tuple[tuple[str, int], ...], int]],
    nested_map: dict[tuple[tuple[str, int], ...], dict[str, Any]],
    spread_cap: int | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Assemble official Output JSON (`markers`, `placements`) + rich UI placements."""
    # Sort markers largest total plies first for clean factory presentation
    ordered = sorted(plies_by_cand, key=lambda x: (-x[1], -sum(c for _, c in x[0])))

    official_markers: list[dict[str, Any]] = []
    official_placements: list[dict[str, Any]] = []
    ui_placements: list[dict[str, Any]] = []

    for idx, (rt, total_plies) in enumerate(ordered, start=1):
        spreads = _split_plies_into_spreads(total_plies, spread_cap)
        official_markers.append({"marker_id": idx, "spreads": spreads})
        nest = nested_map[rt]
        for pl in nest["placements"]:
            official_placements.append(
                {
                    "marker_id": idx,
                    "set_id": int(pl["set_id"]),
                    "size": str(pl["size"]),
                    "piece_id": str(pl["piece_id"]),
                    "vertices": pl["vertices"],
                }
            )
            ui_placements.append(
                {
                    "marker_id": idx,
                    "set_id": int(pl["set_id"]),
                    "size": str(pl["size"]),
                    "piece_id": str(pl["piece_id"]),
                    "angle_deg": int(pl.get("angle_deg", 0)),
                    "locked": bool(pl.get("locked", False)),
                    "vertices": pl["vertices"],
                }
            )

    official = {"markers": official_markers, "placements": official_placements}
    return official, ui_placements


def _dress_layout_for_mix(
    layout: list[dict[str, Any]],
    shapes: dict[tuple[str, str], np.ndarray],
    sizes: list[str],
    dst_vec: tuple[int, ...],
    width: float,
) -> list[dict[str, Any]] | None:
    """Size-template borrowing (`dress` from manh_nhat/short_mix.py) with 180°-mirror pair
    preservation (Idea 2): when both source and target mixes have paired sets, 180°-mirrored
    set pairs receive the SAME target size and horizontal shifts stay uniform so `FLAT_SYM`
    remains 100% active during warm-start separation!"""
    old: dict[int, str] = {int(p["set_id"]): str(p["size"]) for p in layout}
    want = [s for s, k in zip(sizes, dst_vec) for _ in range(k)]
    if len(want) != len(old):
        return None
    size_rank = {s: idx for idx, s in enumerate(sizes)}

    # Compute per-set x-centroids to pair 180°-mirrored sets (e.g., left-most & right-most copies
    # of the same size) so symmetric mixes like S4 -> M2·XL2 preserve exact 180° symmetry!
    set_xs: dict[int, list[float]] = defaultdict(list)
    for p in layout:
        verts = p.get("vertices")
        if verts:
            set_xs[int(p["set_id"])].append(0.5 * (min(v[0] for v in verts) + max(v[0] for v in verts)))
    set_cx = {sid: (sum(xs) / len(xs) if xs else 0.0) for sid, xs in set_xs.items()}

    # Build mirror pairs among sets of the same original size (sorted by x: pair outermost inward)
    by_orig_sz: dict[str, list[int]] = defaultdict(list)
    for sid, sz in old.items():
        by_orig_sz[sz].append(sid)
    pairs: list[tuple[int, int, str]] = []
    singles: list[tuple[int, str]] = []
    for sz in sorted(by_orig_sz.keys(), key=lambda s: size_rank.get(s, 0)):
        sids = sorted(by_orig_sz[sz], key=lambda sid: (set_cx.get(sid, 0.0), sid))
        lo, hi = 0, len(sids) - 1
        while lo < hi:
            pairs.append((sids[lo], sids[hi], sz))
            lo += 1
            hi -= 1
        if lo == hi:
            singles.append((sids[lo], sz))

    want_cnt: dict[str, int] = defaultdict(int)
    for s in want:
        want_cnt[s] += 1

    new_sz: dict[int, str] = {}
    rem_pairs: list[tuple[int, int, str]] = []
    # 1. Keep matching pairs in their original size when target needs >= 2 of that size
    for s1, s2, sz in pairs:
        if want_cnt[sz] >= 2:
            new_sz[s1] = sz
            new_sz[s2] = sz
            want_cnt[sz] -= 2
        else:
            rem_pairs.append((s1, s2, sz))
    # 2. Assign remaining mirrored pairs to target sizes with >= 2 copies (sorted by size rank!)
    rem_pairs.sort(key=lambda t: size_rank.get(t[2], 0))
    unpaired_sids: list[int] = [sid for sid, _ in singles]
    for s1, s2, _sz in rem_pairs:
        avail_pair_sz = [s for s in sizes if want_cnt[s] >= 2]
        if avail_pair_sz:
            # Pick target size closest in size_rank to original size
            orig_r = size_rank.get(_sz, 0)
            pick_s = min(avail_pair_sz, key=lambda s: (abs(size_rank.get(s, 0) - orig_r), size_rank.get(s, 0)))
            new_sz[s1] = pick_s
            new_sz[s2] = pick_s
            want_cnt[pick_s] -= 2
        else:
            unpaired_sids.extend([s1, s2])
    # 3. Assign any remaining unpaired sets (same greedy size-rank matching as before)
    rem_want = [s for s in sizes for _ in range(want_cnt[s])]
    for sid in sorted(unpaired_sids, key=lambda i: size_rank.get(old[i], 0)):
        if old[sid] in rem_want:
            new_sz[sid] = old[sid]
            rem_want.remove(old[sid])
    for sid in sorted((i for i in old if i not in new_sz), key=lambda i: size_rank.get(old[i], 0)):
        if not rem_want:
            return None
        new_sz[sid] = rem_want.pop(0)

    old_area = sum(polygon_area_mm2(p["vertices"]) for p in layout)
    if old_area <= 1e-6:
        return None
    try:
        new_area = sum(
            polygon_area_mm2(shapes[(new_sz[int(p["set_id"])], str(p["piece_id"]))].tolist())
            for p in layout
        )
    except KeyError:
        return None
    grow = 1.08 * new_area / old_area
    placed_raw: list[tuple[int, str, str, np.ndarray]] = []
    min_x_all = float("inf")
    for p in layout:
        sid = int(p["set_id"])
        sz = str(p["size"])
        pid = str(p["piece_id"])
        nsz = new_sz[sid]
        v = np.asarray(p["vertices"], dtype=np.float64)
        o = shapes[(sz, pid)]
        same = float(np.ptp(v - o, axis=0).max()) <= float(np.ptp(v + o, axis=0).max())
        n = shapes[(nsz, pid)] * (1.0 if same else -1.0)
        half = np.ptp(n, axis=0) / 2.0
        mid = (v.min(axis=0) + v.max(axis=0)) / 2.0
        at = np.array(
            [
                float(mid[0]) * grow,
                min(max(float(mid[1]), float(half[1])), width - float(half[1])),
            ],
            dtype=np.float64,
        )
        placed = n - (n.min(axis=0) + n.max(axis=0)) / 2.0 + at
        min_x_all = min(min_x_all, float(placed[:, 0].min()))
        placed_raw.append((sid, nsz, pid, placed))

    shift_x = -min_x_all if min_x_all < 0.0 else 0.0
    out: list[dict[str, Any]] = []
    for sid, nsz, pid, placed in placed_raw:
        if shift_x > 0.0:
            placed = placed.copy()
            placed[:, 0] += shift_x
        out.append(
            {
                "set_id": sid,
                "size": nsz,
                "piece_id": pid,
                "vertices": placed.tolist(),
            }
        )
    return out


def run_cut_order_plan(
    inp: dict[str, Any],
    direction_mode: str = "free_180",
    max_plies_per_spread: int | None = None,
    max_sets_per_marker: int | None = None,
    max_table_length: float | None = None,
    fast_time_sec: float = 0.85,
    polish_time_sec: float = 3.0,
    piece_angles: dict[str, int] | None = None,
    min_gap_mm: float = 0.0,
    progress_cb: Callable[[str, int, str], None] | None = None,
    live_cb: Callable[[dict[str, Any]], None] | None = None,
    stop_event: threading.Event | None = None,
    seed_base: int | None = None,
    continue_search: bool = False,
    time_budget_sec: float | None = None,
    use_cache: bool = False,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Execute the `manh_nhat` 3-Phase Cut Order Planning Engine (Short-Mix + Adaptive LP
    Shadow-Pricing + 180° Symmetry for free_180 & per_set_one_way + Size-Template Borrowing
    `dress` + `--warm-step` + 3-Strategy HiGHS MILP) and return 3 validated plans."""
    t_start = time.perf_counter()
    t_start_mono = time.monotonic()
    run_id = run_id or f"run_{uuid.uuid4().hex[:10]}"
    run_cancelled = threading.Event()
    min_gap_mm = max(0.0, float(min_gap_mm or 0.0))

    def _emit(phase: str, pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(phase, pct, msg)

    def _stopped() -> bool:
        return stop_event is not None and stop_event.is_set()

    schema_errs = validate_input_schema(inp)
    if schema_errs:
        raise ValueError("File đầu vào không hợp lệ: " + "; ".join(schema_errs))

    W = float(inp["W"])
    order_raw = {str(s): int(q) for s, q in inp["order"].items() if int(q) > 0}
    sizes = sort_sizes(list(order_raw.keys()))
    ord_vec = [order_raw[s] for s in sizes]
    total_order = sum(ord_vec)
    size_areas = _compute_size_areas(inp)
    total_piece_area_all = sum(size_areas[s] * order_raw[s] for s in sizes)
    pcs_per_size: dict[str, int] = defaultdict(int)
    for p in inp["pieces"]:
        sz = str(p["size"])
        if sz in order_raw:
            pcs_per_size[sz] += int(p["quantity"])

    D = len(sizes)
    area_vec = [size_areas[s] for s in sizes]
    pcs_vec = [pcs_per_size[s] for s in sizes]
    set_mm_vec = [area_vec[i] / W for i in range(D)]

    # Exact `manh_nhat/short_mix.py` table-length feasibility check on single sets
    limit_mm = float("inf") if max_table_length is None else float(max_table_length)
    for i, s in enumerate(sizes):
        s_pieces = [p for p in inp["pieces"] if str(p["size"]) == s]
        longest = max(
            (max(x for x, _ in p["vertices"]) - min(x for x, _ in p["vertices"]) for p in s_pieces),
            default=0.0,
        )
        if max(longest, set_mm_vec[i]) > limit_mm + 0.01:
            raise ValueError(
                f"Không thể lập kế hoạch với chiều dài bàn cắt {limit_mm:g} mm: "
                f"chỉ riêng 1 bộ cỡ {s} đã cần tối thiểu {max(longest, set_mm_vec[i]):.1f} mm."
            )

    # Dynamic piece-count & set-count caps (no artificial hard-clamp to 6/8 on small-piece
    # datasets or large user-specified limits; always allow single-set markers regardless of piece count).
    max_pieces_cap = 160 if (max_sets_per_marker is not None and int(max_sets_per_marker) > 6) else 130
    min_pcs = max(1, min(pcs_vec))
    min_set_mm = max(1.0, min(set_mm_vec))
    cap_by_pcs = max(1, max_pieces_cap // min_pcs)
    cap_by_len = max(1, int(limit_mm / min_set_mm)) if max_table_length is not None else total_order

    if max_sets_per_marker is not None:
        effective_max_sets = max(1, min(int(max_sets_per_marker), total_order))
    else:
        auto_sets = min(24, cap_by_pcs)
        effective_max_sets = max(1, min(auto_sets, total_order, cap_by_len))

    # Detect fast unit-test mode vs real `manh_nhat` timed optimization
    fast_test_mode = (
        time_budget_sec is None
        and not continue_search
        and float(fast_time_sec) < 0.5
        and float(polish_time_sec) < 1.2
    )
    if time_budget_sec is not None:
        budget_sec = max(10.0, min(3600.0, float(time_budget_sec)))
    elif fast_test_mode:
        budget_sec = 8.0
    else:
        budget_sec = 60.0

    # Single unified Hard Wall-Clock Deadline (includes setup + search + MILP + validate)
    if fast_test_mode:
        finalization_reserve = 0.5
    elif budget_sec <= 40.0:
        finalization_reserve = 3.2
    elif budget_sec <= 90.0:
        finalization_reserve = 3.6
    else:
        finalization_reserve = 4.0
    hard_deadline = t_start_mono + budget_sec
    dispatch_deadline = hard_deadline - finalization_reserve
    search_budget = max(2.0, dispatch_deadline - t_start_mono)

    def _rem_dispatch() -> float:
        return dispatch_deadline - time.monotonic()

    def _rem_hard() -> float:
        return hard_deadline - time.monotonic()

    def _elapsed_wall() -> float:
        return time.monotonic() - t_start_mono

    # Build candidate universe (supports arbitrary D >= 1 without combinatorial explosion)
    universe_vecs: list[tuple[int, ...]] = []
    seen_u: set[tuple[int, ...]] = set()

    def _try_add_vec(v: tuple[int, ...]) -> bool:
        s_tot = sum(v)
        if s_tot < 1 or s_tot > effective_max_sets:
            return False
        if any(v[i] < 0 or v[i] > ord_vec[i] for i in range(D)):
            return False
        # Always allow single-set markers (s_tot == 1) even if 1 set has > max_pieces_cap pieces
        if s_tot > 1 and sum(v[i] * pcs_vec[i] for i in range(D)) > max_pieces_cap:
            return False
        if s_tot > 1 and sum(v[i] * set_mm_vec[i] for i in range(D)) > limit_mm:
            return False
        if v in seen_u:
            return False
        seen_u.add(v)
        universe_vecs.append(v)
        return True

    enum_max_sets = effective_max_sets
    if D == 1:
        for m_tot in range(1, effective_max_sets + 1):
            _try_add_vec((m_tot,))
    elif D <= 5:
        # Keep full exhaustive enumeration up to m <= 8 for D <= 4 and m <= 4 for D == 5
        enum_max_sets = min(effective_max_sets, 8 if D <= 4 else 4)
        for m_tot in range(1, enum_max_sets + 1):
            for comb in itertools.combinations_with_replacement(range(D), m_tot):
                vl = [0] * D
                for idx in comb:
                    vl[idx] += 1
                _try_add_vec(tuple(vl))
    else:
        # High-D adaptive coverage (D >= 6): balanced 1..2-set base + pairwise sums up to 6 sets
        enum_max_sets = min(effective_max_sets, 2)
        cand_ratios_hd = generate_candidate_ratios(
            inp=inp,
            effective_max_sets=effective_max_sets,
            max_table_length=max_table_length,
            max_pool_size=max(64, D + 36),
            max_pieces_cap=max_pieces_cap,
        )
        base_vecs: list[tuple[int, ...]] = []
        for r in cand_ratios_hd:
            v = tuple(int(r.get(s, 0)) for s in sizes)
            if _try_add_vec(v):
                base_vecs.append(v)
        lp_max_sets = min(effective_max_sets, 6)
        for i in range(len(base_vecs)):
            if len(universe_vecs) >= 420:
                break
            for j in range(i, len(base_vecs)):
                if len(universe_vecs) >= 420:
                    break
                v = tuple(base_vecs[i][k] + base_vecs[j][k] for k in range(D))
                if sum(v) <= lp_max_sets:
                    _try_add_vec(v)

    # Strategic larger-set injection (when effective_max_sets > enum_max_sets for D >= 2):
    # adds ~15-25 order-proportional backbones, GCD multiples & even-symmetric scaled mixes up
    # to hi_sets without blowing up C(D+m-1, m).
    if D >= 2:
        g_ord = _gcd_list(ord_vec)
        gcd_v = tuple(x // g_ord for x in ord_vec)
        _try_add_vec(gcd_v)

        hi_sets = min(effective_max_sets, total_order, cap_by_pcs, cap_by_len)
        if hi_sets > enum_max_sets:
            added_strategic = 0
            max_strategic = 28

            # 1. Exact multiples k * gcd_v
            if sum(gcd_v) > 0:
                k_mult = 2
                while k_mult * sum(gcd_v) <= hi_sets and added_strategic < max_strategic:
                    if _try_add_vec(tuple(k_mult * x for x in gcd_v)):
                        added_strategic += 1
                    k_mult += 1

            # 2. Order-proportional backbones spanning (enum_max_sets + 1 .. hi_sets)
            span_m = list(range(enum_max_sets + 1, hi_sets + 1))
            if len(span_m) > 10:
                # Always include top end, even counts near top, and evenly spaced milestones
                step = max(1, len(span_m) // 8)
                picked_m = sorted(set(span_m[::step] + span_m[-3:]))
            else:
                picked_m = span_m
            for m_t in reversed(picked_m):
                if added_strategic >= max_strategic:
                    break
                v_lr = tuple(_largest_remainder_round([float(x) for x in ord_vec], m_t, ord_vec))
                if _try_add_vec(v_lr):
                    added_strategic += 1

            # 3. Scaled even-symmetric short mixes (e.g. 2*v, 3*v, 4*v of pure/pair/all-ones mixes)
            seed_bases: list[tuple[int, ...]] = [tuple(1 for _ in range(D))]
            for i in range(D):
                seed_bases.append(tuple(1 if k == i else 0 for k in range(D)))
            for i in range(D // 2):
                j = D - 1 - i
                if j != i:
                    seed_bases.append(tuple(1 if k in (i, j) else 0 for k in range(D)))
            for base_v in seed_bases:
                bsum = sum(base_v)
                if bsum <= 0:
                    continue
                for mult in range(2, (hi_sets // bsum) + 1):
                    if added_strategic >= max_strategic:
                        break
                    if mult * bsum <= enum_max_sets:
                        continue
                    if _try_add_vec(tuple(mult * x for x in base_v)):
                        added_strategic += 1
                if added_strategic >= max_strategic:
                    break

    vec_to_rt_all = {
        v: tuple((sizes[i], v[i]) for i in range(D) if v[i] > 0)
        for v in universe_vecs
    }
    rt_to_vec_all = {rt: v for v, rt in vec_to_rt_all.items()}

    # Phase 1 initial queue:
    # - D == 1: all 1..effective_max_sets sorted by set count
    # - 2 <= D <= 4: all 1..3-set mixes + (1,)*D
    # - D == 5: all 1..2-set mixes + (1,)*5
    # - D >= 6: all 1-set + balanced 2-set + (1,)*D
    if D <= 5:
        p1_cap = effective_max_sets if D == 1 else (3 if D <= 4 else 2)
        queue_vecs = sorted(
            (v for v in universe_vecs if sum(v) <= p1_cap),
            key=lambda v: (sum(v), v),
        )
        if D > 1:
            all_ones_v = tuple(1 for _ in range(D))
            if all_ones_v in seen_u and all_ones_v not in queue_vecs:
                queue_vecs.append(all_ones_v)
    else:
        queue_vecs = sorted(
            (v for v in universe_vecs if sum(v) <= 2),
            key=lambda v: (sum(v), v),
        )[: max(48, D * 3)]
        all_ones_v = tuple(1 for _ in range(D))
        if all_ones_v in seen_u and all_ones_v not in queue_vecs:
            queue_vecs.append(all_ones_v)

    ones_vecs = [v for v in universe_vecs if sum(v) == 1]
    ones_rts = [vec_to_rt_all[v] for v in ones_vecs]

    def _vec_pieces(v: tuple[int, ...]) -> int:
        return sum(v[i] * pcs_vec[i] for i in range(D))

    # Exact `manh_nhat` symmetry classification (free_180 even piece counts + per_set_one_way even sets)
    has_odd_qty_size = {
        s: any(int(p["quantity"]) % 2 != 0 for p in inp["pieces"] if str(p["size"]) == s)
        for s in sizes
    }
    if direction_mode == "per_set_one_way":
        has_odd_qty_size = {s: True for s in sizes}
    odd_qty_vec = [has_odd_qty_size[s] for s in sizes]
    sym_allowed_glob = direction_mode in ("free_180", "per_set_one_way") and (not piece_angles)

    def _kind(v: tuple[int, ...]) -> tuple[int, bool]:
        is_sym = sym_allowed_glob and all((v[i] % 2 == 0) or (not odd_qty_vec[i]) for i in range(D))
        return (sum(v), is_sym)

    def _probing(v: tuple[int, ...]) -> bool:
        return (D >= 5) or _kind(v)[1]

    # Exact `manh_nhat/short_mix.py` size-template borrowing (`dress`) setup
    shapes_np = {(str(p["size"]), str(p["id"])): np.asarray(p["vertices"], dtype=np.float64) for p in inp["pieces"]}
    size_catalogs = {
        s: sorted((str(p["id"]), int(p["quantity"])) for p in inp["pieces"] if str(p["size"]) == s)
        for s in sizes
    }
    can_dress = (
        D > 1
        and direction_mode == "free_180"
        and not piece_angles
        and min_gap_mm <= 0.0
        and all(size_catalogs[s] == size_catalogs[sizes[0]] for s in sizes)
    )

    pattern_hash = compute_pattern_hash(inp)
    inp_str = json.dumps(inp, separators=(",", ":"))
    cpu = get_cpu_count()
    orch_client = get_orchestrator_client()
    cluster_ex: HttpClusterExecutor | None = None
    cluster_p50_overhead = 1.0
    if orch_client is not None:
        orch_h = orch_client.get_health(max_age_sec=3.0) or {}
        total_slots = max(1, int(orch_h.get("total_max_threads") or orch_client.total_threads() or 1))
        cluster_p50_overhead = float(orch_h.get("p50_overhead_sec") or 1.0)
    else:
        worker_urls = get_cluster_workers()
        total_slots = cpu
        if worker_urls:
            local_ex = LocalExecutor(bin_path=str(FINALS_NEST_BIN), max_concurrent=cpu, threads_per_job=1)
            cluster_ex = HttpClusterExecutor(worker_urls, local_fallback=local_ex, include_local=True)
            remote_slots = sum(cluster_ex._cap.values())
            total_slots = max(cpu, cpu + remote_slots)

    # Also seed the 4-set even symmetric mixes right into Wave 1 on wide clusters (>= 24T):
    # they fit in the SAME 1st parallel wave (~5s) with zero wall-clock penalty and immediately
    # surface the 10 strongest Kaggle-champion 4-set symmetric mixes (S4, M2·L2, S2·XL2, etc.)!
    if (
        not fast_test_mode
        and total_slots >= 24
        and 2 <= D <= 4
        and sym_allowed_glob
        and effective_max_sets >= 4
    ):
        for v in universe_vecs:
            if sum(v) == 4 and _kind(v)[1] and v not in queue_vecs:
                queue_vecs.append(v)

    pool_best: dict[tuple[tuple[str, int], ...], dict[str, Any]] = {}
    runs_count: dict[tuple[tuple[str, int], ...], int] = {}

    init_queue_vecs: list[tuple[int, ...]] = []
    if use_cache:
        for v in queue_vecs:
            rt = vec_to_rt_all[v]
            hit = get_cached_marker(
                inp,
                pattern_hash,
                dict(rt),
                direction_mode=direction_mode,
                piece_angles=piece_angles,
                min_gap_mm=min_gap_mm,
            )
            if hit is not None:
                pool_best[rt] = hit
                runs_count[rt] = 1
            else:
                init_queue_vecs.append(v)
        for v, rt in vec_to_rt_all.items():
            if rt not in pool_best:
                hit = get_cached_marker(
                    inp,
                    pattern_hash,
                    dict(rt),
                    direction_mode=direction_mode,
                    piece_angles=piece_angles,
                    min_gap_mm=min_gap_mm,
                )
                if hit is not None:
                    pool_best[rt] = hit
                    runs_count[rt] = 1
    else:
        init_queue_vecs = list(queue_vecs)

    # Wave-1 full-cluster saturation (#2): when wide clusters (>= 16T, e.g. 68T) have spare
    # idle slots right at t = 0s, fill them immediately with a 2nd independent seed for
    # multi-set mixes (4-set even-sym first, then 2-set even-sym, then 3-set/2-set).
    # Zero extra wall-clock time; cuts Phase-1 LP-pricing seed variance dramatically!
    if not fast_test_mode and total_slots >= 16 and 0 < len(init_queue_vecs) < total_slots:
        spare = total_slots - len(init_queue_vecs)
        multi_cands = [v for v in init_queue_vecs if sum(v) >= 2]
        if not multi_cands:
            multi_cands = list(init_queue_vecs)
        multi_cands.sort(
            key=lambda v: (
                0 if (_kind(v)[1] and sum(v) >= 4) else (1 if _kind(v)[1] else 2),
                -sum(v),
                v,
            )
        )
        extra_wave1: list[tuple[int, ...]] = []
        round_cap = 2 if D == 1 else 1
        for _ in range(round_cap):
            for v in multi_cands:
                if len(extra_wave1) >= spare:
                    break
                extra_wave1.append(v)
            if len(extra_wave1) >= spare:
                break
        init_queue_vecs.extend(extra_wave1)

    seed_eff = int(seed_base) if seed_base is not None else (int(time.time() * 1000) % 100000)

    # Cluster-aware `base_t` scaling:
    # - Small machines (< 16T): exact `manh_nhat/short_mix.py` formula
    # - Large clusters (>= 16T, e.g. 68T): keep Wave 1 lean (~4-10s) so 70%+ of budget powers deep Phase 3!
    if fast_test_mode:
        base_t = max(0.30, float(fast_time_sec))
    elif total_slots >= 16:
        base_t = min(
            max(3.5, 0.08 * search_budget),
            10.0,
            max(1.5, 0.22 * search_budget * total_slots / max(1, len(init_queue_vecs))),
        )
    else:
        base_t = min(6.0, max(1.2, 0.30 * search_budget * total_slots / max(1, len(init_queue_vecs))))

    def _fits_rt(rt: tuple[tuple[str, int], ...]) -> bool:
        return rt in pool_best and float(pool_best[rt]["length_mm"]) <= limit_mm + 0.005

    def _parts_vec(v: tuple[int, ...]) -> tuple[float, tuple[int, ...], tuple[int, ...]] | None:
        found: tuple[float, tuple[int, ...], tuple[int, ...]] | None = None
        for a_rt, a_res in pool_best.items():
            a_v = rt_to_vec_all.get(a_rt)
            if a_v is None:
                continue
            b_v = tuple(v[i] - a_v[i] for i in range(D))
            if min(b_v) < 0:
                continue
            b_rt = vec_to_rt_all.get(b_v)
            if b_rt is not None and b_rt in pool_best:
                cand_L = float(a_res["length_mm"]) + float(pool_best[b_rt]["length_mm"])
                if found is None or cand_L < found[0]:
                    found = (cand_L, a_v, b_v)
        return found

    # Live optimization observer state (low-overhead throttled updates piggybacked on status poll)
    live_history: list[dict[str, float]] = []
    live_best_state: dict[str, Any] = {
        "phase_code": "phase_1",
        "phase_label": "Pha 1: Khởi động phối cỡ ngắn",
        "elapsed_sec": 0.0,
        "budget_sec": round(budget_sec, 1),
        "jobs_completed": 0,
        "active_jobs": 0,
        "mixes_tested": len(pool_best),
        "valid_mixes": 0,
        "best_efficiency_pct": None,
        "best_fabric_m": None,
        "best_waste_m": None,
        "best_num_markers": None,
        "best_markers_preview": [],
        "history": live_history,
    }
    last_live_eval_t = 0.0
    last_best_eff = -1.0
    live_milp_rts: set[tuple[tuple[str, int], ...]] = set()
    last_live_sol_plies: dict[tuple[tuple[str, int], ...], int] | None = None

    def _emit_live(phase_code: str, phase_label: str, jobs_done: int, n_active: int, force_eval: bool = False) -> None:
        nonlocal last_live_eval_t, last_best_eff, last_live_sol_plies
        now = time.perf_counter()
        el = now - t_start
        done_rts_now = [rt for rt in pool_best if _fits_rt(rt)]
        live_best_state["phase_code"] = phase_code
        live_best_state["phase_label"] = phase_label
        live_best_state["elapsed_sec"] = round(el, 1)
        live_best_state["jobs_completed"] = jobs_done
        live_best_state["active_jobs"] = n_active
        live_best_state["mixes_tested"] = len(pool_best)
        live_best_state["valid_mixes"] = len(done_rts_now)

        # Compute exact current best cutting plan KPIs at most once per ~1.1s (tiny <20ms HiGHS MILP!)
        if (force_eval or (now - last_live_eval_t) >= 1.1) and all(rt in pool_best and _fits_rt(rt) for rt in ones_rts):
            last_live_eval_t = now
            try:
                cand_rts = list(done_rts_now)
                cand_vecs = [[dict(rt).get(s, 0) for s in sizes] for rt in cand_rts]
                cand_lens = [float(pool_best[rt]["length_mm"]) for rt in cand_rts]
                if len(cand_rts) > 40:
                    lp_q = linprog(
                        np.array(cand_lens, dtype=np.float64),
                        A_eq=np.array(cand_vecs, dtype=np.float64).T,
                        b_eq=np.array(ord_vec, dtype=np.float64),
                        method="highs",
                    )
                    if lp_q.status == 0 and lp_q.eqlin is not None and lp_q.eqlin.marginals is not None:
                        pr_q = np.asarray(lp_q.eqlin.marginals, dtype=np.float64)
                        if float(np.sum(pr_q)) < 0.0:
                            pr_q = -pr_q
                        idxs_q = sorted(
                            range(len(cand_rts)),
                            key=lambda i: (
                                sum(cand_vecs[i]) > 1,
                                cand_lens[i] / max(float(np.dot(pr_q, cand_vecs[i])), 1e-9),
                            ),
                        )[:40]
                        cand_rts = [cand_rts[i] for i in idxs_q]
                        cand_vecs = [cand_vecs[i] for i in idxs_q]
                        cand_lens = [cand_lens[i] for i in idxs_q]
                L_q = np.array(cand_lens, dtype=np.float64)
                sol_q = _solve_milp_instance(
                    sizes,
                    ord_vec,
                    cand_vecs,
                    cand_lens,
                    cost_p=L_q,
                    cost_y=np.full(len(cand_rts), 2.0, dtype=np.float64),
                    time_limit=0.18,
                    mip_rel_gap=1e-3,
                )
                if sol_q is not None:
                    q_plies, q_fab_mm, q_nm = sol_q
                    q_eff = (total_piece_area_all / max(q_fab_mm * W, 1.0)) * 100.0
                    q_fab_m = q_fab_mm / 1000.0
                    q_waste_m = max(0.0, q_fab_m - (total_piece_area_all / W) / 1000.0)
                    # Keep monotonically non-decreasing best observer readout
                    if q_eff >= last_best_eff - 1e-4:
                        live_milp_rts.clear()
                        new_live_map: dict[tuple[tuple[str, int], ...], int] = {}
                        for k_i, pl in enumerate(q_plies):
                            if pl > 0:
                                live_milp_rts.add(cand_rts[k_i])
                                new_live_map[cand_rts[k_i]] = int(pl)
                        last_live_sol_plies = new_live_map
                        previews = []
                        for k_i, pl in sorted(
                            ((i, p) for i, p in enumerate(q_plies) if p > 0),
                            key=lambda x: -(x[1] * cand_lens[x[0]]),
                        )[:6]:
                            r_tag = "·".join(f"{s}{c}" for s, c in cand_rts[k_i])
                            previews.append(f"{r_tag} ×{pl}")
                        live_best_state["best_efficiency_pct"] = round(q_eff, 2)
                        live_best_state["best_fabric_m"] = round(q_fab_m, 2)
                        live_best_state["best_waste_m"] = round(q_waste_m, 2)
                        live_best_state["best_num_markers"] = int(q_nm)
                        live_best_state["best_markers_preview"] = previews
                        if q_eff > last_best_eff + 0.01 or not live_history:
                            last_best_eff = q_eff
                            live_history.append(
                                {
                                    "t": round(el, 1),
                                    "eff": round(q_eff, 2),
                                    "fab": round(q_fab_m, 2),
                                }
                            )
                            if len(live_history) > 40:
                                del live_history[1 : len(live_history) - 39]
            except Exception:
                pass

        if live_cb is not None:
            live_cb(
                {
                    **live_best_state,
                    "best_markers_preview": list(live_best_state["best_markers_preview"]),
                    "history": list(live_history),
                }
            )

    # ------------------------------------------------------------------
    # MAIN `manh_nhat/short_mix.py` 3-PHASE BARRIER-FREE SEARCH LOOP
    # Phase 1: Initial short mixes (`--profile fast_fail --symmetry on`)
    # Phase 2: Adaptive LP Shadow-Price Column Generation + `unseen_hope`
    # Phase 3 (from 55% of budget): Deep focus + `dress()` template transfer
    #          (`--warm-step 0.01`) + fresh `--symmetry on` + warm (`0.0015`)
    # ------------------------------------------------------------------
    _emit(
        "phase_a",
        10,
        f"Pha 1: Khởi động {len(init_queue_vecs)} phối cỡ ngắn trên {total_slots} luồng...",
    )
    _emit_live("phase_1", "Pha 1: Khởi động phối cỡ ngắn", 0, 0, force_eval=False)

    def _left() -> float:
        return _rem_dispatch()

    busy_count: dict[tuple[tuple[str, int], ...], int] = defaultdict(int)
    deep_runs: dict[tuple[tuple[str, int], ...], int] = {}
    gain_map: dict[tuple[int, bool], list[float]] = {}
    probes_map: dict[tuple[int, bool], int] = {}
    expected_map: dict[tuple[tuple[str, int], ...], float] = {}
    worn_templates: set[tuple[tuple[int, ...], tuple[int, ...], float]] = set()
    seed_seq = 0
    deep_seq = 0
    jobs_done = 0
    pool_ver = 0
    cached_lp_ver = -1
    cached_lp_data: tuple[list[tuple[tuple[str, int], ...]], np.ndarray, np.ndarray | None, float] | None = None
    # Cluster-aware Phase 2 -> Phase 3 transition:
    # - 4..8T laptop: exact `manh_nhat` 0.55
    # - 16..20T cluster: 0.40
    # - >=21T cluster (e.g. 68T): 0.25..0.30 (1,000-5,000 core-s exploration already done -> devote 70-75% to DEEP waves!)
    if total_slots >= 21:
        final_from = 0.25 if search_budget >= 120.0 else 0.30
    elif total_slots >= 12:
        final_from = 0.40
    else:
        final_from = 0.55
    template_turn = 1
    is_wide_cluster = total_slots >= 16
    cluster_tail_margin = max(1.2, min(4.5, cluster_p50_overhead + 0.5)) if is_wide_cluster else 0.5
    max_par_per_mix = max(2, total_slots // 4)

    def _unseen_hope(v: tuple[int, ...]) -> float:
        k = _kind(v)
        if not _probing(v):
            return 0.008
        every = [g for vals in gain_map.values() for g in vals]
        if len(every) < 2:
            return 0.03 if sum(probes_map.values()) < 2 else 0.008
        seen_g = gain_map.get(k, [])
        return max(0.004, min(0.05, float(np.mean(seen_g or every)) + 0.004))

    def _warm_layout_for(rt: tuple[tuple[str, int], ...], v_t: tuple[int, ...]) -> list[dict[str, Any]]:
        """Prefer exact 180°-symmetric Stage-2 snapshot for symmetric mixes (Idea 2)."""
        res_r = pool_best[rt]
        if _kind(v_t)[1] and res_r.get("sym_placements"):
            return res_r["sym_placements"]
        return res_r["placements"]

    def _pick_template(dst_v: tuple[int, ...]) -> list[dict[str, Any]] | None:
        if not can_dress or sum(dst_v) < 2:
            return None
        dst_sym = _kind(dst_v)[1]
        found: list[tuple[float, tuple[int, ...], tuple[tuple[str, int], ...]]] = []
        for q_rt, q_res in pool_best.items():
            q_v = rt_to_vec_all.get(q_rt)
            if q_v is None or q_v == dst_v or sum(q_v) != sum(dst_v):
                continue
            q_len = float(q_res["length_mm"])
            if (dst_v, q_v, q_len) in worn_templates:
                continue
            far = sum(abs(a - b) for a, b in zip(q_v, dst_v)) / 2.0
            sym_bonus = 0.002 if (dst_sym and q_res.get("sym_placements")) else 0.0
            score_t = float(sum(q_v[i] * set_mm_vec[i] for i in range(D))) / max(q_len, 1.0) - 0.004 * far + sym_bonus
            found.append((score_t, q_v, q_rt))
        if not found:
            return None
        _, best_qv, best_qrt = max(found, key=lambda x: x[0])
        worn_templates.add((dst_v, best_qv, float(pool_best[best_qrt]["length_mm"])))
        src_pls = (
            pool_best[best_qrt]["sym_placements"]
            if (dst_sym and pool_best[best_qrt].get("sym_placements"))
            else pool_best[best_qrt]["placements"]
        )
        return _dress_layout_for_mix(src_pls, shapes_np, sizes, dst_v, W)

    def _pick_focused_basis_job(
        done_rts: list[tuple[tuple[str, int], ...]],
        prices: np.ndarray,
        lp_x: np.ndarray | None,
        lp_obj: float,
        in_phase3: bool,
    ) -> tuple[tuple[tuple[str, int], ...], float, list[list[dict[str, Any]]] | None, float | None, str] | None:
        nonlocal deep_seq
        # Dynamic tail margin derived from real cluster p50 overhead (~1.5s when fast, higher when laggy)
        pad_tail = cluster_tail_margin if (in_phase3 and is_wide_cluster and search_budget >= 20.0) else 0.6
        rem = _rem_dispatch() - pad_tail
        if rem < 0.9:
            return None

        # Compute exact LP fabric share per done mix so high-impact winners get the lion's share of deep seeds
        lp_share: dict[tuple[tuple[str, int], ...], float] = {}
        if lp_x is not None and lp_obj > 1.0:
            for idx_b, x_val in enumerate(lp_x):
                xv = float(x_val)
                if xv > 1e-4:
                    rt_b = done_rts[idx_b]
                    lp_share[rt_b] = (float(pool_best[rt_b]["length_mm"]) * xv) / lp_obj

        rc_map: dict[tuple[tuple[str, int], ...], float] = {}
        for rt in done_rts:
            w = max(1.0, float(np.dot(prices, rt_to_vec_all[rt])))
            rc_map[rt] = (float(pool_best[rt]["length_mm"]) - w) / w

        # On wide clusters (>= 16T), lock focus strictly to the Top-K real contenders (LP basis +
        # current MILP winners + closest runner-ups) instead of diluting 68 threads across 100+ losing mixes!
        if is_wide_cluster:
            k_focus = min(len(done_rts), max(8, min(14, total_slots // 4)))
            focus_set: set[tuple[tuple[str, int], ...]] = set(lp_share.keys()) | (live_milp_rts & set(done_rts))
            ranked_rc = sorted(done_rts, key=lambda rt: (rc_map[rt], rt_to_vec_all[rt]))
            for rt in ranked_rc:
                if len(focus_set) >= k_focus:
                    break
                focus_set.add(rt)
            pool_cands = list(focus_set)
        else:
            pool_cands = done_rts

        def _cap_for(rt: tuple[tuple[str, int], ...]) -> int:
            if not is_wide_cluster:
                return max_par_per_mix
            sh = lp_share.get(rt, 0.0)
            if sh >= 0.15:
                return max(6, total_slots // 4)
            if sh > 0.0 or rt in live_milp_rts:
                return max(4, total_slots // 6)
            return max(2, total_slots // 12)

        rest = [rt for rt in pool_cands if busy_count[rt] < _cap_for(rt)]
        if not rest:
            rest = [rt for rt in done_rts if busy_count[rt] < max_par_per_mix]
        if not rest:
            return None

        def _focus_score(rt: tuple[tuple[str, int], ...]) -> tuple[float, tuple[int, ...]]:
            sh = lp_share.get(rt, 0.0)
            cnt = deep_runs.get(rt, 0) + busy_count[rt]
            if is_wide_cluster:
                if sh >= 0.15:
                    bonus, pen = -0.0080, 0.0006
                elif sh > 0.0 or rt in live_milp_rts:
                    bonus, pen = -0.0040, 0.0010
                else:
                    bonus, pen = 0.0, 0.0018
                return (rc_map[rt] + bonus + pen * cnt, rt_to_vec_all[rt])
            return (rc_map[rt] + 0.0025 * cnt, rt_to_vec_all[rt])

        chosen_rt = min(rest, key=_focus_score)
        d_cnt = deep_runs.get(chosen_rt, 0) + 1
        deep_runs[chosen_rt] = d_cnt
        deep_seq += 1
        v_ch = rt_to_vec_all[chosen_rt]
        n_pcs = _vec_pieces(v_ch)

        if not in_phase3:
            # Overflow spare Phase-2 threads onto basis contenders with medium duration
            t_job = min(rem, max(4.0, base_t * 2.0) * max(0.7, min(1.3, n_pcs / 55.0)))
        elif is_wide_cluster:
            # 86T DEEP WAVE SCHEDULER (deadline-clamped: NO 12s floor when rem is small!)
            pcs_scale = max(0.82, min(1.18, n_pcs / 60.0))
            if rem <= 52.0:
                if rem >= 22.0 and (deep_seq % 4 == 0):
                    t_job = min(rem, max(8.0, rem * 0.45 * pcs_scale))
                else:
                    t_job = min(rem, max(0.8, rem * 0.92))
            else:
                wave_base = min(150.0, max(35.0, rem * 0.46))
                if deep_seq % 4 == 0:
                    t_job = min(rem, max(20.0, wave_base * 0.55 * pcs_scale))
                else:
                    t_job = min(rem, wave_base * pcs_scale)
        else:
            t_job = min(
                rem,
                max(5.0, 0.13 * search_budget) * max(0.6, min(1.5, n_pcs / 60.0)),
            )

        t_job = min(t_job, max(0.0, _rem_dispatch() - pad_tail))
        if t_job < 0.8:
            return None

        prof = "balanced" if (in_phase3 and d_cnt % 6 == 5) else "fast_fail"
        if d_cnt % 3 == template_turn:
            dressed_pls = _pick_template(v_ch)
            if dressed_pls is not None:
                return chosen_rt, t_job, [dressed_pls], 0.01, "fast_fail"
        if d_cnt % 3 == 0:
            return chosen_rt, t_job, [_warm_layout_for(chosen_rt, v_ch)], 0.0015, prof
        if (
            in_phase3
            and direction_mode == "per_set_one_way"
            and not _kind(v_ch)[1]
            and d_cnt % 5 == 4
        ):
            prof = "all_zero"
        return chosen_rt, t_job, None, None, prof

    def _pick_next_job() -> tuple[tuple[tuple[str, int], ...], float, list[list[dict[str, Any]]] | None, float | None, str] | None:
        while init_queue_vecs:
            v = init_queue_vecs.pop(0)
            rt = vec_to_rt_all[v]
            rem_d = _rem_dispatch()
            if not fast_test_mode and sum(v) > 1 and rem_d < 1.5:
                continue
            n_pcs = _vec_pieces(v)
            if fast_test_mode:
                t_job = base_t
            else:
                t_job = min(max(0.6, rem_d - 0.8), base_t * max(0.5, min(1.6, n_pcs / 45.0)))
            return rt, max(0.5, t_job), None, None, "fast_fail"

        if fast_test_mode or _stopped():
            return None

        # Squeeze any 1-set mix that still exceeds table length before LP pricing
        short_ones = [rt for rt in ones_rts if busy_count[rt] == 0 and not _fits_rt(rt)]
        if short_ones:
            rem_d = _rem_dispatch()
            if rem_d < 0.8:
                return None
            rt = min(short_ones, key=lambda r: runs_count.get(r, 0))
            nr = runs_count.get(rt, 0)
            t_job = min(max(0.5, rem_d - 0.5), base_t * (2 + nr))
            if t_job < 0.5:
                return None
            if rt in pool_best and nr % 2 == 1:
                return rt, t_job, [pool_best[rt]["placements"]], 0.0015, "fast_fail"
            return rt, t_job, None, None, "fast_fail"

        if _rem_dispatch() < 1.5:
            return None

        nonlocal cached_lp_ver, cached_lp_data
        if cached_lp_ver == pool_ver and cached_lp_data is not None:
            done_rts, prices, lp_x, lp_obj = cached_lp_data
        else:
            done_rts = [rt for rt in pool_best if _fits_rt(rt)]
            if not done_rts:
                return None
            done_vecs = [rt_to_vec_all[rt] for rt in done_rts]
            lp_res = linprog(
                np.array([float(pool_best[rt]["length_mm"]) for rt in done_rts], dtype=np.float64),
                A_eq=np.array(done_vecs, dtype=np.float64).T,
                b_eq=np.array(ord_vec, dtype=np.float64),
                method="highs",
            )
            if lp_res.status != 0 or lp_res.eqlin is None or lp_res.eqlin.marginals is None:
                return None
            prices = np.asarray(lp_res.eqlin.marginals, dtype=np.float64)
            if float(np.sum(prices)) < 0.0:
                prices = -prices
            lp_x = lp_res.x
            lp_obj = float(lp_res.fun) if lp_res.fun is not None else 0.0
            cached_lp_ver = pool_ver
            cached_lp_data = (done_rts, prices, lp_x, lp_obj)

        elapsed_loop = _elapsed_wall()

        # Phase 3: Deep Focused Basis Waves (with `dress()` template transfer + fresh `--symmetry on` + warm `0.0015`)
        if elapsed_loop > final_from * search_budget:
            return _pick_focused_basis_job(done_rts, prices, lp_x, lp_obj, in_phase3=True)

        # Phase 2: Adaptive LP Shadow-Price Column Generation + `unseen_hope`
        done_by_size_desc = sorted(
            ((rt_to_vec_all[rt], float(pool_best[rt]["length_mm"])) for rt in pool_best if rt in rt_to_vec_all),
            key=lambda t: (-sum(t[0]), t[1]),
        )

        def _greedy_len_est(v: tuple[int, ...]) -> float | None:
            rem_v = list(v)
            tot_l = 0.0
            for dv, dl in done_by_size_desc:
                if sum(dv) == 0:
                    continue
                k_take = min(rem_v[i] // dv[i] for i in range(D) if dv[i] > 0)
                if k_take > 0:
                    tot_l += k_take * dl
                    for i in range(D):
                        rem_v[i] -= k_take * dv[i]
                    if all(x == 0 for x in rem_v):
                        return tot_l
            return None

        choice: tuple[float, tuple[int, ...], tuple[tuple[str, int], ...]] | None = None
        for v in universe_vecs:
            rt = vec_to_rt_all[v]
            if busy_count[rt] > 0:
                continue
            n_r = runs_count.get(rt, 0)
            if rt in pool_best:
                length_est = float(pool_best[rt]["length_mm"])
                hope = 0.02 / ((1 + n_r) ** 0.6)
            else:
                p_ab = _parts_vec(v)
                if p_ab is not None:
                    length_est = p_ab[0]
                else:
                    g_est = _greedy_len_est(v)
                    if g_est is None:
                        continue
                    length_est = g_est
                hope = _unseen_hope(v)
            if length_est * 0.97 > limit_mm:
                continue
            worth = float(np.dot(prices, v))
            score = (length_est - worth) / max(worth, 1.0) - hope
            if choice is None or (score, v) < (choice[0], choice[1]):
                choice = (score, v, rt)

        # On wide clusters (>= 16T), avoid burning dozens of threads on poor high-reduced-cost mixes (> +1.5%):
        # once all genuinely promising candidates are busy, divert spare threads to Top-K basis contenders!
        min_explore_floor = min(len(universe_vecs), max(40, len(queue_vecs) + 6))
        if choice is None or (is_wide_cluster and choice[0] > 0.015 and len(pool_best) >= min_explore_floor):
            return _pick_focused_basis_job(done_rts, prices, lp_x, lp_obj, in_phase3=False)

        _, v_ch, chosen_rt = choice
        n_r = runs_count.get(chosen_rt, 0)
        n_pcs = _vec_pieces(v_ch)
        if is_wide_cluster:
            # Keep Phase 2 screening probes crisp (<= 8s on 60s run) so all 86T enter Phase 3 deep waves on time!
            p2_max = min(max(6.5, 0.12 * search_budget), 18.0)
            t_cap_p2 = min(_rem_dispatch() - cluster_tail_margin, max(2.0, search_budget * final_from - elapsed_loop + 3.0), p2_max)
        else:
            t_cap_p2 = _rem_dispatch() - 0.6
        t_job = min(
            max(0.8, t_cap_p2),
            max(2.0, base_t * 1.3) * max(0.6, n_pcs / 50.0) * (1.0 + 0.35 * n_r),
        )
        t_job = min(t_job, max(0.0, _rem_dispatch() - (cluster_tail_margin if is_wide_cluster else 0.6)))
        if t_job < 0.8:
            return None
        if chosen_rt in pool_best:
            if n_r % 3 != 0:
                return chosen_rt, t_job, [_warm_layout_for(chosen_rt, v_ch)], 0.0015, "fast_fail"
            return chosen_rt, t_job, None, None, "fast_fail"
        p_ab = _parts_vec(v_ch)
        if p_ab is None or _probing(v_ch):
            if p_ab is not None:
                k_v = _kind(v_ch)
                probes_map[k_v] = probes_map.get(k_v, 0) + 1
                expected_map[chosen_rt] = p_ab[0]
            return chosen_rt, t_job, None, None, "fast_fail"
        a_rt, b_rt = vec_to_rt_all[p_ab[1]], vec_to_rt_all[p_ab[2]]
        return chosen_rt, t_job, [pool_best[a_rt]["placements"], pool_best[b_rt]["placements"]], 0.0015, "fast_fail"

    active_futs: dict[Any, tuple[tuple[str, int], ...]] = {}
    pool_exec = ThreadPoolExecutor(max_workers=max(1, total_slots))
    try:
        while True:
            while len(active_futs) < total_slots and not _stopped():
                if not init_queue_vecs and (fast_test_mode or _rem_dispatch() <= 1.5):
                    break
                nxt = _pick_next_job()
                if nxt is None:
                    break
                rt, t_job, st_blocks, ws_val, prof_name = nxt
                rem_now = _rem_dispatch()
                if not fast_test_mode and rem_now < 0.9 and sum(c for _, c in rt) > 1:
                    break
                job_max_wall = None if fast_test_mode else max(1.5, rem_now + 0.3)
                seed_seq += 1
                busy_count[rt] += 1
                fut = pool_exec.submit(
                    nest_one_marker_direct,
                    inp,
                    inp_str,
                    pattern_hash,
                    dict(rt),
                    direction_mode,
                    t_job,
                    1,
                    seed_eff * 1000 + seed_seq,
                    piece_angles,
                    st_blocks,
                    "fast",
                    use_cache,
                    cluster_ex,
                    orch_client,
                    prof_name,
                    "on",
                    min_gap_mm,
                    ws_val,
                    None,
                    run_id,
                    job_max_wall,
                    run_cancelled,
                )
                active_futs[fut] = rt

            all_ones_ready = all(rt in pool_best and _fits_rt(rt) for rt in ones_rts)
            if _stopped():
                break
            if not fast_test_mode and _rem_dispatch() <= 0.0 and all_ones_ready:
                break
            if not fast_test_mode and _rem_hard() <= 1.2:
                break
            if not active_futs:
                break

            wait_timeout = 0.25 if fast_test_mode else min(0.35, max(0.05, _rem_dispatch()))
            done_set, _ = wait(active_futs.keys(), timeout=wait_timeout, return_when=FIRST_COMPLETED)

            improved_any = False
            for fut in done_set:
                rt = active_futs.pop(fut)
                busy_count[rt] = max(0, busy_count[rt] - 1)
                runs_count[rt] = runs_count.get(rt, 0) + 1
                jobs_done += 1
                try:
                    res = fut.result()
                except Exception:
                    res = None
                if res is not None:
                    res_len = float(res["length_mm"])
                    if rt in expected_map:
                        e_val = expected_map.pop(rt)
                        v_r = rt_to_vec_all.get(rt)
                        if v_r is not None and e_val > 1e-6:
                            gain_map.setdefault(_kind(v_r), []).append((e_val - res_len) / e_val)
                    if rt not in pool_best or res_len < float(pool_best[rt]["length_mm"]):
                        # Preserve latest symmetric snapshot if the new winner lacked one (rare fallback)
                        if not res.get("sym_placements") and rt in pool_best and pool_best[rt].get("sym_placements"):
                            res["sym_placements"] = pool_best[rt]["sym_placements"]
                        pool_best[rt] = res
                        pool_ver += 1
                        improved_any = True

            all_ones_ready = all(rt in pool_best and _fits_rt(rt) for rt in ones_rts)
            if _stopped():
                break
            if not fast_test_mode and _rem_dispatch() <= 0.0 and all_ones_ready:
                break
            if not fast_test_mode and _rem_hard() <= 1.2:
                break

            # Compute phase & smooth percentage (10% -> 88%) and push lightweight live observer snapshot
            el_loop = _elapsed_wall()
            if init_queue_vecs:
                p_code = "phase_1"
                p_label = "Pha 1: Phối cỡ ngắn (1–3 bộ)"
            elif el_loop > final_from * search_budget:
                p_code = "phase_3"
                p_label = "Pha 3: Tinh chỉnh sâu & Mượn khuôn"
            else:
                p_code = "phase_2"
                p_label = "Pha 2: Định giá LP & Mở rộng phối cỡ"
            pct_now = min(88, max(10, int(10 + 78 * min(1.0, el_loop / max(search_budget, 1.0)))))
            best_eff_txt = (
                f" · Tốt nhất: {live_best_state['best_efficiency_pct']:.2f}% ({live_best_state['best_fabric_m']:.2f} m)"
                if live_best_state["best_efficiency_pct"] is not None
                else ""
            )
            _emit(
                "phase_a" if p_code == "phase_1" else ("phase_c" if p_code == "phase_3" else "phase_b"),
                pct_now,
                f"{p_label} ({len(pool_best)} phối cỡ · {jobs_done} lượt){best_eff_txt}",
            )
            _emit_live(
                p_code,
                p_label,
                jobs_done,
                len(active_futs),
                force_eval=(improved_any and live_best_state["best_efficiency_pct"] is None),
            )
    finally:
        run_cancelled.set()
        has_inflight = bool(active_futs)
        pool_exec.shutdown(wait=False, cancel_futures=True)
        if orch_client is not None and (has_inflight or _stopped()):
            orch_client.cancel_run(run_id, timeout=0.45)

    # Emergency feasibility safety net: ensure every active 1-set mix exists even if all
    # cluster nodes failed at t=0 or user pressed Stop during the very first second.
    missing_ones = [rt for rt in ones_rts if rt not in pool_best or not _fits_rt(rt)]
    if missing_ones:
        for idx_m, rt in enumerate(missing_ones):
            rd = dict(rt)
            rem_em = _rem_hard() - 1.0
            em_res = None
            if not _stopped() and rem_em > 0.8:
                per_t = min(1.5, max(0.4, rem_em / max(1, len(missing_ones) - idx_m)))
                em_res = nest_one_marker_direct(
                    inp,
                    inp_str,
                    pattern_hash,
                    rd,
                    direction_mode,
                    time_sec=max(0.35, per_t - 0.3),
                    threads=1,
                    seed=seed_eff * 1000 + 990 + idx_m,
                    piece_angles=piece_angles,
                    quality="fast",
                    use_cache=False,
                    cluster_ex=None,
                    orch_client=None,
                    profile="fast_fail",
                    symmetry="on",
                    min_gap_mm=min_gap_mm,
                    max_wall_sec=per_t,
                )
            if em_res is None or (max_table_length is not None and float(em_res["length_mm"]) > max_table_length + EPS):
                items_em = _build_items_for_ratio(inp, rd)
                em_res = _deterministic_shelf_fallback(
                    inp,
                    items_em,
                    min_gap_mm=min_gap_mm,
                    direction_mode=direction_mode,
                    piece_angles=piece_angles if direction_mode == "free_180" else None,
                )
                em_res["ratio"] = rd
            if rt not in pool_best or float(em_res["length_mm"]) < float(pool_best[rt]["length_mm"]):
                pool_best[rt] = em_res

    # Filter out candidates exceeding user's max_table_length
    valid_rt_list: list[tuple[tuple[str, int], ...]] = []
    valid_vecs: list[list[int]] = []
    valid_lengths: list[float] = []

    for rt, res in pool_best.items():
        L_mm = float(res["length_mm"])
        if max_table_length is not None and L_mm > max_table_length + EPS:
            continue
        valid_rt_list.append(rt)
        r_dict = dict(rt)
        valid_vecs.append([r_dict.get(s, 0) for s in sizes])
        valid_lengths.append(L_mm)

    # Check if every active size is coverable under max_table_length
    for s_idx, sz in enumerate(sizes):
        if not any(v[s_idx] > 0 for v in valid_vecs):
            single_rt = ((sz, 1),)
            single_L = pool_best.get(single_rt, {}).get("length_mm", 0.0)
            raise ValueError(
                f"Không thể lập kế hoạch với chiều dài bàn cắt {max_table_length:g} mm: "
                f"chỉ riêng 1 bộ cỡ {sz} đã dài tối thiểu {single_L:.1f} mm."
            )

    # LP-price pre-MILP filter: keep all D 1-set feasibility mixes + top reduced-cost mixes so HiGHS MILP solves fast!
    milp_keep_limit = max(45, D + 24)
    if len(valid_rt_list) > milp_keep_limit:
        lp_filt = linprog(
            np.array(valid_lengths, dtype=np.float64),
            A_eq=np.array(valid_vecs, dtype=np.float64).T,
            b_eq=np.array(ord_vec, dtype=np.float64),
            method="highs",
        )
        if lp_filt.status == 0 and lp_filt.eqlin is not None and lp_filt.eqlin.marginals is not None:
            pr = np.asarray(lp_filt.eqlin.marginals, dtype=np.float64)
            if float(np.sum(pr)) < 0.0:
                pr = -pr
            ratios_lp = [
                valid_lengths[i] / max(float(np.dot(pr, valid_vecs[i])), 1e-9)
                for i in range(len(valid_rt_list))
            ]
            keep_set: list[int] = []
            # 1. Always keep all 1-set mixes (exact-order feasibility guarantee)
            for i in range(len(valid_rt_list)):
                if sum(valid_vecs[i]) == 1:
                    keep_set.append(i)
            # 2. Keep top 4 full-size-coverage mixes (supports Plan 3 Minimal Markers)
            full_idxs = sorted(
                (i for i in range(len(valid_rt_list)) if i not in keep_set and all(x > 0 for x in valid_vecs[i])),
                key=lambda i: ratios_lp[i],
            )
            keep_set.extend(full_idxs[:4])
            # 3. Fill remaining slots up to milp_keep_limit strictly by best LP reduced-cost ratio!
            seen_k = set(keep_set)
            rest_idxs = sorted(
                (i for i in range(len(valid_rt_list)) if i not in seen_k),
                key=lambda i: ratios_lp[i],
            )
            keep_set.extend(rest_idxs[: max(0, milp_keep_limit - len(keep_set))])
            valid_rt_list = [valid_rt_list[i] for i in keep_set]
            valid_vecs = [valid_vecs[i] for i in keep_set]
            valid_lengths = [valid_lengths[i] for i in keep_set]

    # ------------------------------------------------------------------
    # FINAL MILP: 3 Distinct Valid Cutting Plan Strategies (Deadline-Aware + Safe Fallback)
    # ------------------------------------------------------------------
    _emit("phase_c", 90, "Đang tổng hợp 3 phương án tối ưu...")
    _emit_live("finalizing", "Đang tổng hợp 3 phương án tối ưu...", jobs_done, 0, force_eval=False)
    K = len(valid_rt_list)
    L_arr = np.array(valid_lengths, dtype=np.float64)
    ones_y = np.ones(K, dtype=np.float64)
    rt_to_valid_idx = {rt: idx for idx, rt in enumerate(valid_rt_list)}

    def _milp_rem() -> float:
        return max(0.0, hard_deadline - 0.55 - time.monotonic())

    def _build_safe_fallback_sol() -> tuple[list[int], float, int] | None:
        # 1. Prefer best live MILP solution captured during search if all ratios remain valid
        if last_live_sol_plies:
            plies_lv = [0] * K
            ok_lv = True
            for rt_k, ply_k in last_live_sol_plies.items():
                idx_k = rt_to_valid_idx.get(rt_k)
                if idx_k is None:
                    ok_lv = False
                    break
                plies_lv[idx_k] = int(ply_k)
            if ok_lv and all(
                sum(valid_vecs[k][s] * plies_lv[k] for k in range(K)) == ord_vec[s]
                for s in range(D)
            ):
                fab_lv = sum(valid_lengths[k] * plies_lv[k] for k in range(K))
                nm_lv = sum(1 for p in plies_lv if p > 0)
                return plies_lv, fab_lv, nm_lv
        # 2. Guaranteed exact-order fallback using 1-set markers
        plies_fb = [0] * K
        for s_idx, sz in enumerate(sizes):
            idx_one = rt_to_valid_idx.get(((sz, 1),))
            if idx_one is None:
                return None
            plies_fb[idx_one] = int(ord_vec[s_idx])
        fab_fb = sum(valid_lengths[k] * plies_fb[k] for k in range(K))
        nm_fb = sum(1 for p in plies_fb if p > 0)
        return plies_fb, fab_fb, nm_fb

    # Plan 1: Pure Fabric Efficiency (`marker_penalty_mm = 2.0`, matching `manh_nhat/short_mix.py`,
    # plus zero-loss <= 5 mm tie-break to remove redundant marker splits)
    tlim_1 = max(0.35, min(1.5, _milp_rem() * 0.35))
    gap_1 = 2e-4 if budget_sec <= 45.0 else 5e-5
    sol1 = _solve_milp_instance(
        sizes,
        ord_vec,
        valid_vecs,
        valid_lengths,
        cost_p=L_arr,
        cost_y=2.0 * ones_y,
        time_limit=tlim_1,
        mip_rel_gap=gap_1,
    )
    if sol1 is None:
        sol1 = _build_safe_fallback_sol()
    if sol1 is None:
        raise ValueError("MILP không tìm được lời giải khớp chính xác đơn hàng với các ràng buộc đã nhập.")

    plies1, f_opt, m1 = sol1
    if m1 > 1 and _milp_rem() >= 0.45:
        tie_sol = _solve_milp_instance(
            sizes,
            ord_vec,
            valid_vecs,
            valid_lengths,
            cost_p=(1e-5 / max(f_opt, 1.0)) * L_arr,
            cost_y=ones_y,
            max_fabric=f_opt + 5.0,
            time_limit=min(0.4, max(0.18, _milp_rem() * 0.18)),
            mip_rel_gap=2e-3,
        )
        if tie_sol is not None and tie_sol[2] < m1:
            sol1 = tie_sol
            plies1, f_opt, m1 = sol1

    sig1 = tuple(plies1)
    sup1 = frozenset(k for k, p in enumerate(plies1) if p > 0)
    used_sigs: set[tuple[int, ...]] = {sig1}
    used_sups: list[frozenset[int]] = [sup1]

    def _register_sol(cand: tuple[list[int], float, int] | None) -> tuple[list[int], float, int] | None:
        if cand is None:
            return None
        sig = tuple(cand[0])
        if sig in used_sigs:
            return None
        used_sigs.add(sig)
        sup = frozenset(k for k, p in enumerate(cand[0]) if p > 0)
        if sup not in used_sups:
            used_sups.append(sup)
        return cand

    def _fast_ban_distinct_sol(source_plies: list[int], tlim_cap: float = 0.45) -> tuple[list[int], float, int] | None:
        """Ultra-fast distinct-plan generator: ban a single multi-set marker from `source_plies`
        via `ub=0` (solves in ~15-60ms in HiGHS without weak no-good cut relaxations!)."""
        multi_used = sorted(
            (k for k, p in enumerate(source_plies) if p > 0 and sum(valid_vecs[k]) > 1),
            key=lambda k: -(source_plies[k] * valid_lengths[k]),
        )
        for k_ban in multi_used:
            rem_b = _milp_rem()
            if rem_b < 0.15:
                break
            cand_b = _register_sol(
                _solve_milp_instance(
                    sizes,
                    ord_vec,
                    valid_vecs,
                    valid_lengths,
                    cost_p=L_arr,
                    cost_y=2.0 * ones_y,
                    banned_indices={k_ban},
                    time_limit=min(tlim_cap, max(0.15, rem_b * 0.5)),
                    mip_rel_gap=3e-3,
                )
            )
            if cand_b is not None:
                return cand_b
        return None

    # Plan 2: Distinct Pareto alternative (strictly fewer markers than Plan 1 if feasible,
    # otherwise next-best efficiency with a distinct marker support).
    sol2 = None
    if m1 > 1 and _milp_rem() >= 0.25:
        sol2 = _register_sol(
            _solve_milp_instance(
                sizes,
                ord_vec,
                valid_vecs,
                valid_lengths,
                cost_p=L_arr,
                cost_y=2.0 * ones_y,
                max_markers=m1 - 1,
                excluded_marker_sets=used_sups,
                time_limit=min(0.55, max(0.20, _milp_rem() * 0.30)),
                mip_rel_gap=3e-3,
            )
        )

    if sol2 is None and _milp_rem() >= 0.25:
        sol2 = _register_sol(
            _solve_milp_instance(
                sizes,
                ord_vec,
                valid_vecs,
                valid_lengths,
                cost_p=L_arr,
                cost_y=(0.005 * f_opt) * ones_y,
                excluded_marker_sets=used_sups,
                time_limit=min(0.50, max(0.20, _milp_rem() * 0.35)),
                mip_rel_gap=5e-3,
            )
        )

    if sol2 is None:
        sol2 = _fast_ban_distinct_sol(plies1, tlim_cap=0.45)

    # Plan 3: 3rd genuinely distinct feasible plan (prefer even fewer markers on the Pareto
    # frontier, then minimal markers with distinct support, then fast variable-ban distinct plan).
    sol3 = None
    min_m_so_far = min(m1, sol2[2]) if sol2 is not None else m1
    if min_m_so_far > 1 and _milp_rem() >= 0.25:
        sol3 = _register_sol(
            _solve_milp_instance(
                sizes,
                ord_vec,
                valid_vecs,
                valid_lengths,
                cost_p=L_arr,
                cost_y=2.0 * ones_y,
                max_markers=min_m_so_far - 1,
                excluded_marker_sets=used_sups,
                time_limit=min(0.50, max(0.20, _milp_rem() * 0.40)),
                mip_rel_gap=3e-3,
            )
        )

    if sol3 is None and _milp_rem() >= 0.25:
        tiny_fab_weight = (1e-6 / max(f_opt, 1.0)) * L_arr
        for cp, cy, max_f, tlim, gap in (
            (tiny_fab_weight, ones_y, f_opt * 1.10, 0.45, 5e-3),
            (L_arr, (0.015 * f_opt) * ones_y, None, 0.45, 5e-3),
        ):
            rem_m = _milp_rem()
            if rem_m < 0.20:
                break
            sol3 = _register_sol(
                _solve_milp_instance(
                    sizes,
                    ord_vec,
                    valid_vecs,
                    valid_lengths,
                    cost_p=cp,
                    cost_y=cy,
                    max_fabric=max_f,
                    excluded_marker_sets=used_sups,
                    time_limit=min(tlim, max(0.18, rem_m * 0.50)),
                    mip_rel_gap=gap,
                )
            )
            if sol3 is not None:
                break

    if sol3 is None:
        sol3 = _fast_ban_distinct_sol(plies1, tlim_cap=0.40)
    if sol3 is None and sol2 is not None:
        sol3 = _fast_ban_distinct_sol(sol2[0], tlim_cap=0.40)

    if sol2 is None:
        sol2 = sol3 or _register_sol(_build_safe_fallback_sol()) or sol1
    if sol3 is None:
        sol3 = _register_sol(_build_safe_fallback_sol()) or sol2

    best_nested: dict[tuple[tuple[str, int], ...], dict[str, Any]] = dict(pool_best)

    # Pre-sort raw candidate plans by exact fabric ascending (efficiency descending), then fewer markers
    raw_sols = [sol1, sol2, sol3]
    scored_sols = []
    for plies, _, _ in raw_sols:
        fab = sum(float(best_nested[valid_rt_list[k]]["length_mm"]) * p for k, p in enumerate(plies) if p > 0)
        n_m = sum(1 for p in plies if p > 0)
        scored_sols.append((fab, n_m, plies))
    scored_sols.sort(key=lambda t: (t[0], t[1]))

    # Determine auto-proposed max_plies_per_spread when user omitted it
    plan1_max_ply = max((p for p in scored_sols[0][2] if p > 0), default=1)
    auto_spread_cap: int | None
    if max_plies_per_spread is not None:
        auto_spread_cap = int(max_plies_per_spread)
    else:
        # Clean factory proposal: keep 1 spread if <= 120 plies, else cap cleanly at 100 plies/spread
        auto_spread_cap = plan1_max_ply if plan1_max_ply <= 120 else 100

    # Assemble & strictly validate all 3 plans
    _emit("phase_c", 92, "Đang chạy bộ kiểm tra chuẩn (Validator eps = 0.01 mm) & tính 8 chỉ số...")
    elapsed_sec = time.perf_counter() - t_start

    plans_out: list[dict[str, Any]] = []
    for _, _, plies in scored_sols:
        plies_pairs = [(valid_rt_list[k], int(p)) for k, p in enumerate(plies) if p > 0]
        official_json, ui_placements = _build_plan_output_json(
            plies_pairs, best_nested, auto_spread_cap
        )
        val = validate_cutting_plan(
            inp=inp,
            out=official_json,
            direction_mode=direction_mode,
            max_plies_per_spread=max_plies_per_spread,
            max_sets_per_marker=max_sets_per_marker,
            max_table_length=max_table_length,
            runtime_seconds=elapsed_sec,
            piece_angles=piece_angles,
            min_gap_mm=min_gap_mm,
        )
        plans_out.append(
            {
                "plan_id": "",
                "title": "",
                "subtitle": "",
                "recommended": False,
                "valid": val["valid"],
                "errors": val["errors"],
                "error_count": val["error_count"],
                "metrics": val["metrics"],
                "marker_details": val["marker_details"],
                "order_check": val["order_check"],
                "official_output": official_json,
                "ui_placements": ui_placements,
            }
        )

    # Sort plans strictly descending by efficiency (PA 1 >= PA 2 >= PA 3); within equal
    # displayed % and 1 cm fabric tie, prefer fewer independent spreads, then fewer markers.
    plans_out.sort(
        key=lambda p: (
            0 if p["valid"] else 1,
            -p["metrics"]["overall_efficiency_pct"],
            round(p["metrics"]["total_fabric_m"], 2),
            p["metrics"]["num_spreads"],
            p["metrics"]["num_markers"],
            p["metrics"]["total_fabric_m"],
        )
    )

    canonical_ids = ("pure_efficiency", "balanced", "min_markers")
    p1_markers = plans_out[0]["metrics"]["num_markers"] if plans_out else 0
    for idx, p_item in enumerate(plans_out):
        p_item["plan_id"] = canonical_ids[idx] if idx < len(canonical_ids) else f"plan_{idx + 1}"
        if idx == 0:
            p_item["title"] = "Phương án 1 — Thuần tối ưu hiệu suất vải"
            p_item["subtitle"] = "Hiệu suất sử dụng vải cao nhất trong các phương án khả thi."
        elif idx == 1:
            p_item["title"] = "Phương án 2 — Cân bằng hiệu suất & số sơ đồ"
            p_item["subtitle"] = "Cân đối giữa hiệu suất sử dụng vải và cơ cấu sơ đồ/bàn trải."
        else:
            if p_item["metrics"]["num_markers"] < p1_markers:
                p_item["title"] = "Phương án 3 — Tối ưu ít sơ đồ nhất"
                p_item["subtitle"] = "Giảm số sơ đồ & thao tác trải cắt trong khi giữ hiệu suất tốt."
            else:
                p_item["title"] = "Phương án 3 — Phương án khả thi thay thế"
                p_item["subtitle"] = "Cơ cấu phối cỡ thay thế hoàn toàn hợp lệ cho toàn đơn hàng."

    plans_out[0]["recommended"] = True
    best_plan = plans_out[0]

    # Compute explicit Auto-Proposed vs User-Specified Limits for UI display
    best_max_sets = max((m["total_sets"] for m in best_plan["marker_details"]), default=1)
    best_max_len_mm = max((m["length_mm"] for m in best_plan["marker_details"]), default=0.0)
    proposed_table_len = int(math.ceil(best_max_len_mm / 100.0) * 100)
    best_max_spread = max(
        (sp for m in best_plan["marker_details"] for sp in m["spreads"]),
        default=1,
    )

    proposed_limits = {
        "max_plies_per_spread": {
            "user_specified": max_plies_per_spread is not None,
            "value": int(max_plies_per_spread) if max_plies_per_spread is not None else int(best_max_spread),
            "proposed_value": int(best_max_spread),
        },
        "max_sets_per_marker": {
            "user_specified": max_sets_per_marker is not None,
            "value": int(max_sets_per_marker) if max_sets_per_marker is not None else int(best_max_sets),
            "proposed_value": int(best_max_sets),
        },
        "max_table_length": {
            "user_specified": max_table_length is not None,
            "value": float(max_table_length) if max_table_length is not None else float(proposed_table_len),
            "proposed_value": float(proposed_table_len),
        },
    }

    _emit("done", 100, f"Hoàn tất 3 phương án trong {elapsed_sec:.2f}s!")

    return {
        "direction_mode": direction_mode,
        "input_summary": summarize_input(inp),
        "applied_constraints": {
            "max_plies_per_spread": max_plies_per_spread,
            "max_sets_per_marker": max_sets_per_marker,
            "max_table_length": max_table_length,
            "min_gap_mm": min_gap_mm,
            "piece_angles": dict(piece_angles) if (direction_mode == "free_180" and piece_angles) else {},
        },
        "proposed_limits": proposed_limits,
        "candidates_evaluated": len(pool_best),
        "candidates_valid": len(valid_rt_list),
        "recommended_plan_id": best_plan["plan_id"],
        "runtime_seconds": round(elapsed_sec, 3),
        "runtime_minutes": round(elapsed_sec / 60.0, 4),
        "plans": plans_out,
    }


def _ratio_for_exact_sets(inp: dict[str, Any], target_sets: int) -> dict[str, int]:
    """Allocate `target_sets` sets proportionally to active order quantities."""
    order_raw = {str(s): int(q) for s, q in inp["order"].items() if int(q) > 0}
    sizes = sort_sizes(list(order_raw.keys()))
    ord_vec = [order_raw[s] for s in sizes]
    cap = max(1, min(int(target_sets), sum(ord_vec)))
    vec = _largest_remainder_round([float(x) for x in ord_vec], cap, ord_vec)
    if sum(vec) == 0 and vec:
        vec[0] = 1
    return {sizes[i]: vec[i] for i in range(len(sizes)) if vec[i] > 0}


def suggest_single_marker_ratio(
    inp: dict[str, Any],
    max_sets_per_marker: int | None = None,
    max_table_length: float | None = None,
) -> dict[str, int]:
    """Secondary Feature (1.3 Mode B): Auto-suggest an optimal single-marker size ratio."""
    W = float(inp["W"])
    order_raw = {str(s): int(q) for s, q in inp["order"].items() if int(q) > 0}
    sizes = sort_sizes(list(order_raw.keys()))
    ord_vec = [order_raw[s] for s in sizes]
    total_order = sum(ord_vec)
    size_areas = _compute_size_areas(inp)
    pcs_per_size: dict[str, int] = defaultdict(int)
    for p in inp["pieces"]:
        sz = str(p["size"])
        if sz in order_raw:
            pcs_per_size[sz] += int(p["quantity"])

    avg_area = sum(order_raw[s] * size_areas[s] for s in sizes) / max(1, total_order)
    avg_pcs = sum(order_raw[s] * pcs_per_size[s] for s in sizes) / max(1, total_order)
    cap_by_pcs = max(1, 130 // max(1, int(round(avg_pcs))))

    if max_table_length is not None:
        m_by_len = max(1, int((max_table_length * W * 0.82) / max(avg_area, 1.0)))
        if max_sets_per_marker is not None:
            cap = min(int(max_sets_per_marker), m_by_len, total_order)
        else:
            cap = min(cap_by_pcs, m_by_len, total_order)
    else:
        if max_sets_per_marker is not None:
            cap = min(int(max_sets_per_marker), total_order)
        else:
            cap = min(total_order, cap_by_pcs, 24 if len(sizes) == 1 else 12)

    return _ratio_for_exact_sets(inp, max(1, cap))


def run_single_marker(
    inp: dict[str, Any],
    mode: str = "user_input",  # "user_input" | "auto_suggest"
    ratio: dict[str, int] | None = None,
    direction_mode: str = "free_180",
    max_sets_per_marker: int | None = None,
    max_table_length: float | None = None,
    time_limit_sec: float = 2.5,
    piece_angles: dict[str, int] | None = None,
    min_gap_mm: float = 0.0,
) -> dict[str, Any]:
    """Secondary Feature (Section 1.3): Single-Marker Nesting by User or Suggested Ratio."""
    t0 = time.perf_counter()
    min_gap_mm = max(0.0, float(min_gap_mm or 0.0))
    schema_errs = validate_input_schema(inp)
    if schema_errs:
        raise ValueError("File đầu vào không hợp lệ: " + "; ".join(schema_errs))

    available_sizes = set(str(p["size"]) for p in inp["pieces"])

    if mode == "auto_suggest":
        chosen_ratio = suggest_single_marker_ratio(
            inp,
            max_sets_per_marker=max_sets_per_marker,
            max_table_length=max_table_length,
        )
    else:
        if not ratio:
            raise ValueError("Vui lòng nhập số bộ cho ít nhất 1 cỡ.")
        chosen_ratio = {}
        for s, c in ratio.items():
            ci = int(c)
            if ci > 0:
                if s not in available_sizes:
                    raise ValueError(f"Cỡ '{s}' không có trong file rập.")
                chosen_ratio[s] = ci
        if not chosen_ratio:
            raise ValueError("Tổng số bộ trên sơ đồ phải >= 1.")
        if max_sets_per_marker is not None and sum(chosen_ratio.values()) > max_sets_per_marker:
            raise ValueError(
                f"Tổng số bộ ({sum(chosen_ratio.values())}) vượt giới hạn {max_sets_per_marker} bộ/sơ đồ."
            )

    # Single shared hard wall-clock deadline for Tab 2 (prevents shrink-loop budget multiplication!)
    t0_mono = time.monotonic()
    budget = max(0.5, float(time_limit_sec))
    hard_deadline = t0_mono + budget
    val_reserve = min(0.4, budget * 0.15)
    run_id = f"single_{uuid.uuid4().hex[:10]}"
    single_threads = min(4, get_cpu_count())

    def _rem_nest() -> float:
        return max(0.0, hard_deadline - val_reserve - time.monotonic())

    if mode == "auto_suggest" and max_table_length is not None:
        W = float(inp["W"])
        size_areas = _compute_size_areas(inp)
        est_len = sum(chosen_ratio[s] * size_areas.get(s, 0.0) for s in chosen_ratio) / max(0.80 * W, 1.0)
        needs_probe = est_len >= 0.88 * max_table_length and sum(chosen_ratio.values()) > 1 and budget >= 3.0

        if needs_probe:
            probe_t = min(2.0, budget * 0.25, max(0.5, _rem_nest() - 0.5))
            res = nest_single_marker(
                inp=inp,
                ratio=chosen_ratio,
                direction_mode=direction_mode,
                quality="fast",
                time_limit_sec=max(0.4, probe_t),
                max_table_length=max_table_length,
                threads=single_threads,
                use_cache=False,
                piece_angles=piece_angles,
                min_gap_mm=min_gap_mm,
                run_id=run_id,
                max_wall_sec=max(1.2, min(_rem_nest(), probe_t + 1.2)),
            )
        else:
            rem_now = _rem_nest()
            res = nest_single_marker(
                inp=inp,
                ratio=chosen_ratio,
                direction_mode=direction_mode,
                quality="polish",
                time_limit_sec=max(0.4, rem_now - 0.8),
                max_table_length=max_table_length,
                threads=single_threads,
                use_cache=False,
                piece_angles=piece_angles,
                min_gap_mm=min_gap_mm,
                run_id=run_id,
                max_wall_sec=max(1.2, rem_now),
            )

        # Scale down within the SAME shared hard_deadline if marker exceeds max_table_length
        while res["length_mm"] > max_table_length + EPS and sum(chosen_ratio.values()) > 1:
            rem_now = _rem_nest()
            if rem_now < 0.8:
                break
            cur_total = sum(chosen_ratio.values())
            actual_len = max(float(res["length_mm"]), 1.0)
            next_sets = min(cur_total - 1, max(1, int(cur_total * max_table_length / actual_len)))
            chosen_ratio = _ratio_for_exact_sets(inp, next_sets)
            step_t = min(2.0, max(0.4, rem_now * 0.45)) if rem_now >= 3.0 else max(0.4, rem_now - 0.6)
            res = nest_single_marker(
                inp=inp,
                ratio=chosen_ratio,
                direction_mode=direction_mode,
                quality="fast" if rem_now >= 3.0 else "polish",
                time_limit_sec=max(0.4, step_t),
                max_table_length=max_table_length,
                threads=single_threads,
                use_cache=False,
                piece_angles=piece_angles,
                min_gap_mm=min_gap_mm,
                run_id=run_id,
                max_wall_sec=max(1.2, min(rem_now, step_t + 1.2)),
            )

        # Spend remaining shared budget to polish the winning ratio that fits the table!
        rem_polish = _rem_nest()
        if res["length_mm"] <= max_table_length + EPS and rem_polish >= 1.8:
            polished = nest_single_marker(
                inp=inp,
                ratio=chosen_ratio,
                direction_mode=direction_mode,
                quality="polish",
                time_limit_sec=max(0.5, rem_polish - 0.8),
                max_table_length=max_table_length,
                threads=single_threads,
                seed=2,
                use_cache=False,
                piece_angles=piece_angles,
                min_gap_mm=min_gap_mm,
                run_id=run_id,
                max_wall_sec=max(1.2, rem_polish),
            )
            if polished["length_mm"] < res["length_mm"]:
                res = polished
    else:
        rem_now = _rem_nest()
        res = nest_single_marker(
            inp=inp,
            ratio=chosen_ratio,
            direction_mode=direction_mode,
            quality="polish",
            time_limit_sec=max(0.4, min(budget, rem_now - 0.8)),
            max_table_length=max_table_length,
            threads=single_threads,
            use_cache=False,
            piece_angles=piece_angles,
            min_gap_mm=min_gap_mm,
            run_id=run_id,
            max_wall_sec=max(1.2, rem_now),
        )

    official_placements = [
        {
            "marker_id": 1,
            "set_id": int(pl["set_id"]),
            "size": str(pl["size"]),
            "piece_id": str(pl["piece_id"]),
            "vertices": pl["vertices"],
        }
        for pl in res["placements"]
    ]
    ui_placements = [
        {
            **official_placements[i],
            "angle_deg": int(res["placements"][i].get("angle_deg", 0)),
            "locked": False,
        }
        for i in range(len(official_placements))
    ]
    val = validate_marker_placements(
        inp=inp,
        placements=official_placements,
        direction_mode=direction_mode,
        max_table_length=max_table_length,
        max_sets_per_marker=max_sets_per_marker,
        expected_marker_id=1,
        piece_angles=piece_angles,
        min_gap_mm=min_gap_mm,
    )
    elapsed = time.perf_counter() - t0
    return {
        "mode": mode,
        "direction_mode": direction_mode,
        "min_gap_mm": min_gap_mm,
        "piece_angles": dict(piece_angles) if (direction_mode == "free_180" and piece_angles) else {},
        "applied_constraints": {
            "max_sets_per_marker": max_sets_per_marker,
            "max_table_length": max_table_length,
            "min_gap_mm": min_gap_mm,
            "max_time_sec": round(float(time_limit_sec), 2),
            "piece_angles": dict(piece_angles) if (direction_mode == "free_180" and piece_angles) else {},
        },
        "ratio": chosen_ratio,
        "total_sets": sum(chosen_ratio.values()),
        "length_mm": round(val["marker_length_mm"], 3),
        "length_m": round(val["marker_length_m"], 4),
        "efficiency_pct": round(val["efficiency_pct"], 2),
        "pieces_area_mm2": round(val["pieces_area_mm2"], 2),
        "elapsed_sec": round(elapsed, 3),
        "validation": val,
        "official_output": {
            "markers": [{"marker_id": 1, "spreads": [1]}],
            "placements": official_placements,
        },
        "ui_placements": ui_placements,
    }
