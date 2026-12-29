"""kind=table_curve: how efficiency changes with the cutting-table length (the "table length advisor").

Flow
  1. probe   : one unlimited planner run (a share of the budget) finds the markers of 1..3 sets and the shortest table that holds every size.
  2. lengths : 5..7 informative lengths (thresholds where 1, 2, 3 sets of the largest size fit, the current table, a few around it),
               or the lengths the caller gave.
  3. runs    : the planner runs once per length, shortest first, each with a share of the budget. All nested markers go into one pool; a
               run is seeded with every pooled marker that fits its length (a marker valid for a shorter table is valid for a longer one).
  4. each point is the integer programme over the pool restricted to markers <= length, built into a plan and checked by the independent
               validator. Final pass: the pool is complete, so a longer table can never be worse than a shorter one.
Points appear one by one in `job.curve` (state["curve"]). A length whose own run did not happen (stopped early) is shown as a guaranteed floor.
"""

from __future__ import annotations
import dataclasses, math, time
from ..core import to_placements
from ..job import Job
from ..plans import build_plan
from ..planner import Column, Infeasible, Planner

NOISE_POINTS = 1.0  # differences below this are not a verdict: two runs of one cell differed by 0.9 points (issue #53)
PROBE_SHARE = 0.12
RESERVE_S = 4.0  # kept for the final pass (integer programmes and validation)
SEED_SLACK = (
    1.05  # markers up to 5 % longer than the table are seeded too: the planner tries to compress them below the limit
)
MIN_POINTS, MAX_POINTS, MAX_USER_POINTS = 5, 7, 12
MIN_RUN_S = 3.0
DISCLAIMER = (
    "Mỗi giá trị là mức tối thiểu chắc chắn đạt từ một lượt chạy ngắn; chạy đầy đủ thường cao hơn khoảng 1 đến 3 điểm. "
    "Chênh lệch dưới 1 điểm nằm trong sai số nên không được coi là lợi."
)


# ------------------------------------------------------------------ text helpers (Vietnamese number format: 1.234,5)
def _n(x: float, d: int = 0) -> str:
    return f"{x:,.{d}f}".replace(",", "§").replace(".", ",").replace("§", ".")


def _mm(x: float) -> str:
    return _n(x) + " mm"


def up10(x: float) -> float:
    return float(math.ceil(x / 10 - 1e-9) * 10)


# ------------------------------------------------------------------ recommendation (pure rules over the points)
def recommend(
    points: list[dict], current_mm: float | None, min_single_mm: float | None = None, noise: float = NOISE_POINTS
) -> dict:
    """Plain-Vietnamese advice from computed points only. Never mentions a length that has no value."""
    ok = [p for p in points if p.get("efficiency") is not None and p.get("valid")]
    out = {
        "text": "",
        "worth_changing": False,
        "recommended_mm": None,
        "best_mm": None,
        "delta_points": None,
        "delta_fabric_m": None,
        "noise_points": noise,
        "disclaimer": DISCLAIMER,
    }
    if not ok:
        out["text"] = "Chưa có điểm nào tính xong, chưa thể khuyến nghị."
        return out
    best = max(p["efficiency"] for p in ok)
    best_p = min((p for p in ok if p["efficiency"] >= best - 1e-9), key=lambda p: p["length_mm"])
    rec = min((p for p in ok if p["efficiency"] >= best - noise), key=lambda p: p["length_mm"])
    out["best_mm"], out["recommended_mm"] = best_p["length_mm"], rec["length_mm"]
    cur = next((p for p in ok if current_mm is not None and abs(p["length_mm"] - current_mm) < 0.5), None)
    caveat = (
        " (giá trị chắc chắn đạt, chưa giác riêng cho chiều dài này)"
        if any(p["source"] == "floor" for p in (rec, cur) if p)
        else ""
    )
    if cur is None:
        out["text"] = "Chưa có số liệu ở bàn hiện tại nên chưa so sánh được; các điểm sẽ hiện dần khi tính xong."
        return out
    gap = best - cur["efficiency"]
    out["delta_points"] = round(rec["efficiency"] - cur["efficiency"], 3)
    out["delta_fabric_m"] = round(cur["fabric_m"] - rec["fabric_m"], 2)  # > 0: the recommended table saves fabric
    if gap <= noise or out["delta_points"] <= noise:
        out["text"] = (
            f"Không đáng đổi: bàn hiện tại {_mm(cur['length_mm'])} cho {_n(cur['efficiency'], 2)}%, {'gần bằng' if gap < 0.05 else 'chỉ kém'} mức tốt nhất {_n(best, 2)}%"
            f"{', ' if gap < 0.05 else ' khoảng ' + _n(gap, 1) + ' điểm, '}chênh lệch chưa vượt mức sai số {_n(noise, 1)} điểm.{caveat}"
        )
        if rec["length_mm"] < 0.9 * cur["length_mm"]:
            out["text"] += (
                f" Nếu cần bàn ngắn hơn thì {_mm(rec['length_mm'])} vẫn đạt {_n(rec['efficiency'], 2)}%, trong mức sai số."
            )
        out["recommended_mm"] = cur["length_mm"] if rec["length_mm"] >= 0.9 * cur["length_mm"] else rec["length_mm"]
        out["delta_points"] = (
            round(best - cur["efficiency"], 3) if rec["length_mm"] >= 0.9 * cur["length_mm"] else out["delta_points"]
        )
        if rec["length_mm"] >= 0.9 * cur["length_mm"]:
            out["delta_fabric_m"] = 0.0
        return out
    saved = out["delta_fabric_m"]
    fabric = f"tiết kiệm khoảng {_n(saved, 1)} m vải" if saved > 0 else f"tốn thêm khoảng {_n(-saved, 1)} m vải"
    out["worth_changing"] = True
    out["text"] = (
        f"Nên dùng bàn {_mm(rec['length_mm'])}: hiệu suất {_n(rec['efficiency'], 2)}% so với {_n(cur['efficiency'], 2)}% ở bàn hiện tại "
        f"{_mm(cur['length_mm'])} (hơn {_n(out['delta_points'], 1)} điểm, vượt mức sai số {_n(noise, 0)} điểm), {fabric} cho cả đơn hàng.{caveat}"
    )
    if rec["length_mm"] > cur["length_mm"]:
        out["text"] += (
            f" Bàn dài hơn nữa chỉ hơn thêm tối đa {_n(max(best - rec['efficiency'], 0), 1)} điểm, chưa đáng kể."
        )
    if min_single_mm and cur["length_mm"] < 1.5 * min_single_mm:
        out["text"] += " Bàn hiện tại gần mức chỉ vừa một bộ nên mất nhiều."
    return out


