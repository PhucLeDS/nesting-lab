"""Independent searches inside one time budget, then a common part on the pooled markers (issues #90, #99).

The lanes of the planner are split over `islands` searches that share nothing: own model, own markers, own random draws. After `SHARE` of
the budget their markers form one pool (best layout per mix) and all lanes merge and continue across it until the budget ends. The caller's
planner is the pool: every search pushes its improvements into it at once, so progress, Stop and the integer programme always see the union.
"""

from __future__ import annotations
import itertools, threading, time
from . import endgame
from .planner import CFG, Column, Model, Planner

SHARE = 0.4  # part of the budget for the independent searches
SEEDS = (
    100003  # engine seeds are jid * 7919 modulo this prime (Planner.worker): different job numbers give different seeds
)


class _Running(dict):
    """Engine runs of one search, also listed in the pool so that planner.stop() reaches them. Job numbers are unique over all searches."""

    def __init__(self, pool):
        super().__init__()
        self.pool = pool

    def __setitem__(self, jid, run):
        super().__setitem__(jid, run)
        with self.pool.lock:
            self.pool.running[jid] = run
            if self.pool.stop_flag:
                run[0].stop()  # Stop came between the choice of this job and its registration

    def pop(self, jid, default=None):
        with self.pool.lock:
            self.pool.running.pop(jid, None)
        return super().pop(jid, default)


class Search(Planner):
    """A planner that works for a pool. `first`: number of its first job, a separate range per search, because two searches that nest the same
    mix with the same job number would run the same engine seed twice."""

    def __init__(self, pool, budget, procs, seed, first):
        self.pool = pool
        super().__init__(pool.o, pool.mode, pool.lim, pool.prot, budget, None, procs, seed)
        self.kf, self.km, self.cand, self.cand_set, self.singles = (
            pool.kf,
            pool.km,
            pool.cand,
            pool.cand_set,
            pool.singles,
        )
        self.decisions, self.dec_n = pool.decisions, pool.dec_n  # one log for all searches
        self.running = _Running(pool)
        self.jobs = self.first = first
        self.t0 = pool.t0

    stop_flag = property(lambda self: self.pool.stop_flag, lambda self, v: None)  # one Stop for all searches
    fatal = property(
        lambda self: self.pool.fatal, lambda self, v: setattr(self.pool, "fatal", v or self.pool.fatal)
    )  # a piece the engine refuses ends them all
    layouts = property(
        lambda self: self.pool.layouts, lambda self, v: None
    )  # alternative layouts of single sets: one list, so its first one is the pool's marker

    def stop(self):
        self.pool.stop()

    def remember(self, *a):
        with self.pool.lock:
            super().remember(*a)

    def improved(self, kd, n):
        """Called after every accepted layout: hand it to the pool, which also reports the progress of the union."""
        with self.lock:
            c = self.cols[n]
            L, flips, placed = c.L, c.flips, c.placed
        with self.pool.lock:
            u = self.pool.cols.setdefault(n, Column(n))
            if L < u.L - 1e-6:
                u.L, u.flips, u.placed = L, flips, placed
                self.pool.origin[n] = self
            elif self.pool.origin.get(n) is not self:
                return
        self.pool.improved(kd, n)


class Common(Search):
    """Merging and continuing on the pool itself. Its own clock starts at the end of the fresh phase and runs out with the pool's budget."""

    def __init__(self, pool, first):
        start = min(0.9, max(CFG[k] for k in ("fresh_end", "merge_from", "cont_from")))
        left = max(0.0, pool.left())
        super().__init__(pool, left / (1 - start), pool.procs, 0, first)
        self.t0 = time.time() - start * self.budget
        self.gains, self.cols, self.model, self.belief, self.merged, self.lock, self.cv, self.rng, self.r = (
            pool.gains,
            pool.cols,
            pool.model,
            pool.belief,
            pool.merged,
            pool.lock,
            pool.cv,
            pool.rng,
            pool.r,
        )

    def improved(self, kd, n):
        self.pool.improved(kd, n)


