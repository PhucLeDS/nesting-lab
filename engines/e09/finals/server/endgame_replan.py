"""Endgame that follows the plan (issue #99; CFG end_replan, off): like endgame.py, but the layers are chosen again after every improvement,
markers with almost no fabric are skipped, and the time that is left goes to the heaviest marker.

The planner gives every marker one thread, although two heavy markers usually hold most of the waste. Here `procs` threads are split over
max(1, procs // width) lanes and every lane compresses one marker at a time. Time per marker ~ (layers x length) ** 0.7: a heavy marker saves
more fabric per percent, but its gain flattens with time. Layouts only enter through planner.accept(), so a marker never gets longer and a
crashed engine changes nothing.
"""

from __future__ import annotations
import threading, time
from .core import MarkerRun, to_placements
from .plans import mix_text

MIN_RUN = 2.0  # shortest run worth starting (s); a marker whose share is below this is left alone
MARGIN = 0.4  # an engine run lasts 0.10 to 0.33 s longer than asked (start-up, last move; 144 to 228 pieces, 4 threads)
POWER = 0.7  # time ~ fabric ** POWER, as measured in issue #79
QUICK_ILP = 1.0  # the plan is solved again after an improvement only when its first solution took less than this (s)


def worthwhile(seconds):
    """Is an endgame this long worth taking the time from the planner? It must hold at least two runs, one after the other."""
    return seconds >= 2 * (MIN_RUN + MARGIN)


def endgame(planner, seconds, width=4, job=None):
    """Shortens the markers of planner's best plan for at most `seconds`; returns the fabric saved in percent (also in planner.stats)."""
    return _Endgame(planner, seconds, width, job).run()