# ------------------------------------------------------------------ the run
class _Curve:
    def __init__(self, job: Job):
        self.job = job
        self.pool: dict[tuple, Column] = {}
        self.points: dict[float, dict] = {}
        self.sols: dict[float, dict] = {}
        self.base_lim = {**job.lim, "max_length": None}
        self.ev: Planner | None = None
        self.thresholds: list[dict] = []
        self.min_single: float | None = None
        self.current: float | None = None
        self.current_source = "user"
        self.reference = None
        self.planned: list[float] = []
        self.plan_at_current: dict | None = None
        self.done = False

    # -- pool
    def absorb(self, p: Planner):
        for n, c in p.cols.items():
            if c.placed and (n not in self.pool or c.L < self.pool[n].L - 1e-6):
                self.pool[n] = c

    def seed(self, p: Planner, B: float):
        for n, c in self.pool.items():
            if c.L <= B * SEED_SLACK:
                p.cols[n] = dataclasses.replace(c)
                if c.seconds > 0:
                    p.model.add(n, c.seconds / max(1.0, float(p.pc @ n)), p.util(n, c.L))

    def fitting(self, B: float) -> dict:
        return {n: c for n, c in self.pool.items() if c.placed and c.L <= B + 1e-9}

    # -- points
    def solve(self, B: float) -> dict | None:
        us = self.fitting(B)
        if not us:
            return None
        y = self.ev.ilp(us)
        prev = max(
            (b for b in self.sols if b < B), default=None
        )  # carry over: a solution of a shorter table is valid here
        best = y
        for cand in ([self.sols[prev]] if prev is not None else []) + ([self.sols[B]] if B in self.sols else []):
            if (
                cand
                and all(n in us or n in self.pool for n in cand)
                and (best is None or self._fabric(cand) < self._fabric(best) - 1e-6)
            ):
                best = cand
        return best

    def _fabric(self, y: dict) -> float:
        return sum(self.pool[n].L * v for n, v in y.items())

    def make_point(self, B: float, y: dict, source: str) -> tuple[dict, dict]:
        job, ev = self.job, self.ev
        longest_first = sorted(y.items(), key=lambda t: -self.pool[t[0]].L * t[1])
        specs = [
            (dict(zip(ev.S, n)), v, to_placements(ev.items(n, self.pool[n].flips), self.pool[n].placed))
            for n, v in longest_first
        ]
        plan = build_plan(
            job.o,
            job.req,
            {**job.lim, "max_length": B},
            job.mode,
            job.piece_rot,
            specs,
            plan_id="T1",
            name=f"Bàn {B:.0f} mm",
            description="Phương án ít vải nhất ở chiều dài bàn này",
            recommended=True,
            whole_order=True,
            minutes=job.elapsed() / 60,
        )
        m = plan["metrics"]
        pt = {
            "length_mm": B,
            "status": "ok",
            "efficiency": round(m["efficiency"], 3),
            "fabric_m": round(m["total_fabric_m"], 2),
            "longest_marker_mm": round(max(k["length_mm"] for k in plan["markers"]), 1),
            "n_markers": m["n_markers"],
            "n_spreads": m["n_spreads"],
            "valid": bool(plan["validation"]["ok"]),
            "source": source,
        }
        return pt, plan

    def refresh(self, B: float, source: str):
        y = self.solve(B)
        if y is None:
            self.points[B] = {
                "length_mm": B,
                "status": "infeasible",
                "efficiency": None,
                "fabric_m": None,
                "longest_marker_mm": None,
                "n_markers": None,
                "n_spreads": None,
                "valid": False,
                "source": source,
                "note": "Không vừa một bộ",
            }
            return
        self.sols[B] = y
        pt, plan = self.make_point(B, y, source)
        self.points[B] = pt
        if self.current is not None and abs(B - self.current) < 0.5:
            self.plan_at_current = plan

    def publish(self, running: str | None = None):
        pts = [self.points[b] for b in sorted(self.points)]
        self.job.curve = {
            "current_mm": self.current,
            "current_source": self.current_source,
            "min_single_set_mm": self.min_single,
            "thresholds": self.thresholds,
            "noise_points": NOISE_POINTS,
            "points": pts,
            "pending_mm": [b for b in self.planned if b not in self.points],
            "running_mm": running,
            "recommendation": recommend(pts, self.current, self.min_single),
            "reference_job": self.reference,
            "done": self.done,
        }

    # -- lengths
    def choose_lengths(self) -> list[float]:
        job, ev = self.job, self.ev
        cur = self.current
        req = job.req
        given = sorted({float(x) for x in req.get("lengths") or []})
        if given:
            if cur is not None and job.lim["max_length"] and cur not in given:
                given.append(cur)
            return sorted(given)[:MAX_USER_POINTS]
        big = max(range(len(ev.S)), key=lambda i: ev.A[i])
        cand: list[tuple[float, int]] = []  # (length, priority: lower = keep)
        singles = [min((c.L for n, c in self.pool.items() if n[i]), default=None) for i in range(len(ev.S))]
        self.min_single = up10(max(singles)) if all(singles) else None
        for k in (1, 2, 3):
            e = tuple(k if i == big else 0 for i in range(len(ev.S)))
            if k > ev.q[big]:
                continue
            L = self.pool[e].L if e in self.pool else (ev.A[big] * k / (ev.W if hasattr(ev, "W") else job.o.W) / 0.88)
            if k == 1 and self.min_single:
                L = max(L, self.min_single)
            cand.append((up10(L), 0))
            self.thresholds.append({"sets": k, "length_mm": up10(L), "measured": e in self.pool})
        if cur:
            cand.append((cur, 0))
        base = cur or max(L for L, _ in cand)
        for f, pr in ((0.75, 1), (1.25, 1), (1.5, 2), (0.5, 2)):
            cand.append((up10(base * f), pr))
        floor = self.min_single or 0
        cand = [(L, pr) for L, pr in cand if L >= floor - 1e-9]
        cand.sort(key=lambda t: (t[1], abs(t[0] - base)))
        chosen: list[float] = []
        for L, pr in cand:
            if any(abs(L - c) <= 0.04 * max(L, c) for c in chosen):
                continue
            if len(chosen) < MAX_POINTS:
                chosen.append(L)
        chosen.sort()
        while len(chosen) < MIN_POINTS and len(chosen) >= 2:  # fill the widest gap with its midpoint
            i = max(range(len(chosen) - 1), key=lambda j: chosen[j + 1] / chosen[j])
            mid = up10(math.sqrt(chosen[i] * chosen[i + 1]))
            if mid in chosen or mid >= chosen[i + 1]:
                break
            chosen.insert(i + 1, mid)
        return chosen


