"""Python interface & caching layer bridging the Web App & HiGHS MILP Planner to our
high-performance Rust `finals-nest` engine (AVX2 SIMD + 256-type NFP180 + Fast LBF +
Swap/LNS + `--stitch` Seam-Zipping + Exact 2-DOF `lp2.rs` compactor + `--piece-angles` +
bit-frozen `--locked`), with automatic Tailscale cluster dispatch (`SOLVER_WORKERS`) and
fallback to `solver_strip` / deterministic shelf packing.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import threading
import time
from typing import Any

import numpy as np

from backend.validator import (
    EPS,
    _resolve_piece_angle,
    detect_rigid_0_or_180,
    polygon_area_mm2,
    sort_sizes,
    validate_marker_placements,
)
from executor import (
    HttpClusterExecutor,
    LocalExecutor,
    MarkerJob,
    OrchestratorClient,
    run_finals_nest_local,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
FINALS_NEST_BIN = REPO_ROOT / "solver" / "target" / "release" / (
    "finals-nest.exe" if os.name == "nt" else "finals-nest"
)
SOLVER_STRIP_LEGACY_BIN = REPO_ROOT / "solver" / "target" / "release" / (
    "solver_strip.exe" if os.name == "nt" else "solver_strip"
)
# Exported alias checked by backend/main.py health endpoint
SOLVER_STRIP_BIN = FINALS_NEST_BIN if FINALS_NEST_BIN.is_file() else SOLVER_STRIP_LEGACY_BIN
CACHE_DIR = REPO_ROOT / ".solver_cache"

_MEM_CACHE: dict[str, dict[str, Any]] = {}
_CACHE_LOCK = threading.Lock()
_ORCH_LOCK = threading.Lock()
_ORCH_CLIENTS: dict[str, OrchestratorClient] = {}


def get_cpu_count() -> int:
    return max(1, os.cpu_count() or 1)


def get_orchestrator_url() -> str | None:
    raw = os.environ.get("SOLVER_ORCHESTRATOR", "http://127.0.0.1:8700").strip()
    if not raw or raw.lower() in ("0", "off", "false", "none", "disabled"):
        return None
    return raw.rstrip("/")


def get_orchestrator_client() -> OrchestratorClient | None:
    """Return an active OrchestratorClient if the Orchestrator service is online and
    has >=1 healthy worker thread; otherwise return None for seamless local fallback."""
    url = get_orchestrator_url()
    if not url:
        return None
    with _ORCH_LOCK:
        client = _ORCH_CLIENTS.get(url)
        if client is None:
            local_fb = LocalExecutor(bin_path=str(FINALS_NEST_BIN), max_concurrent=get_cpu_count(), threads_per_job=1)
            client = OrchestratorClient(url, local_fallback=local_fb)
            _ORCH_CLIENTS[url] = client
    return client if client.is_available() else None


def get_orchestrator_status() -> dict[str, Any] | None:
    url = get_orchestrator_url()
    if not url:
        return None
    with _ORCH_LOCK:
        client = _ORCH_CLIENTS.get(url)
        if client is None:
            local_fb = LocalExecutor(bin_path=str(FINALS_NEST_BIN), max_concurrent=get_cpu_count(), threads_per_job=1)
            client = OrchestratorClient(url, local_fallback=local_fb)
            _ORCH_CLIENTS[url] = client
    return client.get_status(timeout=1.0)


def get_cluster_workers() -> list[str]:
    raw = os.environ.get("SOLVER_WORKERS", "").strip()
    if not raw:
        return []
    return [u.strip().rstrip("/") for u in raw.split(",") if u.strip()]


def get_active_engine_name() -> str:
    if FINALS_NEST_BIN.is_file():
        orch = get_orchestrator_client()
        base = "finals-nest (AVX2 SIMD + NFP180 + FastLBF + LP2)"
        if orch is not None:
            h = orch.get_health(max_age_sec=3.0) or {}
            return f"{base} + Orchestrator({h.get('online_nodes', 0)} nodes / {h.get('total_max_threads', 0)}T)"
        workers = get_cluster_workers()
        return f"{base} + Cluster({len(workers)} nodes)" if workers else base
    if SOLVER_STRIP_LEGACY_BIN.is_file():
        return "solver_strip (legacy fallback)"
    return "unavailable"


def _to_finals_mode(direction_mode: str) -> str:
    if direction_mode == "per_set_one_way":
        return "set_one_way"
    if direction_mode in ("all_one_way", "set_one_way", "free_180"):
        return direction_mode
    return "free_180"


def compute_pattern_hash(inp: dict[str, Any]) -> str:
    canonical = {
        "W": float(inp["W"]),
        "pieces": sorted(
            [
                {
                    "size": str(p["size"]),
                    "id": str(p["id"]),
                    "quantity": int(p["quantity"]),
                    "vertices": [[round(float(x), 4), round(float(y), 4)] for x, y in p["vertices"]],
                }
                for p in inp.get("pieces", [])
            ],
            key=lambda x: (x["size"], x["id"]),
        ),
    }
    raw = json.dumps(canonical, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def ratio_to_tuple(ratio: dict[str, int]) -> tuple[tuple[str, int], ...]:
    sizes = sort_sizes([s for s, c in ratio.items() if int(c) > 0])
    return tuple((s, int(ratio[s])) for s in sizes)


def _normalize_piece_angles(piece_angles: dict[str, int] | None) -> dict[str, int] | None:
    if not piece_angles:
        return None
    out: dict[str, int] = {}
    for k, v in piece_angles.items():
        if v is None or v == "":
            continue
        iv = int(v)
        if iv in (0, 180):
            out[str(k)] = iv
    return out or None


_PURE_ALPHA_RE = re.compile(r"^[A-Za-z]+$")


def _cache_key(
    pattern_hash: str,
    ratio_tuple: tuple[tuple[str, int], ...],
    direction_mode: str,
    quality: str,
    piece_angles: dict[str, int] | None = None,
    min_gap_mm: float = 0.0,
) -> str:
    # Keep readable cache key for classic alpha sizes (S/M/L/XL); hash safely for numeric,
    # special-character (e.g. "S/M", "32/30", "3-4Y"), or many-size ratios to avoid OS path bugs or collisions!
    if ratio_tuple and all(_PURE_ALPHA_RE.match(s) for s, _ in ratio_tuple):
        cand_rstr = "_".join(f"{s}{c}" for s, c in ratio_tuple)
        rstr = cand_rstr if len(cand_rstr) <= 64 else (
            "rh_" + hashlib.sha256(json.dumps(ratio_tuple, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
        )
    else:
        rstr = "rh_" + hashlib.sha256(json.dumps(ratio_tuple, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
    pa_tag = "pa0"
    if direction_mode == "free_180" and piece_angles:
        pa_raw = json.dumps(piece_angles, sort_keys=True, separators=(",", ":")).encode("utf-8")
        pa_tag = "pa_" + hashlib.sha256(pa_raw).hexdigest()[:8]
    gap_val = max(0.0, float(min_gap_mm or 0.0))
    gap_suffix = f"__gap{gap_val:.3f}" if gap_val > 0.0 else ""
    return f"fn2__{pattern_hash}__{rstr}__{direction_mode}__{pa_tag}__{quality}{gap_suffix}"


def _cache_get(key: str) -> dict[str, Any] | None:
    with _CACHE_LOCK:
        if key in _MEM_CACHE:
            return _MEM_CACHE[key]
    fpath = CACHE_DIR / f"{key}.json"
    if fpath.is_file():
        try:
            data = json.loads(fpath.read_text(encoding="utf-8"))
            with _CACHE_LOCK:
                _MEM_CACHE[key] = data
            return data
        except Exception:
            return None
    return None


def _cache_set(key: str, value: dict[str, Any]) -> None:
    with _CACHE_LOCK:
        _MEM_CACHE[key] = value
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        (CACHE_DIR / f"{key}.json").write_text(json.dumps(value), encoding="utf-8")
    except Exception:
        pass


def clear_cache() -> None:
    with _CACHE_LOCK:
        _MEM_CACHE.clear()


def _build_items_for_ratio(inp: dict[str, Any], ratio: dict[str, int]) -> list[dict[str, Any]]:
    by_size: dict[str, list[dict[str, Any]]] = {}
    for p in inp["pieces"]:
        by_size.setdefault(str(p["size"]), []).append(p)

    items: list[dict[str, Any]] = []
    set_id = 1
    for sz in sort_sizes([s for s, c in ratio.items() if int(c) > 0]):
        cnt = int(ratio[sz])
        templates = by_size.get(sz, [])
        for _ in range(cnt):
            for p in templates:
                items.append(
                    {
                        "set_id": set_id,
                        "size": sz,
                        "piece_id": str(p["id"]),
                        "quantity": int(p["quantity"]),
                        "vertices": p["vertices"],
                    }
                )
            set_id += 1
    return items


def _enrich_placements_with_angles(
    inp: dict[str, Any],
    placements: list[dict[str, Any]],
    locked_signatures: set[tuple[int, str, str, int, int]] | None = None,
) -> list[dict[str, Any]]:
    """Attach exact detected `angle_deg` (0 or 180) and `locked` flags for the CAD UI."""
    tmpl: dict[tuple[str, str], np.ndarray] = {
        (str(p["size"]), str(p["id"])): np.asarray(p["vertices"], dtype=np.float64)
        for p in inp["pieces"]
    }
    locked_rem = list(locked_signatures) if locked_signatures else []
    enriched: list[dict[str, Any]] = []
    for pl in placements:
        sz = str(pl["size"])
        pid = str(pl["piece_id"])
        sid = int(pl["set_id"])
        verts = pl["vertices"]
        orig = tmpl.get((sz, pid))
        ang = pl.get("angle_deg")
        if ang is None and orig is not None:
            det, _, _ = detect_rigid_0_or_180(orig, np.asarray(verts, dtype=np.float64), eps=0.05)
            ang = 180 if det == 180 else 0
        is_locked = bool(pl.get("locked", False))
        if not is_locked and locked_rem and verts:
            sig = (sid, sz, pid, int(round(verts[0][0] * 10)), int(round(verts[0][1] * 10)))
            if sig in locked_rem:
                locked_rem.remove(sig)
                is_locked = True
        enriched.append(
            {
                "set_id": sid,
                "size": sz,
                "piece_id": pid,
                "angle_deg": 180 if int(ang or 0) == 180 else 0,
                "locked": is_locked,
                "vertices": verts,
            }
        )
    return enriched


def _deterministic_shelf_fallback(
    inp: dict[str, Any],
    items: list[dict[str, Any]],
    locked_placements: list[dict[str, Any]] | None = None,
    min_gap_mm: float = 0.0,
    direction_mode: str = "free_180",
    piece_angles: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Guaranteed-valid shelf packer in pure Python as ultimate safety net.

    Honors `direction_mode` (`all_one_way`, `per_set_one_way`, `free_180`), user-locked
    per-piece 180° angles (`piece_angles`), and bit-frozen `locked_placements`.
    """
    W = float(inp["W"])
    pad = 0.02
    gap = max(0.05, max(0.0, float(min_gap_mm or 0.0)) + 0.05)
    start_x = pad
    out_pls: list[dict[str, Any]] = []
    locked_counts: dict[tuple[int, str, str], int] = {}
    locked_set_angle: dict[int, int] = {}
    tmpl_lookup: dict[tuple[str, str], np.ndarray] = {
        (str(p["size"]), str(p["id"])): np.asarray(p["vertices"], dtype=np.float64)
        for p in inp.get("pieces", [])
    }

    for lp in locked_placements or []:
        arr = np.asarray(lp["vertices"], dtype=np.float64)
        start_x = max(start_x, float(arr[:, 0].max()) + gap)
        sid = int(lp["set_id"])
        sz = str(lp["size"])
        pid = str(lp["piece_id"])
        ang_lp = lp.get("angle_deg")
        if ang_lp is None and (sz, pid) in tmpl_lookup:
            det, _, _ = detect_rigid_0_or_180(tmpl_lookup[(sz, pid)], arr, eps=0.05)
            ang_lp = 180 if det == 180 else 0
        ang_val = 180 if int(ang_lp or 0) == 180 else 0
        locked_counts[(sid, sz, pid)] = locked_counts.get((sid, sz, pid), 0) + 1
        locked_set_angle.setdefault(sid, ang_val)
        out_pls.append(
            {
                "set_id": sid,
                "size": sz,
                "piece_id": pid,
                "angle_deg": ang_val,
                "locked": True,
                "vertices": lp["vertices"],
            }
        )

    flat: list[tuple[dict[str, Any], float, float, float, float, float, float, int]] = []
    for it in items:
        sid = int(it["set_id"])
        sz = str(it["size"])
        pid = str(it["piece_id"])
        key = (sid, sz, pid)
        already = locked_counts.get(key, 0)
        rem_qty = max(0, int(it["quantity"]) - already)
        if already > 0:
            locked_counts[key] = max(0, already - int(it["quantity"]))
        if rem_qty == 0:
            continue

        if direction_mode == "all_one_way":
            ang = 0
        elif direction_mode == "per_set_one_way":
            ang = locked_set_angle.get(sid, 0)
        else:
            req = _resolve_piece_angle(piece_angles, sz, pid)
            ang = 180 if req == 180 else 0

        arr = np.asarray(it["vertices"], dtype=np.float64)
        x0, y0 = float(arr[:, 0].min()), float(arr[:, 1].min())
        x1, y1 = float(arr[:, 0].max()), float(arr[:, 1].max())
        for _ in range(rem_qty):
            flat.append((it, x0, y0, x1, y1, x1 - x0, y1 - y0, ang))
    flat.sort(key=lambda t: (-t[5], -t[6]))

    cur_x = start_x
    col_w = 0.0
    cur_y = pad
    for it, x0, y0, x1, y1, pw, ph, ang in flat:
        if cur_y + ph > W - pad and cur_y > pad:
            cur_x += col_w + gap
            col_w = 0.0
            cur_y = pad
        if ang == 180:
            tx = round(cur_x + x1, 6)
            ty = round(cur_y + y1, 6)
            verts = [[round(tx - float(x), 6), round(ty - float(y), 6)] for x, y in it["vertices"]]
        else:
            tx = round(cur_x - x0, 6)
            ty = round(cur_y - y0, 6)
            verts = [[round(tx + float(x), 6), round(ty + float(y), 6)] for x, y in it["vertices"]]
        out_pls.append(
            {
                "set_id": int(it["set_id"]),
                "size": str(it["size"]),
                "piece_id": str(it["piece_id"]),
                "angle_deg": ang,
                "locked": False,
                "vertices": verts,
            }
        )
        col_w = max(col_w, pw)
        cur_y += ph + gap

    max_x = max((max(v[0] for v in pl["vertices"]) for pl in out_pls), default=0.0)
    area = sum(polygon_area_mm2(pl["vertices"]) for pl in out_pls)
    eff = (area / (max_x * W) * 100.0) if (max_x > 0 and W > 0) else 0.0
    return {
        "ok": True,
        "length_mm": round(max_x, 6),
        "efficiency_pct": round(eff, 2),
        "pieces_area_mm2": round(area, 2),
        "placements": out_pls,
    }