class _Endgame:
    def __init__(self, planner, seconds, width, job):
        self.p, self.job, self.t0 = planner, job, time.time()
        self.end = self.t0 + seconds
        self.width = max(1, int(width))
        self.cv = threading.Condition(planner.lock)  # planner.lock guards everything below as well
        self.plan = {}
        self.fabric = 0.0  # {mix: layers} and its cloth length (mm)
        self.started = set()
        self.light = set()
        self.closed = (
            set()
        )  # mixes that had their planned run / with a share too small to run / that get no further run
        self.free_at = []
        self.busy = []
        self.runs = 0
        self.quick = True

    def left(self):
        return self.end - time.time() - MARGIN  # longest run that still ends in time

    def cloth(self, plan):
        return sum(self.p.cols[n].L * v for n, v in plan.items())

    def weight(self, n):
        return (self.p.cols[n].L * self.plan[n]) ** POWER

    def run(self):
        p = self.p
        saved = 0.0
        if self.left() >= MIN_RUN and not p.stop_flag:
            t = time.time()
            us = p.usable()
            self.plan = (
                p.ilp(us, limit=min(3.0, 0.1 * (self.end - t)), retry=False) or p.single_plan(us) if us else None
            ) or {}
            self.quick = time.time() - t < QUICK_ILP
        if self.plan:
            first = self.fabric = self.cloth(self.plan)
            lanes = max(1, min(p.procs // self.width, len(self.plan)))
            self.free_at = [time.time()] * lanes
            self.busy = [None] * lanes
            th = [
                threading.Thread(target=self.lane, args=(i, p.procs // lanes + (i < p.procs % lanes)), daemon=True)
                for i in range(lanes)
            ]
            for t in th:
                t.start()
            for t in th:
                t.join()
            saved = 100 * (1 - self.fabric / first)
            if self.job and self.runs:
                self.job.say(
                    f"Dồn sức nén: {self.runs} lượt trên {len(self.started)} sơ đồ, bớt {(first - self.fabric) / 1000:.2f} m vải ({saved:.2f}%)"
                )
        p.stats.update(
            endgame_s=round(time.time() - self.t0, 1), endgame_runs=self.runs, endgame_saved_pct=round(saved, 3)
        )
        return saved

    # ---- scheduling (under the lock)
    def pick(self):
        """(mix, seconds) of the next run, None when nothing is worth running now. Heavy markers first; each gets its share of the time that
        all lanes have left, then the time that remains goes to the heaviest."""
        left = self.left()
        if left < MIN_RUN:
            return None
        now = time.time()
        open_ = sorted((n for n in self.plan if n not in self.closed), key=lambda n: -self.weight(n))
        todo = [n for n in open_ if n not in self.started | self.light]
        if todo:
            room = sum(max(0.0, left - max(0.0, t - now)) for t in self.free_at)
            while len(todo) > 1 and room * self.weight(todo[-1]) / sum(map(self.weight, todo)) < MIN_RUN:
                self.light.add(todo.pop())
            n = todo[0]
            T = max(MIN_RUN, min(left, room * self.weight(n) / sum(map(self.weight, todo))))
        else:
            idle = [
                n for n in open_ if n not in self.busy
            ] or open_  # fewer markers than lanes: the same marker again, with another seed
            if not idle:
                return None
            n, T = idle[0], left
        return n, left if left - T < MIN_RUN + MARGIN else T  # what is left over is too short for another run

    def lane(self, lane, threads):
        p = self.p
        while True:
            with self.cv:
                if p.stop_flag or self.left() < MIN_RUN:
                    return
                job = self.pick()
                if job is None:
                    if not any(self.busy):
                        return
                    self.cv.wait(0.2)
                    continue  # a running marker may change the plan
                n, T = job
                c = p.cols[n]
                flips = c.flips
                self.started.add(n)
                try:
                    run = MarkerRun(
                        p.o,
                        p.items(n, flips),
                        T,
                        (p.jobs + 1) * 7919 % 100003,
                        threads,
                        0.2,
                        {"strip_width": c.L + 0.05, "items": p.shifted(c)},
                    )
                except Exception as e:
                    p.last_err = f"endgame {e!r}"
                    self.closed.add(n)
                    continue
                p.jobs += 1
                self.runs += 1
                jid = p.jobs
                p.running[jid] = (run, n)
                self.busy[lane] = n
                self.free_at[lane] = time.time() + T
            t = time.time()
            ok = False
            res = None
            kill = threading.Timer(max(0.1, self.end - t), run.stop)
            kill.daemon = True
            kill.start()
            try:
                res = run.run()
                ok = bool(res) and p.accept(n, flips, res[1])
            except Exception as e:
                p.last_err = f"endgame {e!r}"
            finally:
                kill.cancel()
            with self.cv:
                p.running.pop(jid, None)
                self.busy[lane] = None
                self.free_at[lane] = time.time()
                c.runs += 1
                c.seconds += time.time() - t
                if not ok and time.time() - t < 0.5 * T:
                    self.closed.add(n)  # crashed or at its lower bound: repeating it would spin
                if not res and not run.stopped:
                    p.last_err = run.err or p.last_err or "no layout"
                self.cv.notify_all()
            if ok:
                self.improved(n)

    # ---- after an improvement
    def improved(self, n):
        p = self.p
        if (
            self.quick and not p.stop_flag and self.left() >= MIN_RUN
        ):  # other markers may pay now; near the end no run would follow
            y = p.ilp(p.usable(), limit=min(QUICK_ILP, 0.1 * self.left()), retry=False)
        else:
            y = None
        with self.cv:
            if y and self.cloth(y) < self.cloth(self.plan) - 1e-6:
                self.plan = y
            now = self.cloth(self.plan)
            better = now < self.fabric - 1e-6
            u = p.total_area / (now * p.o.W)
            self.fabric = min(now, self.fabric)
            c = p.cols[n]
            L, flips, placed = c.L, c.flips, c.placed
            if better and p.on_update and u > p.best_u + 1e-6:
                p.best_u = u
                p.on_update(p, "end", n, u)  # under the lock, like Planner.improved: progress never goes back
        if self.job and better:
            self.job.phase = f"Dồn sức nén sơ đồ {mix_text(n, p.S)}"
            self.job.note_efficiency(100 * p.total_area / (now * p.o.W))
            if self.job.preview_due():
                self.job.set_preview(dict(zip(p.S, n)), L, 100 * p.util(n, L), to_placements(p.items(n, flips), placed))