def _weight(b: float, floor: float, focus: list[float]) -> float:
    """Share of the budget: longer tables hold more sets (1 to 3 times), and the current length and the lengths where 1..3 sets start to fit get double."""
    w = min(3.0, max(1.0, b / floor)) if floor else 1.0
    return w * (2.0 if any(abs(b - f) < 0.5 for f in focus) else 1.0)


def _reference(job: Job, job_id: str) -> tuple[dict | None, float | None]:
    from ..jobs import JOBS

    found = (
        JOBS.service.get(job_id, job.workspace_id) if JOBS.service else None
    )  # the worker thread has no request context: name the owner explicitly
    if found is None:
        raise ValueError(f"Không tìm thấy lượt tính {job_id} để lấy bàn cắt hiện tại.")
    st = found.state()
    if st["status"] != "done" or not st.get("plans"):
        raise ValueError(f"Lượt tính {job_id} chưa xong hoặc không có phương án.")
    plan = st["plans"][0]
    L = (found.req.get("limits") or {}).get("max_length") or plan["suggested"].get("max_length")
    return {
        "job_id": job_id,
        "efficiency": round(plan["metrics"]["efficiency"], 3),
        "fabric_m": round(plan["metrics"]["total_fabric_m"], 2),
        "max_length_mm": L,
    }, L