def _validate_and_finalize(
    inp: dict[str, Any],
    ratio: dict[str, int],
    raw_pls: list[dict[str, Any]],
    direction_mode: str,
    piece_angles: dict[str, int] | None = None,
    locked_signatures: set[tuple[int, str, str, int, int]] | None = None,
    locked_payload: list[dict[str, Any]] | None = None,
    min_gap_mm: float = 0.0,
) -> dict[str, Any]:
    """Validate placements strictly through backend/validator.py (eps = 0.01 mm) and
    attach UI metadata; fall back to deterministic shelves only if invalid."""
    enriched = _enrich_placements_with_angles(inp, raw_pls, locked_signatures=locked_signatures)
    pls_check = [
        {
            "marker_id": 1,
            "set_id": pl["set_id"],
            "size": pl["size"],
            "piece_id": pl["piece_id"],
            "vertices": pl["vertices"],
        }
        for pl in enriched
    ]
    chk = validate_marker_placements(
        inp=inp,
        placements=pls_check,
        direction_mode=direction_mode,
        piece_angles=piece_angles,
        min_gap_mm=min_gap_mm,
    )
    if chk["valid"]:
        return {
            "ok": True,
            "length_mm": round(chk["marker_length_mm"], 6),
            "efficiency_pct": round(chk["efficiency_pct"], 2),
            "pieces_area_mm2": round(chk["pieces_area_mm2"], 2),
            "placements": enriched,
            "ratio": dict(ratio),
        }
    items = _build_items_for_ratio(inp, ratio)
    fb = _deterministic_shelf_fallback(
        inp,
        items,
        locked_payload,
        min_gap_mm=min_gap_mm,
        direction_mode=direction_mode,
        piece_angles=piece_angles,
    )
    fb["ratio"] = dict(ratio)
    return fb


