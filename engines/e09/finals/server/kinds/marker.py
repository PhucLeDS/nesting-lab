"""kind=marker: nest ONE marker for given (or software-proposed) numbers of sets per size."""

from __future__ import annotations
import threading, time
from concurrent.futures import ThreadPoolExecutor
from ..core import MarkerRun, Order, to_placements
from ..job import Job
from ..plans import mix_text
from ..planner import PROCS, Column, Infeasible, Planner
from ..polish import polish_columns


def run(job: Job):
    counts = {s: int(v) for s, v in (job.req.get("counts") or {}).items() if int(v or 0) > 0}
    start = None
    if counts:
        job.phase = "Giác sơ đồ"
    else:
        job.phase = "Tìm tỷ lệ cỡ"
        counts, start = _propose_mix(job)
    sets = sum(counts.values())
    if job.lim["max_sets"] and sets > job.lim["max_sets"]:
        raise Infeasible(f"Sơ đồ có {sets} bộ, vượt số bộ tối đa {job.lim['max_sets']}.")
    order = job.o = Order.parse({**job.req["input"], "order": counts}, job.o.name)  # the marker's own mini order
    planner = Planner(order, job.mode, {**job.lim, "max_length": None}, job.prot, job.budget)
    planner.precheck()
    planner.t0 = job.t0
    job.add_stopper(planner.stop)
    mix = tuple(counts[s] for s in order.sizes)
    seeds = {}
    if start is not None:
        seeds[mix] = _copy_column(start, mix)
    elif sets >= 3 and not job.stop_flag:
        seeds[mix] = _build_from_small_markers(job, planner, order, mix, sets)
    job.phase = "Nén sơ đồ"
    best = _MarkerSearch(job, planner, order, counts, mix, sets, seeds, from_proposal=start is not None).run()
    if not best or not best.placed:
        raise Infeasible("Không giác được sơ đồ với tỷ lệ này.")
    if job.lim["max_length"] and best.L > job.lim["max_length"]:
        raise Infeasible(
            f"Sơ đồ ngắn nhất tìm được dài {best.L:.0f} mm, vượt chiều dài bàn cắt {job.lim['max_length']:.0f} mm."
        )
    spec = (counts, 1, to_placements(planner.items(mix, best.flips), best.placed))
    job.plans = [
        job.make_plan(order, [spec], "M1", "Sơ đồ theo tỷ lệ cỡ", mix_text(mix, order.sizes), True, whole_order=False)
    ]


def _propose_mix(job: Job):
    """No counts given: explore short markers of the whole order and take the best size mix. Also fills job.mixes."""
    planner = Planner(job.o, job.mode, job.lim, job.prot, job.budget * 0.45, k_cap=4, end_share=0)
    job.add_stopper(planner.stop)
    planner.run()
    usable = planner.usable()
    multi = [n for n in usable if sum(n) > 1] or list(usable)
    if not multi:
        raise Infeasible("Không tìm được tỷ lệ cỡ nào xếp vừa khổ vải.")
    best = max(multi, key=lambda n: planner.util(n, usable[n].L))
    job.mixes = sorted(
        (
            {
                "counts": {s: v for s, v in zip(planner.S, n) if v},
                "sets": sum(n),
                "length_mm": c.L,
                "efficiency": 100 * planner.util(n, c.L),
                "mm_per_set": c.L / sum(n),
                "chosen": n == best,
            }
            for n, c in usable.items()
            if n in multi
        ),
        key=lambda m: -m["efficiency"],
    )
    job.say(
        f"Đề xuất tỷ lệ {mix_text(best, planner.S)}, hiệu suất ban đầu {100 * planner.util(best, usable[best].L):.2f}%"
    )
    return {s: v for s, v in zip(planner.S, best) if v}, usable[best]


def _copy_column(c: Column, mix: tuple) -> Column:
    flips = tuple(f for f, v in zip(c.flips, c.n) if v) if c.flips else ()
    return Column(mix, c.L, flips, c.placed)


