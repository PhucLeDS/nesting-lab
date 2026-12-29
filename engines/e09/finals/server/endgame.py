"""The last part of the search: the markers of the best plan are compressed further, a few at a time with several engine threads each.

Two markers usually carry about three quarters of the wasted fabric, and during the search every marker gets a single thread. At equal total
time this part gave +0.18 points of pooled efficiency (issue #79: 140 s, 8 cores, 10 orders x 2 seeds, 95 % CI 0.05 to 0.30, 15 of 20 pairs)."""

from __future__ import annotations
import threading, time
from concurrent.futures import ThreadPoolExecutor
from .core import MarkerRun

WORKERS = 4  # engine threads per marker; 8 on one marker at a time was no better (+0.09)
MIN_ROUND = 10.0  # end_fill: no further round with less time than this
MIN_SECONDS = 15.0  # shorter than this the search uses the time better (not measured below 49 s)


def share(planner, wanted: float) -> float:
    """Part of the planner's time for the endgame; 0 when the budget is short or there are too few cores to give one marker several."""
    return wanted if planner.procs >= WORKERS and wanted * planner.budget >= MIN_SECONDS else 0.0


def run(planner, seconds: float) -> int:
    """Compress the markers of the current best plan until `seconds` have passed. Returns how many became shorter."""
    from .planner import CFG  # planner imports this module

    fill = bool(CFG["end_fill"])
    end = time.time() + seconds
    layers = planner.ilp(planner.usable())  # the solver counts as endgame time
    if not layers or planner.stop_flag:
        return 0
    lanes = max(1, planner.procs // WORKERS)
    done = set()
    started = set()
    better = []
    weight = {n: (planner.cols[n].L * v) ** 0.7 for n, v in layers.items()}

    def squeeze(n):
        with planner.lock:
            left = end - time.time() - 0.3
            waiting = sum(w for m, w in weight.items() if m not in done)
            if planner.stop_flag or left < 1:
                return
            T = min(left, max(2.0, left * lanes * weight[n] / waiting))
            c = planner.cols[n]
            if fill and started.issuperset(m for m in weight if m != n):
                T = left  # the last one to start takes what is left: a lane that ends early would idle
            started.add(n)
            planner.jobs += 1
            key = planner.jobs
            planner.stats["end"] = planner.stats.get("end", 0) + 1
            job = MarkerRun(
                planner.o,
                planner.items(n, c.flips),
                T,
                key * 7919 % 100003,
                WORKERS,
                0.2,
                {"strip_width": c.L + 0.05, "items": planner.shifted(c)},
            )
            flips = c.flips
            planner.running[key] = (job, n)
            dec = planner.dec_open("end", n, T, c.L)
        kill = threading.Timer(max(0.5, min(T + 2, end - time.time())), job.stop)
        kill.start()
        try:
            found = job.run(planner.follower(key, n, flips)) if planner.on_layout else job.run()
        finally:
            kill.cancel()
        shorter = bool(found) and planner.accept(n, flips, found[1])
        with planner.lock:
            planner.running.pop(key, None)
            done.add(n)
            planner.cols[n].seconds += T * WORKERS
            planner.dec_close(dec, n, found, shorter)
        if shorter:
            better.append(n)
            planner.improved("end", n)

    def safe(n):
        try:
            squeeze(n)
        except Exception as e:
            done.add(n)
            planner.last_err = f"endgame {e!r}"  # the plan found by the search is still there

    for _ in range(
        3 if fill else 1
    ):  # end_fill: lanes that finished early go on with the time left, from the layouts reached
        with ThreadPoolExecutor(lanes) as pool:
            list(pool.map(safe, sorted(layers, key=lambda n: -weight[n])))
        if planner.stop_flag or end - time.time() < MIN_ROUND:
            break
        done.clear()
        started.clear()
    return len(better)