def get_cached_marker(
    inp: dict[str, Any],
    pattern_hash: str,
    ratio: dict[str, int],
    direction_mode: str = "free_180",
    piece_angles: dict[str, int] | None = None,
    min_gap_mm: float = 0.0,
) -> dict[str, Any] | None:
    """Return the best cached layout (preferring polish over fast) for `ratio`, if present."""
    rt = ratio_to_tuple(ratio)
    if not rt:
        return None
    pa = _normalize_piece_angles(piece_angles) if direction_mode == "free_180" else None
    best: dict[str, Any] | None = None
    for q in ("polish", "fast"):
        ck = _cache_key(pattern_hash, rt, direction_mode, q, pa, min_gap_mm=min_gap_mm)
        hit = _cache_get(ck)
        if hit is not None and (best is None or hit["length_mm"] < best["length_mm"]):
            best = hit
    return best


def nest_one_marker_direct(
    inp: dict[str, Any],
    inp_str: str,
    pattern_hash: str,
    ratio: dict[str, int],
    direction_mode: str = "free_180",
    time_sec: float = 1.5,
    threads: int = 1,
    seed: int = 1,
    piece_angles: dict[str, int] | None = None,
    stitch_blocks: list[list[dict[str, Any]]] | None = None,
    quality: str = "fast",
    use_cache: bool = True,
    cluster_ex: HttpClusterExecutor | None = None,
    orch_client: OrchestratorClient | None = None,
    profile: str | None = None,
    symmetry: str | None = "mix",
    min_gap_mm: float = 0.0,
    warm_step: float | None = None,
    stale_sec: float | None = None,
    run_id: str | None = None,
    max_wall_sec: float | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any] | None:
    """Thread-safe single-marker invocation for barrier-free async LP-pricing loops.

    Dispatches via Orchestrator (preferred) -> legacy `SOLVER_WORKERS` -> local `finals-nest`,
    validates strictly through `backend/validator.py` (eps = 0.01 mm), and updates cache if shorter.
    Returns None cleanly if cancelled or deadline expired before result arrived.
    """
    if cancel_event is not None and cancel_event.is_set():
        return None
    if max_wall_sec is not None and float(max_wall_sec) < 0.8:
        return None

    t_call = time.monotonic()
    rt = ratio_to_tuple(ratio)
    rd = {s: c for s, c in rt}
    pa = _normalize_piece_angles(piece_angles) if direction_mode == "free_180" else None
    fn_mode = _to_finals_mode(direction_mode)
    gap_mm = max(0.0, float(min_gap_mm or 0.0))

    job = MarkerJob(
        job_key=f"async_{seed}",
        ratio=rd,
        mode=fn_mode,
        time_sec=float(time_sec),
        threads=max(1, int(threads)),
        seed=int(seed),
        piece_angles=pa,
        stitch_blocks=stitch_blocks,
        stale_sec=stale_sec,
        profile=profile,
        symmetry=symmetry,
        min_gap_mm=gap_mm,
        warm_step=warm_step,
        run_id=run_id,
        max_wall_sec=max_wall_sec,
    )

    mres = None
    timed_out_or_cancelled = False
    try:
        if orch_client is not None:
            mres = orch_client.run_one(inp, job, inp_str=inp_str)
        elif cluster_ex is not None:
            res_list = cluster_ex.run_batch(inp, [job])
            mres = res_list[0] if res_list else None
        else:
            mres = run_finals_nest_local(inp_str, job, str(FINALS_NEST_BIN), timeout_sec=max_wall_sec)
    except (TimeoutError, subprocess.TimeoutExpired):
        timed_out_or_cancelled = True
        mres = None
    except Exception:
        mres = None

    if cancel_event is not None and cancel_event.is_set():
        return None
    if timed_out_or_cancelled and mres is None:
        return None
    if mres is None and max_wall_sec is not None and (time.monotonic() - t_call) >= max(0.5, float(max_wall_sec) - 0.3):
        return None

    if mres is not None and mres.placements:
        clean = _validate_and_finalize(
            inp, rd, mres.placements, direction_mode, piece_angles=pa, min_gap_mm=gap_mm
        )
        if mres.sym_placements:
            clean["sym_placements"] = mres.sym_placements
    else:
        items = _build_items_for_ratio(inp, rd)
        clean = _deterministic_shelf_fallback(
            inp,
            items,
            min_gap_mm=gap_mm,
            direction_mode=direction_mode,
            piece_angles=pa,
        )
        clean["ratio"] = rd

    if use_cache and (cancel_event is None or not cancel_event.is_set()):
        ck = _cache_key(pattern_hash, rt, direction_mode, quality, pa, min_gap_mm=gap_mm)
        prev = _cache_get(ck)
        if prev is None or clean["length_mm"] < prev.get("length_mm", float("inf")):
            _cache_set(ck, clean)
    return clean