def _build_from_small_markers(job: Job, planner: Planner, order: Order, mix: tuple, sets: int) -> Column | None:
    """Nest small markers that add up to the wanted mix, then join them side by side into one starting layout."""
    job.phase = "Giác từng phần"
    small = Planner(
        order, job.mode, {"max_sets": max(2, min(4, (sets + 1) // 2))}, job.prot, job.budget * 0.35, end_share=0
    )
    job.add_stopper(small.stop)
    small.run()
    usable = small.usable()
    parts = [usable[m] for m, v in (small.ilp(usable) or {}).items() for _ in range(v)]
    while len(parts) > 1:
        parts.sort(key=lambda c: sum(c.n))
        a, b = parts[0], parts[1]
        flips, joined = planner.concat(a, b)
        parts = parts[2:] + [
            Column(tuple(x + y for x, y in zip(a.n, b.n)), joined["strip_width"], flips, joined["items"])
        ]
    return parts[0] if parts else None


class _MarkerSearch:
    """PROCS engine runs in parallel, each restarting from the best layout so far; planner.cols[mix] is the shared best."""

    def __init__(self, job, planner, order, counts, mix, sets, seeds, from_proposal):
        self.job, self.planner, self.order, self.counts, self.mix, self.sets = job, planner, order, counts, mix, sets
        self.best = {k: v for k, v in seeds.items() if v is not None}
        self.from_proposal = from_proposal
        self.lock = threading.Lock()

    def run(self) -> Column | None:
        if not self.job.stop_flag:
            with ThreadPoolExecutor(PROCS) as pool:
                list(pool.map(self._worker, range(PROCS)))
            self.job.phase = "Rút ngắn lần cuối"
            if polish_columns(self.planner, [self.mix], max(2.0, self.job.budget - self.job.elapsed() - 1.0)):
                self._record_improvement()
        return self.planner.cols.get(self.mix) or self.best.get(self.mix)

    def _worker(self, index: int):
        job, planner, mix, budget = (
            self.job,
            self.planner,
            self.mix,
            self.job.budget - min(5.0, 0.08 * self.job.budget),
        )  # the rest is for the final shortening
        round_ = 0
        while job.elapsed() < budget - 1.5 and not job.stop_flag:
            left = budget - job.elapsed()
            current = self.best.get(mix)
            fresh = current is None or (round_ == 0 and index % 2 == 1 and not self.from_proposal and self.sets <= 12)
            seconds = max(1.0, min(left - 0.5, left * (0.55 if round_ == 0 else 0.5) if left > 10 else left - 0.5))
            flips = planner.rand_flips(mix) if fresh else current.flips
            warm = None if fresh else {"strip_width": current.L + 0.1, "items": planner.shifted(current)}
            run = MarkerRun(self.order, planner.items(mix, flips), seconds, 1000 * index + round_, 1, 0.5, warm)
            result = _run_with_deadline(job, run, max(0.5, left))
            round_ += 1
            if result and planner.accept(mix, flips, result[1]):
                self._record_improvement()
            elif not result:
                time.sleep(0.2)

    def _record_improvement(self):
        job, planner, mix = self.job, self.planner, self.mix
        with self.lock:
            column = self.best[mix] = planner.cols[mix]
            efficiency = 100 * planner.util(mix, column.L)
            job.set_preview(
                self.counts, column.L, efficiency, to_placements(planner.items(mix, column.flips), column.placed)
            )
            job.note_efficiency(efficiency)
            job.say(f"Dài {column.L / 1000:.3f} m, hiệu suất {efficiency:.2f}%")


def _run_with_deadline(job: Job, run: MarkerRun, deadline_s: float):
    """Run one engine process; kill it when the deadline passes or the job is stopped."""
    killer = threading.Timer(deadline_s, run.stop)
    killer.start()
    job.add_stopper(run.stop)
    try:
        return run.run()
    finally:
        killer.cancel()