def run(job: Job):
    cv = _Curve(job)
    req = job.req
    if req.get("from_job_id"):
        cv.reference, L = _reference(job, req["from_job_id"])
        if not job.lim["max_length"] and L:
            cv.current, cv.current_source = float(L), "job"
    if job.lim["max_length"]:
        cv.current, cv.current_source = float(job.lim["max_length"]), "user"
    seed0 = 0
    probe_s = max(MIN_RUN_S, PROBE_SHARE * job.budget)
    job.phase = "Giác các sơ đồ ngắn để dò ngưỡng"
    probe = Planner(job.o, job.mode, cv.base_lim, job.prot, probe_s, seed=seed0)
    cv.ev = probe
    job.add_stopper(probe.stop)
    probe.t0 = job.t0 or time.time()
    try:
        probe.run()
    except Infeasible:
        raise
    cv.absorb(probe)
    if cv.current is None:  # no table given: the longest marker an unlimited plan uses
        y = probe.ilp(cv.fitting(math.inf))
        cv.current, cv.current_source = (up10(max(cv.pool[n].L for n in y)) if y else None), "auto"
    lengths = cv.choose_lengths()
    cv.planned = list(lengths)
    job.say(f"Tính {len(lengths)} chiều dài bàn: " + ", ".join(f"{b:.0f}" for b in lengths) + " mm")
    cv.publish()
    floor = cv.min_single or 0
    focus = [t["length_mm"] for t in cv.thresholds] + ([cv.current] if cv.current else [])
    runnable = [b for b in lengths if b >= floor - 1e-9]
    for b in lengths:
        if b < floor - 1e-9:
            cv.points[b] = {
                "length_mm": b,
                "status": "infeasible",
                "efficiency": None,
                "fabric_m": None,
                "longest_marker_mm": None,
                "n_markers": None,
                "n_spreads": None,
                "valid": False,
                "source": "none",
                "note": "Không vừa một bộ",
            }
    deadline = job.t0 + job.budget - RESERVE_S
    for i, b in enumerate(runnable):
        if job.stop_flag:
            break
        left = deadline - time.time()
        share = left * _weight(b, floor, focus) / sum(_weight(x, floor, focus) for x in runnable[i:])
        if share < MIN_RUN_S and i:
            share = max(1.0, share)
        job.phase = f"Giác với bàn {b:.0f} mm ({i + 1}/{len(runnable)})"
        cv.publish(running=b)
        p = Planner(job.o, job.mode, {**cv.base_lim, "max_length": b}, job.prot, max(1.0, share), seed=i + 1)
        cv.seed(p, b)
        job.add_stopper(p.stop)
        measured = True
        try:
            p.run()
        except Infeasible as e:
            job.say(f"Bàn {b:.0f} mm: {e}")
            measured = False
        cv.absorb(p)
        cv.refresh(b, "measured" if measured else "floor")
        cv.publish()
        pt = cv.points[b]
        if pt["efficiency"] is not None:
            job.say(f"Bàn {b:.0f} mm: {pt['efficiency']:.2f}%, {pt['fabric_m']:.1f} m vải")
        if cv.current and abs(b - cv.current) < 0.5 and pt["efficiency"] is not None:
            job.note_efficiency(pt["efficiency"])
    job.phase = "Kiểm tra lần cuối và đối chiếu các điểm"
    for b in runnable:  # the pool is complete now: lengths not run get a floor, the rest may improve
        old = cv.points.get(b)
        before = None if old is None else old.get("fabric_m")
        if old is None:
            cv.refresh(b, "floor")
        else:
            y = cv.solve(b)
            if y is not None and (before is None or cv._fabric(y) / 1000 < before - 1e-6):
                cv.sols[b] = y
                cv.refresh(b, old["source"])
    cv.done = True
    cv.publish()
    if cv.plan_at_current:
        job.plans = [cv.plan_at_current]
    if not any(p["efficiency"] is not None for p in cv.points.values()):
        raise Infeasible("Không tính được chiều dài bàn nào. Hãy tăng thời gian tính.")
