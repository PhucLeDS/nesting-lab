#!/usr/bin/env python3
"""Pluggable MarkerExecutor for finals-nest:
  - LocalExecutor: runs the local Rust `finals-nest` binary in a thread pool.
  - HttpClusterExecutor: dispatches marker jobs across remote worker.py nodes
    over Tailscale HTTP with automatic health-aware scheduling & local fallback.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from typing import Any
import urllib.error
import urllib.request

_REPO_ROOT = Path(__file__).resolve().parent
DEFAULT_BIN = str(
    _REPO_ROOT
    / "solver"
    / "target"
    / "release"
    / ("finals-nest.exe" if os.name == "nt" else "finals-nest")
)


@dataclass(frozen=True)
class MarkerJob:
    job_key: str
    ratio: dict[str, int]
    mode: str = "free_180"
    time_sec: float = 4.0
    threads: int = 2
    seed: int = 1
    piece_angles: dict[str, int] | None = None
    locked: list[dict[str, Any]] | None = None
    stitch_blocks: list[list[dict[str, Any]]] | None = None
    stale_sec: float | None = None
    profile: str | None = None
    symmetry: str | None = None
    min_gap_mm: float = 0.0
    warm_step: float | None = None
    run_id: str | None = None
    max_wall_sec: float | None = None


@dataclass
class MarkerResult:
    job_key: str
    ratio: dict[str, int]
    placements: list[dict[str, Any]]
    length_mm: float
    util_pct: float
    piece_area_mm2: float
    sparrow_len_mm: float
    squeezed_mm: float
    max_viol_mm: float
    sec: float
    worker: str
    sym_placements: list[dict[str, Any]] | None = None


def run_finals_nest_local(
    inp_json_str: str,
    job: MarkerJob,
    bin_path: str = DEFAULT_BIN,
    timeout_sec: float | None = None,
) -> MarkerResult:
    with tempfile.TemporaryDirectory() as td:
        in_p = os.path.join(td, "in.json")
        out_p = os.path.join(td, "out.json")
        with open(in_p, "w", encoding="utf-8") as f:
            f.write(inp_json_str)
        eff_time = float(job.time_sec)
        eff_timeout: float | None = None
        if timeout_sec is not None:
            eff_timeout = max(1.5, float(timeout_sec))
        elif job.max_wall_sec is not None:
            eff_timeout = max(1.5, float(job.max_wall_sec))
        if eff_timeout is not None:
            eff_time = min(eff_time, max(0.35, eff_timeout - 0.8))
        cmd = [
            bin_path, in_p,
            "--ratio", json.dumps(job.ratio, separators=(",", ":")),
            "--mode", job.mode,
            "--time", f"{eff_time:.3f}",
            "--threads", str(max(1, job.threads)),
            "--seed", str(job.seed),
            "--out", out_p,
        ]
        if job.piece_angles:
            cmd += ["--piece-angles", json.dumps(job.piece_angles, separators=(",", ":"))]
        if job.locked:
            lk_p = os.path.join(td, "locked.json")
            with open(lk_p, "w", encoding="utf-8") as f:
                f.write(json.dumps(job.locked))
            cmd += ["--locked", lk_p]
        if job.stitch_blocks:
            sb_paths = []
            for bi, pls in enumerate(job.stitch_blocks):
                bp = os.path.join(td, f"blk_{bi}.json")
                with open(bp, "w", encoding="utf-8") as f:
                    f.write(json.dumps({"placements": pls}, separators=(",", ":")))
                sb_paths.append(bp)
            cmd += ["--stitch", ",".join(sb_paths)]
        if job.stale_sec is not None:
            cmd += ["--stale-sec", f"{job.stale_sec:.3f}"]
        if job.profile:
            cmd += ["--profile", str(job.profile)]
        if job.symmetry:
            cmd += ["--symmetry", str(job.symmetry)]
        if job.min_gap_mm and job.min_gap_mm > 0.0:
            cmd += ["--min-gap", f"{float(job.min_gap_mm):.4f}"]
        if job.warm_step is not None and 0.0 < float(job.warm_step) < 0.2:
            cmd += ["--warm-step", f"{float(job.warm_step):.5f}"]

        proc = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=eff_timeout)
        telem = json.loads(proc.stdout.strip().splitlines()[-1])
        out = json.loads(open(out_p, encoding="utf-8").read())
        return MarkerResult(
            job_key=job.job_key,
            ratio=dict(job.ratio),
            placements=out["placements"],
            length_mm=float(telem["length_mm"]),
            util_pct=float(telem["util_pct"]),
            piece_area_mm2=float(telem["piece_area_mm2"]),
            sparrow_len_mm=float(telem["sparrow_len_mm"]),
            squeezed_mm=float(telem["squeezed_mm"]),
            max_viol_mm=float(telem["max_viol_mm"]),
            sec=float(telem["sec"]),
            worker="local",
        )


class MarkerExecutor:
    def run_batch(self, inp: dict[str, Any], jobs: list[MarkerJob]) -> list[MarkerResult]:
        raise NotImplementedError


class LocalExecutor(MarkerExecutor):
    """Runs marker jobs concurrently on the local machine."""

    def __init__(
        self,
        bin_path: str = DEFAULT_BIN,
        max_concurrent: int = 2,
        threads_per_job: int = 2,
    ) -> None:
        self.bin_path = bin_path
        self.max_concurrent = max(1, max_concurrent)
        self.threads_per_job = max(1, threads_per_job)

    def run_batch(self, inp: dict[str, Any], jobs: list[MarkerJob]) -> list[MarkerResult]:
        if not jobs:
            return []
        inp_str = json.dumps(inp, separators=(",", ":"))
        # If only 1 job, give it all local worker threads (max_concurrent * threads_per_job)
        total_cores = self.max_concurrent * self.threads_per_job
        conc = min(self.max_concurrent, len(jobs))
        per_job_th = max(1, total_cores // conc)

        def _one(j: MarkerJob) -> MarkerResult:
            eff = MarkerJob(
                job_key=j.job_key,
                ratio=j.ratio,
                mode=j.mode,
                time_sec=j.time_sec,
                threads=j.threads if j.threads > 0 else per_job_th,
                seed=j.seed,
                piece_angles=j.piece_angles,
                locked=j.locked,
                stitch_blocks=j.stitch_blocks,
                stale_sec=j.stale_sec,
                profile=j.profile,
                symmetry=j.symmetry,
                min_gap_mm=j.min_gap_mm,
                warm_step=j.warm_step,
                run_id=j.run_id,
                max_wall_sec=j.max_wall_sec,
            )
            return run_finals_nest_local(inp_str, eff, self.bin_path)

        results: list[MarkerResult] = []
        with ThreadPoolExecutor(max_workers=conc) as ex:
            futs = [ex.submit(_one, j) for j in jobs]
            for fut in as_completed(futs):
                results.append(fut.result())
        return results


class HttpClusterExecutor(MarkerExecutor):
    """Dispatches marker jobs to remote HTTP workers (`worker.py`), with local fallback
    if any remote node is unreachable or times out."""

    def __init__(
        self,
        worker_urls: list[str],
        local_fallback: LocalExecutor | None = None,
        include_local: bool = True,
    ) -> None:
        self.worker_urls = [u.rstrip("/") for u in worker_urls if u.strip()]
        self.local_fallback = local_fallback or LocalExecutor()
        self.include_local = include_local
        self._lock = threading.Lock()
        self._busy: dict[str, int] = {u: 0 for u in self.worker_urls}
        self._cap: dict[str, int] = {}
        self._threads: dict[str, int] = {}
        self._refresh_workers()

    def _refresh_workers(self) -> None:
        for u in list(self.worker_urls):
            try:
                req = urllib.request.Request(f"{u}/health", method="GET")
                with urllib.request.urlopen(req, timeout=2.0) as resp:
                    info = json.loads(resp.read().decode("utf-8"))
                    self._cap[u] = max(1, int(info.get("slots", 2)))
                    self._threads[u] = max(1, int(info.get("threads_per_slot", 4)))
            except Exception:
                self._cap[u] = 0
                self._threads[u] = 2

    def _pick_remote(self) -> tuple[str | None, int]:
        with self._lock:
            best_u = None
            best_load = 1e9
            for u in self.worker_urls:
                cap = self._cap.get(u, 0)
                if cap <= 0:
                    continue
                busy = self._busy.get(u, 0)
                if busy < cap:
                    load = busy / cap
                    if load < best_load:
                        best_load = load
                        best_u = u
            if best_u is not None:
                self._busy[best_u] = self._busy.get(best_u, 0) + 1
                return best_u, self._threads.get(best_u, 4)
        return None, 0

    def _release_remote(self, url: str) -> None:
        with self._lock:
            self._busy[url] = max(0, self._busy.get(url, 1) - 1)

    def _post_job(self, url: str, inp: dict[str, Any], job: MarkerJob, threads: int) -> MarkerResult:
        payload = json.dumps({
            "input": inp,
            "ratio": job.ratio,
            "mode": job.mode,
            "time_sec": job.time_sec,
            "threads": job.threads if job.threads > 0 else threads,
            "seed": job.seed,
            "piece_angles": job.piece_angles,
            "locked": job.locked,
            "stitch_blocks": job.stitch_blocks,
            "stale_sec": job.stale_sec,
            "profile": job.profile,
            "symmetry": job.symmetry,
            "min_gap_mm": job.min_gap_mm,
            "warm_step": job.warm_step,
            "run_id": job.run_id,
            "max_wall_sec": job.max_wall_sec,
        }, separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(
            f"{url}/solve",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        if job.max_wall_sec is not None:
            timeout = max(1.5, float(job.max_wall_sec) + 0.8)
        else:
            timeout = max(25.0, job.time_sec * 2.5 + 15.0)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return MarkerResult(
            job_key=job.job_key,
            ratio=dict(job.ratio),
            placements=data["placements"],
            length_mm=float(data["length_mm"]),
            util_pct=float(data["util_pct"]),
            piece_area_mm2=float(data["piece_area_mm2"]),
            sparrow_len_mm=float(data["sparrow_len_mm"]),
            squeezed_mm=float(data["squeezed_mm"]),
            max_viol_mm=float(data["max_viol_mm"]),
            sec=float(data["sec"]),
            worker=url,
            sym_placements=data.get("sym_placements"),
        )

    def run_batch(self, inp: dict[str, Any], jobs: list[MarkerJob]) -> list[MarkerResult]:
        if not jobs:
            return []
        self._refresh_workers()
        remote_slots = sum(self._cap.values())
        local_slots = self.local_fallback.max_concurrent if self.include_local else 0
        total_slots = max(1, remote_slots + local_slots)
        inp_str = json.dumps(inp, separators=(",", ":"))
        local_sem = threading.Semaphore(max(1, local_slots if local_slots > 0 else 1))

        def _dispatch(job: MarkerJob) -> MarkerResult:
            url, wth = self._pick_remote()
            if url is not None:
                try:
                    return self._post_job(url, inp, job, wth)
                except Exception:
                    with self._lock:
                        self._cap[url] = 0  # temporarily mark unhealthy
                finally:
                    self._release_remote(url)
            # Local fallback
            with local_sem:
                eff = MarkerJob(
                    job_key=job.job_key,
                    ratio=job.ratio,
                    mode=job.mode,
                    time_sec=job.time_sec,
                    threads=job.threads if job.threads > 0 else self.local_fallback.threads_per_job,
                    seed=job.seed,
                    piece_angles=job.piece_angles,
                    locked=job.locked,
                    stitch_blocks=job.stitch_blocks,
                    stale_sec=job.stale_sec,
                    profile=job.profile,
                    symmetry=job.symmetry,
                    min_gap_mm=job.min_gap_mm,
                    warm_step=job.warm_step,
                    run_id=job.run_id,
                    max_wall_sec=job.max_wall_sec,
                )
                return run_finals_nest_local(inp_str, eff, self.local_fallback.bin_path)

        out: list[MarkerResult] = []
        with ThreadPoolExecutor(max_workers=min(total_slots, len(jobs))) as ex:
            futs = [ex.submit(_dispatch, j) for j in jobs]
            for fut in as_completed(futs):
                out.append(fut.result())
        return out


class OrchestratorClient(MarkerExecutor):
    """Lightweight client used by Planner to submit marker tasks to the standalone
    Cluster Orchestrator (`orchestrator.py`) without knowing worker IPs or CPU load.

    Automatically falls back to `local_fallback` if the Orchestrator is unreachable.
    """

    def __init__(
        self,
        base_url: str,
        local_fallback: LocalExecutor | None = None,
    ) -> None:
        self.base_url = base_url.strip().rstrip("/")
        self.local_fallback = local_fallback or LocalExecutor()
        self._lock = threading.Lock()
        self._health_cache: dict[str, Any] | None = None
        self._health_ts: float = 0.0

    def get_health(self, max_age_sec: float = 3.0, timeout: float = 0.6) -> dict[str, Any] | None:
        now = time.time()
        with self._lock:
            if self._health_cache is not None and (now - self._health_ts) < max_age_sec:
                return dict(self._health_cache)
        try:
            req = urllib.request.Request(f"{self.base_url}/health", method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            with self._lock:
                self._health_cache = data
                self._health_ts = now
            return data
        except Exception:
            with self._lock:
                self._health_cache = None
                self._health_ts = now
            return None

    def get_status(self, timeout: float = 1.5) -> dict[str, Any] | None:
        try:
            req = urllib.request.Request(f"{self.base_url}/status", method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

    def is_available(self) -> bool:
        h = self.get_health(max_age_sec=4.0, timeout=0.4)
        return bool(h and h.get("ok") and int(h.get("total_max_threads", 0)) > 0)

    def total_threads(self) -> int:
        h = self.get_health(max_age_sec=3.0, timeout=0.5)
        if not h or not h.get("ok"):
            return 0
        return max(0, int(h.get("total_max_threads", 0)))

    def cancel_run(self, run_id: str, timeout: float = 0.45) -> bool:
        """Best-effort cooperative cancel broadcast to Orchestrator (`POST /cancel`).
        Never raises; ignores 404 or connection/timeout errors for backward compatibility."""
        if not run_id:
            return False
        try:
            payload = json.dumps({"run_id": str(run_id)}, separators=(",", ":")).encode("utf-8")
            req = urllib.request.Request(
                f"{self.base_url}/cancel",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            eff_to = min(0.5, max(0.15, float(timeout)))
            with urllib.request.urlopen(req, timeout=eff_to) as resp:
                return 200 <= int(getattr(resp, "status", 200)) < 300
        except urllib.error.HTTPError as he:
            if he.code == 404:
                return False
            return False
        except Exception:
            return False

    def run_one(self, inp: dict[str, Any], job: MarkerJob, inp_str: str | None = None) -> MarkerResult:
        t_enter = time.monotonic()
        deadline = (t_enter + float(job.max_wall_sec)) if job.max_wall_sec is not None else None
        if deadline is not None and (deadline - t_enter) < 0.8:
            raise TimeoutError("max_wall_sec exhausted before dispatch")

        body_dict: dict[str, Any] = {
            "job_key": job.job_key,
            "input": inp,
            "ratio": job.ratio,
            "mode": job.mode,
            "time_sec": job.time_sec,
            "threads": max(1, int(job.threads)),
            "seed": job.seed,
            "piece_angles": job.piece_angles,
            "locked": job.locked,
            "stitch_blocks": job.stitch_blocks,
            "stale_sec": job.stale_sec,
            "profile": job.profile,
            "symmetry": job.symmetry,
            "min_gap_mm": job.min_gap_mm,
            "warm_step": job.warm_step,
        }
        if job.run_id:
            body_dict["run_id"] = job.run_id
        if job.max_wall_sec is not None:
            body_dict["max_wall_sec"] = round(float(job.max_wall_sec), 3)

        payload = json.dumps(body_dict, separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/dispatch",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        if deadline is not None:
            # Strict read timeout bound by remaining wall-clock budget (+0.8s response transfer)
            timeout = max(1.2, float(job.max_wall_sec) + 0.8)
        else:
            timeout = max(25.0, job.time_sec * 2.5 + 15.0)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return MarkerResult(
                job_key=job.job_key,
                ratio=dict(job.ratio),
                placements=data["placements"],
                length_mm=float(data["length_mm"]),
                util_pct=float(data["util_pct"]),
                piece_area_mm2=float(data["piece_area_mm2"]),
                sparrow_len_mm=float(data["sparrow_len_mm"]),
                squeezed_mm=float(data["squeezed_mm"]),
                max_viol_mm=float(data["max_viol_mm"]),
                sec=float(data["sec"]),
                worker=str(data.get("worker") or self.base_url),
                sym_placements=data.get("sym_placements"),
            )
        except urllib.error.HTTPError as he:
            if he.code in (408, 499):
                raise TimeoutError(f"orchestrator deadline/cancel ({he.code})") from he
            if deadline is not None:
                rem_after = deadline - time.monotonic()
                if rem_after < 2.0:
                    raise TimeoutError(f"deadline exceeded after HTTP {he.code}") from he
                s = inp_str if inp_str is not None else json.dumps(inp, separators=(",", ":"))
                fb_job = MarkerJob(
                    job_key=job.job_key,
                    ratio=job.ratio,
                    mode=job.mode,
                    time_sec=min(job.time_sec, max(0.4, rem_after - 1.2)),
                    threads=job.threads,
                    seed=job.seed,
                    piece_angles=job.piece_angles,
                    locked=job.locked,
                    stitch_blocks=job.stitch_blocks,
                    stale_sec=job.stale_sec,
                    profile=job.profile,
                    symmetry=job.symmetry,
                    min_gap_mm=job.min_gap_mm,
                    warm_step=job.warm_step,
                    run_id=job.run_id,
                    max_wall_sec=rem_after,
                )
                return run_finals_nest_local(s, fb_job, self.local_fallback.bin_path, timeout_sec=rem_after)
            s = inp_str if inp_str is not None else json.dumps(inp, separators=(",", ":"))
            return run_finals_nest_local(s, job, self.local_fallback.bin_path)
        except Exception as exc:
            if deadline is not None:
                rem_after = deadline - time.monotonic()
                if rem_after < 2.0:
                    raise TimeoutError(f"orchestrator failed near deadline: {exc}") from exc
                s = inp_str if inp_str is not None else json.dumps(inp, separators=(",", ":"))
                fb_job = MarkerJob(
                    job_key=job.job_key,
                    ratio=job.ratio,
                    mode=job.mode,
                    time_sec=min(job.time_sec, max(0.4, rem_after - 1.2)),
                    threads=job.threads,
                    seed=job.seed,
                    piece_angles=job.piece_angles,
                    locked=job.locked,
                    stitch_blocks=job.stitch_blocks,
                    stale_sec=job.stale_sec,
                    profile=job.profile,
                    symmetry=job.symmetry,
                    min_gap_mm=job.min_gap_mm,
                    warm_step=job.warm_step,
                    run_id=job.run_id,
                    max_wall_sec=rem_after,
                )
                return run_finals_nest_local(s, fb_job, self.local_fallback.bin_path, timeout_sec=rem_after)
            s = inp_str if inp_str is not None else json.dumps(inp, separators=(",", ":"))
            return run_finals_nest_local(s, job, self.local_fallback.bin_path)

    def run_batch(self, inp: dict[str, Any], jobs: list[MarkerJob]) -> list[MarkerResult]:
        if not jobs:
            return []
        inp_str = json.dumps(inp, separators=(",", ":"))
        tot_th = self.total_threads()
        avg_th = max(1, int(jobs[0].threads or 1))
        conc = max(1, min(len(jobs), max(4, tot_th // avg_th)))
        out: list[MarkerResult] = []
        with ThreadPoolExecutor(max_workers=conc) as ex:
            futs = [ex.submit(self.run_one, inp, j, inp_str) for j in jobs]
            for fut in as_completed(futs):
                out.append(fut.result())
        return out