def gather(pool, searches):
    """What the searches learned, brought over to the pool. The layouts are there already (Search.improved)."""
    with pool.lock:
        prior = Model(len(pool.S))
        for s in searches:
            pool.model.P += s.model.P - prior.P
            pool.model.b += s.model.b - prior.b  # Gaussian posteriors: observations add up exactly
            for n, c in s.cols.items():
                u = pool.cols.setdefault(n, Column(n))
                u.runs += c.runs  # attempts at the mix: all of them
                if pool.origin.get(n) is s:
                    u.seconds = c.seconds  # compression so far: only by the search this layout comes from
            for (a, b), m in s.merged.items():  # a pair counts as tried only when these two layouts met in one search
                if pool.origin.get(a) is s and pool.origin.get(b) is s:
                    pool.merged[a, b] = m
        for k in pool.gains:
            pool.gains[k] = [sum(v) for v in zip(pool.gains[k], *(s.gains[k] for s in searches))]
        for k, g in pool.belief.items():
            _add_gains(g, [s.belief[k] for s in searches])
        _count(pool, searches)


def _add_gains(g, parts):
    """Normal-inverse-gamma posteriors that share the prior g: k, k * m, a and 2 * b + k * m^2 are sums over the observations."""
    k = g.k + sum(p.k - g.k for p in parts)
    km = g.k * g.m + sum(p.k * p.m - g.k * g.m for p in parts)
    q = lambda p: 2 * p.b + p.k * p.m**2
    square = q(g) + sum(q(p) - q(g) for p in parts)
    g.a += sum(p.a - g.a for p in parts)
    g.count = sum(p.count for p in parts)
    g.k, g.m = k, km / k
    g.b = (square - k * g.m**2) / 2


def _count(pool, searches):
    for s in searches:
        pool.jobs += s.jobs - s.first
        pool.last_err = s.last_err or pool.last_err
        for k, v in s.stats.items():
            pool.stats[k] = (
                v if k.startswith("gain_") else pool.stats.get(k, 0) + v
            )  # gain_*: state of the belief, not a count


def jobs_per_search(planner, islands, share=SHARE):
    """Engine jobs one search can expect. A job lasts a fixed part of the budget, so this hardly depends on the seconds, but on cores and pieces."""
    T = share * search_time(planner)
    mean = min(60.0, max(2.0, T * CFG["base"])) * (1 + 1.5 / 2)  # job_time() averaged over the schedule
    size = sum(max(0.35, (float(planner.pc @ n) / 60) ** 0.8) for n in planner.cand) / max(1, len(planner.cand))
    return planner.procs // islands * T / (mean * size)


def jobs_needed(planner):
    """Every search first nests all mixes of one and two sets; it needs as many jobs again to find something of its own."""
    return 2 * sum(sum(n) <= 2 for n in planner.cand)


def search_time(planner):
    """Seconds of the planner before its endgame (Planner.run)."""
    return planner.budget * (1 - endgame.share(planner, planner.end_share))


def pooled_run(planner, islands, job=None, share=SHARE):
    """Like planner.run(), with the first part of the budget split over independent searches. Fewer searches, down to the plain run, when they would starve."""
    asked = islands = max(1, min(int(islands), planner.procs))
    if not planner.cand:
        islands = 1  # no mix fits the limits: run() explains why
    while islands > 1 and jobs_per_search(planner, islands, share) < jobs_needed(planner):
        islands -= 1
    if islands < 2:
        if asked > 1 and job:
            job.say("Thời gian hoặc số nhân không đủ để tách thành nhiều lượt tìm độc lập, dùng một lượt tìm chung")
        return planner.run()
    if job:
        job.say(f"{islands} lượt tìm độc lập trong {100 * share:.0f}% thời gian đầu, sau đó gộp sơ đồ")
    range_ = SEEDS // (islands + 1)
    planner.origin = {}
    common = []
    number = itertools.count()
    searches = [
        Search(
            planner,
            share * search_time(planner),
            len(range(i, planner.procs, islands)),
            planner.r.getrandbits(32),
            i * range_,
        )
        for i in range(islands)
    ]

    def pool_all():
        gather(planner, searches)
        common.append(Common(planner, islands * range_))
        if job and not planner.stop_flag:
            job.say(f"Đã gộp {len(planner.usable())} sơ đồ của {islands} lượt tìm, ghép và nén tiếp trên tập chung")

    gate = threading.Barrier(planner.procs, action=pool_all)

    def lane():
        """Body of each planner thread: one search, wait for the others, then the common part."""
        s = searches[next(number) % islands]
        s.t0 = planner.t0
        try:
            s.worker()
        except Exception as e:
            planner.last_err = repr(e)  # a lost lane must not leave the others waiting at the gate
        gate.wait()
        common[0].worker()

    planner.worker = lane  # run() keeps its precheck, clock, threads and final check on the union
    try:
        return planner.run()
    finally:
        del planner.worker
        _count(planner, common)