def _run_jobs_via_finals_nest(
    inp: dict[str, Any],
    jobs: list[MarkerJob],
    pool_threads: int,
    threads_per_job: int,
) -> dict[str, Any]:
    """Execute MarkerJob batch via Orchestrator (preferred) -> SOLVER_WORKERS -> local `finals-nest`."""
    if not jobs:
        return {}
    orch = get_orchestrator_client()
    if orch is not None:
        return {res.job_key: res for res in orch.run_batch(inp, jobs)}

    bin_path = str(FINALS_NEST_BIN)
    local_ex = LocalExecutor(
        bin_path=bin_path,
        max_concurrent=max(1, pool_threads),
        threads_per_job=max(1, threads_per_job),
    )
    worker_urls = get_cluster_workers()
    if worker_urls:
        ex = HttpClusterExecutor(worker_urls, local_fallback=local_ex, include_local=True)
    else:
        ex = local_ex

    res_map: dict[str, Any] = {}
    for res in ex.run_batch(inp, jobs):
        res_map[res.job_key] = res
    return res_map


def nest_markers_batch(
    inp: dict[str, Any],
    ratios: list[dict[str, int]],
    direction_mode: str = "free_180",
    quality: str = "fast",
    time_limit_sec: float | None = None,
    max_table_length: float | None = None,
    threads_per_job: int | None = None,
    pool_threads: int | None = None,
    seed: int = 1,
    use_cache: bool = True,
    piece_angles: dict[str, int] | None = None,
    stitch_map: dict[tuple[tuple[str, int], ...], list[list[dict[str, Any]]]] | None = None,
    time_limits_map: dict[tuple[tuple[str, int], ...], float] | None = None,
    seed_offset: int = 0,
    profile: str | None = "auto",
    symmetry: str | None = "mix",
    min_gap_mm: float = 0.0,
    warm_step: float | None = None,
    run_id: str | None = None,
    max_wall_sec: float | None = None,
) -> dict[tuple[tuple[str, int], ...], dict[str, Any]]:
    """Nest a batch of candidate ratios in parallel via `finals-nest` (NFP180 + Fast LBF + LP2)
    + optional Tailscale cluster workers + disk/memory cache."""
    if not FINALS_NEST_BIN.is_file():
        raise RuntimeError(
            f"Missing Rust binary {FINALS_NEST_BIN}. Build with: cd solver && ./build.sh"
        )

    pattern_hash = compute_pattern_hash(inp)
    cpu = get_cpu_count()
    pa = _normalize_piece_angles(piece_angles) if direction_mode == "free_180" else None
    fn_mode = _to_finals_mode(direction_mode)
    gap_mm = max(0.0, float(min_gap_mm or 0.0))

    if time_limit_sec is None:
        time_limit_sec = 0.85 if quality == "fast" else 3.0
    if threads_per_job is None:
        threads_per_job = 1 if quality == "fast" else min(4, max(1, cpu // max(1, min(len(ratios), 3))))

    results: dict[tuple[tuple[str, int], ...], dict[str, Any]] = {}
    pending_jobs: list[MarkerJob] = []
    pending_rts: dict[str, tuple[tuple[str, int], ...]] = {}
    seen_rt: set[tuple[tuple[str, int], ...]] = set()

    for idx, ratio in enumerate(ratios):
        rt = ratio_to_tuple(ratio)
        if not rt or rt in seen_rt:
            continue
        seen_rt.add(rt)

        # Skip cache when explicit stitch_map override is provided (warm-start / seam-zipping!)
        has_stitch = bool(stitch_map and rt in stitch_map)
        if use_cache and not has_stitch:
            ck = _cache_key(pattern_hash, rt, direction_mode, quality, pa, min_gap_mm=gap_mm)
            cached = _cache_get(ck)
            if cached is None and quality == "fast":
                cached = _cache_get(
                    _cache_key(pattern_hash, rt, direction_mode, "polish", pa, min_gap_mm=gap_mm)
                )
            if cached is not None:
                results[rt] = cached
                continue

        rd = {s: c for s, c in rt}
        jkey = f"job_{idx}"
        pending_rts[jkey] = rt
        job_t = float(time_limits_map[rt]) if (time_limits_map and rt in time_limits_map) else float(time_limit_sec)
        pending_jobs.append(
            MarkerJob(
                job_key=jkey,
                ratio=rd,
                mode=fn_mode,
                time_sec=job_t,
                threads=int(threads_per_job),
                seed=int(seed + seed_offset + idx * 17),
                piece_angles=pa,
                stitch_blocks=stitch_map[rt] if has_stitch else None,
                stale_sec=None,
                profile=profile,
                symmetry=symmetry,
                min_gap_mm=gap_mm,
                warm_step=warm_step,
                run_id=run_id,
                max_wall_sec=max_wall_sec,
            )
        )

    if pending_jobs:
        eff_pool = pool_threads or max(1, cpu // max(1, threads_per_job))
        eff_pool = min(eff_pool, len(pending_jobs), cpu)
        try:
            raw_map = _run_jobs_via_finals_nest(inp, pending_jobs, eff_pool, threads_per_job)
        except Exception:
            raw_map = {}
        for jkey, rt in pending_rts.items():
            mres = raw_map.get(jkey)
            rd = {s: c for s, c in rt}
            if mres is not None and mres.placements:
                clean = _validate_and_finalize(
                    inp, rd, mres.placements, direction_mode, piece_angles=pa, min_gap_mm=gap_mm
                )
                if mres.sym_placements:
                    clean["sym_placements"] = mres.sym_placements
            else:
                items = _build_items_for_ratio(inp, rd)
                clean = _deterministic_shelf_fallback(
                    inp,
                    items,
                    min_gap_mm=gap_mm,
                    direction_mode=direction_mode,
                    piece_angles=pa,
                )
                clean["ratio"] = rd
            results[rt] = clean
            if use_cache:
                ck = _cache_key(pattern_hash, rt, direction_mode, quality, pa, min_gap_mm=gap_mm)
                prev = _cache_get(ck)
                if prev is None or clean["length_mm"] < prev.get("length_mm", float("inf")):
                    _cache_set(ck, clean)

    return results


def nest_single_marker(
    inp: dict[str, Any],
    ratio: dict[str, int],
    direction_mode: str = "free_180",
    quality: str = "polish",
    time_limit_sec: float = 2.5,
    max_table_length: float | None = None,
    threads: int = 4,
    seed: int = 1,
    use_cache: bool = True,
    piece_angles: dict[str, int] | None = None,
    min_gap_mm: float = 0.0,
    run_id: str | None = None,
    max_wall_sec: float | None = None,
) -> dict[str, Any]:
    rt = ratio_to_tuple(ratio)
    batch_res = nest_markers_batch(
        inp=inp,
        ratios=[dict(rt)],
        direction_mode=direction_mode,
        quality=quality,
        time_limit_sec=time_limit_sec,
        max_table_length=max_table_length,
        threads_per_job=threads,
        pool_threads=1,
        seed=seed,
        use_cache=use_cache,
        piece_angles=piece_angles,
        min_gap_mm=min_gap_mm,
        run_id=run_id,
        max_wall_sec=max_wall_sec,
    )
    return batch_res[rt]


def renest_with_locked(
    inp: dict[str, Any],
    placements: list[dict[str, Any]],
    locked_flags: list[bool],
    direction_mode: str = "free_180",
    max_table_length: float | None = None,
    time_limit_sec: float = 2.5,
    threads: int = 4,
    seed: int = 1,
    piece_angles: dict[str, int] | None = None,
    min_gap_mm: float = 0.0,
) -> dict[str, Any]:
    """Keep user-locked pieces bit-for-bit fixed (Separator::freeze + LP2 frozen) and
    re-nest all unlocked pieces tightly around them using `finals-nest`."""
    templates: dict[tuple[str, str], list[list[float]]] = {
        (str(p["size"]), str(p["id"])): p["vertices"] for p in inp["pieces"]
    }
    pa = _normalize_piece_angles(piece_angles) if direction_mode == "free_180" else None
    gap_mm = max(0.0, float(min_gap_mm or 0.0))

    # Compute ratio & locked payload
    sets_by_id: dict[int, str] = {}
    locked_payload: list[dict[str, Any]] = []
    locked_sigs: set[tuple[int, str, str, int, int]] = set()
    unlocked_count = 0

    for idx, pl in enumerate(placements):
        sz = str(pl["size"])
        pid = str(pl["piece_id"])
        sid = int(pl["set_id"])
        if (sz, pid) not in templates:
            continue
        sets_by_id[sid] = sz
        is_locked = bool(locked_flags[idx]) if idx < len(locked_flags) else bool(pl.get("locked", False))
        if is_locked:
            verts = pl["vertices"]
            locked_payload.append(
                {
                    "set_id": sid,
                    "size": sz,
                    "piece_id": pid,
                    "vertices": verts,
                }
            )
            if verts:
                locked_sigs.add((sid, sz, pid, int(round(verts[0][0] * 10)), int(round(verts[0][1] * 10))))
        else:
            unlocked_count += 1

    if unlocked_count == 0:
        chk = validate_marker_placements(
            inp=inp,
            placements=placements,
            direction_mode=direction_mode,
            max_table_length=max_table_length,
            piece_angles=pa,
            min_gap_mm=gap_mm,
        )
        return {
            "placements": placements,
            "validation": chk,
            "length_mm": chk["marker_length_mm"],
            "length_m": chk["marker_length_m"],
            "efficiency_pct": chk["efficiency_pct"],
            "elapsed_sec": 0.0,
        }

    ratio: dict[str, int] = {}
    for sz in sets_by_id.values():
        ratio[sz] = ratio.get(sz, 0) + 1

    t0 = time.perf_counter()
    job = MarkerJob(
        job_key="renest",
        ratio=ratio,
        mode=_to_finals_mode(direction_mode),
        time_sec=float(time_limit_sec),
        threads=int(min(threads, get_cpu_count())),
        seed=int(seed),
        piece_angles=pa,
        locked=locked_payload,
        min_gap_mm=gap_mm,
    )
    inp_str = json.dumps(inp, separators=(",", ":"))
    try:
        orch = get_orchestrator_client()
        if orch is not None:
            mres = orch.run_one(inp, job, inp_str=inp_str)
        else:
            mres = run_finals_nest_local(inp_str, job, bin_path=str(FINALS_NEST_BIN))
        raw_pls = mres.placements
    except Exception as exc:
        raise ValueError(
            "Không thể giác lại: các chi tiết đang khóa có thể bị vượt khổ vải, sai chế độ góc xoay "
            f"hoặc xung đột ràng buộc ({exc})."
        ) from exc
    elapsed = time.perf_counter() - t0

    if not raw_pls:
        raise ValueError("Bộ giác không trả về kết quả hợp lệ cho các chi tiết đang khóa.")

    marker_id = int(placements[0].get("marker_id", 1)) if placements else 1
    enriched = _enrich_placements_with_angles(inp, raw_pls, locked_signatures=locked_sigs)
    out_pls = [
        {
            "marker_id": marker_id,
            **pl,
        }
        for pl in enriched
    ]
    chk = validate_marker_placements(
        inp=inp,
        placements=out_pls,
        direction_mode=direction_mode,
        max_table_length=max_table_length,
        piece_angles=pa,
        min_gap_mm=gap_mm,
    )
    return {
        "placements": out_pls,
        "validation": chk,
        "length_mm": round(chk["marker_length_mm"], 3),
        "length_m": round(chk["marker_length_m"], 4),
        "efficiency_pct": round(chk["efficiency_pct"], 2),
        "elapsed_sec": round(elapsed, 3),
    }
