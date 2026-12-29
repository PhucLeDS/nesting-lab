"""Cutting-plan optimiser.

Column view: a marker with n_s sets of size s and length L is a column; choosing layers y >= 0 (integers) with
sum(n_s * y) = order_s and minimum sum(L * y) is an integer programme. Good columns are not known in advance, so:
  1. an online Bayesian regression (trained only on markers nested during this run) predicts the utilisation of size
     mixes that have not been nested yet;
  2. Thompson sampling: draw plausible lengths for all candidate mixes, solve the LP on the draw, and nest the mixes the
     LP wants. Exploration vs. exploitation follows from the uncertainty of the model;
  3. good markers are concatenated (matching edge profiles) and compressed together, which gives larger, denser columns;
  4. an integer programme picks the layers so that every size is cut exactly.
"""

from __future__ import annotations
import itertools, json, math, os, random, threading, time
from dataclasses import dataclass
from typing import Iterator
import numpy as np
from scipy.optimize import Bounds, LinearConstraint, linprog, milp
from .core import Item, MarkerRun, Order, area, build_items, max_overlap, rot, to_placements
from .raster import cont_scale, gap_stats
from . import endgame, pairs

PROCS = int(os.environ.get("SOLVER_PROCS", os.cpu_count() or 4))
SAFE_OVERLAP = 0.006  # exam tolerance is 0.01 mm
DEFAULT_LAYERS = 100  # proposed cap on layers per spread; it does not change fabric utilisation
KEEP_LAYOUTS = 4  # different layouts remembered per single-set marker: the best, two for alternative plans, one spare
SAME_PLACE = 0.02  # a piece that moved less than this share of the cloth width is where it was


GAIN_WEIGHT = 3.0  # learn_gain = 2: the prior weighs three jobs; a 300 s run on 8 cores ends about 20 merges, so the run itself decides
# learn_gain = 2: share of the scatter between jobs that enters the draw of each candidate. That scatter is luck of the job, not something known about
# the pair, so it only has to break ties; the best of 105 normal draws lies 2.5 deviations up, which makes the winner's bonus a quarter of the scatter.
GAIN_JITTER = 0.1


# search schedule (fractions of the budget); values chosen with experiments/bench.py
CFG = {
    "kf": 3,
    "km": 12,
    "fresh_end": 0.5,
    "merge_from": 0.3,
    "cont_from": 0.5,
    "merge_end": 0.92,
    "noise": 0.006,
    "base": 0.08,
    "rep": 0.004,
    "small_kits": 16,
    # per_set only: probability that a fresh marker borrows the free solution (0 = off), share of the job time spent on the free
    # nesting, and slack on the strip length when the turned layout is repaired
    "ps_borrow": 0.0,
    "ps_share": 0.5,
    "ps_slack": 0.01,
    # share of the time for the endgame (endgame.py); learn_gain = 1: the expected gain of merging and of compressing further is learned from
    # the finished jobs instead of fixed (idea and first version: #69)
    "end_share": 0.38,
    "learn_gain": 0,
    "merge_gain": [0.007, 0.006],
    "cont_gain": [0.003, 0.003],
    # interlocking pairs (pairs.py, issue #110): share of the fresh jobs that nest pairs of pieces as one item (0 = off;
    # +0.51 points at 140 s on the three orders that have such pairs), share of the pieces that go into pairs, lowest hull gain accepted, share of the job time for the nesting of pairs (the rest compresses the free pieces)
    "pair_share": 1.0,
    "pair_frac": 0.6,
    "pair_gmin": 0.01,
    "pair_split": 0.6,
    "pair_secs": 20.0,
    # issue #99, off: learn_gain = 2 (one draw of the mean gain per decision, almost no luck per pair); end_replan = 1: endgame that solves the
    # plan again after every improvement (endgame_replan.py); islands > 1: independent searches whose markers are pooled (pool.py)
    "end_replan": 0,
    "islands": 1,
    "gap_cont": 0.0,  # > 0: markers with more wide-gap waste than the others are compressed further first (raster.py, issue #94)
    "end_fill": 0,
}  # 1: the last marker of the endgame takes all the time left, and lanes that finish early go on with another round (issue F37, F53)
CFG.update(json.loads(os.environ.get("PLANNER_CFG", "{}")))


class Infeasible(Exception):
    pass


def compositions(k: int, caps) -> Iterator[tuple]:
    """Every tuple of whole numbers with sum k and part i at most caps[i], in the order of itertools.product(range(k + 1), repeat=len(caps)) filtered
    by the sum (the first part grows slowest). The product has (k + 1) ** len(caps) tuples, which is far too many for eight or twelve sizes."""
    caps = [int(c) for c in caps]

    def rest(i: int, left: int):
        if i == len(caps) - 1:
            if left <= caps[i]:
                yield (left,)
            return
        for v in range(min(left, caps[i]) + 1):
            for tail in rest(i + 1, left - v):
                yield (v, *tail)

    yield from rest(0, k)


@dataclass
class Column:
    n: tuple  # sets per size
    L: float = math.inf  # exact length (mm)
    flips: tuple = ()
    placed: list = None  # engine frame: [(item, deg, tx, ty)] for build_items(n, flips)
    runs: int = 0
    seconds: float = 0.0


@dataclass
class Layout(Column):
    """A remembered layout of a single-set marker; `at` = [(piece index, centre x, centre y, area)] tells whether two layouts really differ."""

    at: tuple = ()

    def differs(self, other, tol):
        """At least half of the piece area lies somewhere else (same piece or an identical copy; a piece turned on the spot has not moved)."""
        rest = list(other.at)
        moved = total = 0.0
        for i, x, y, a in self.at:
            total += a
            near = [q for q in rest if q[0] == i and abs(q[1] - x) < tol and abs(q[2] - y) < tol]
            if near:
                rest.remove(min(near, key=lambda q: abs(q[1] - x) + abs(q[2] - y)))
            else:
                moved += a
        return moved >= 0.5 * total


class Gain:
    """Belief about the relative gain of one kind of job (merge, cont) during this run: normal-inverse-gamma, i.e. unknown mean and unknown
    scatter between jobs. The prior is centred on the constants used before and weighs GAIN_WEIGHT jobs."""

    def __init__(self, m, s, w):
        self.m, self.k, self.a, self.b, self.count = (
            m,
            w,
            1 + w / 2,
            s * s * w / 2,
            0,
        )  # E[variance] = b / (a - 1) = s^2

    def add(self, g, w=1.0):
        """w: weight of the observation; its variance is taken as variance / w."""
        self.b += 0.5 * self.k * w / (self.k + w) * (g - self.m) ** 2
        self.a += 0.5
        self.m = (self.k * self.m + w * g) / (self.k + w)
        self.k += w
        self.count += 1

    def scatter(self):
        return math.sqrt(self.b / (self.a - 1))

    def draw(self, rng):
        """One plausible (mean, scatter)."""
        v = self.b / rng.gamma(self.a)
        return rng.normal(self.m, math.sqrt(v / self.k)), math.sqrt(v)


class Model:
    """Bayesian linear regression of marker utilisation on size-mix features."""

    def __init__(self, ns):
        d = ns + 3
        self.P = np.diag([1 / 0.1**2] + [1 / 0.15**2] + [1 / 0.03**2] * ns + [1 / 0.02**2])
        self.b = np.zeros(d)
        self.b[0] = 0.86 / 0.1**2
        self.noise = 0.012

    @staticmethod
    def x(n, sec_per_piece):
        k = sum(n)
        return np.array([1.0, 1 / k**2] + [v / k - 1 / len(n) for v in n] + [math.log(max(sec_per_piece, 0.01) / 0.3)])

    def add(self, n, spp, u):
        x = self.x(n, spp)
        self.P += np.outer(x, x) / self.noise**2
        self.b += x * u / self.noise**2

    def sample(self, ns, spp, rng, noise):
        C = np.linalg.inv(self.P)
        th = rng.multivariate_normal(C @ self.b, C)
        return np.array([self.x(n, spp) for n in ns]) @ th + rng.normal(0, noise, len(ns))


def edge_profile(polys, W, side, step=4.0):
    """Per horizontal band: rightmost (side=+1) or leftmost (side=-1) x of the layout. Conservative (band-wise extreme)."""
    m = int(math.ceil(W / step)) + 1
    out = np.full(m, -np.inf)
    for v in polys:
        for (x1, y1), (x2, y2) in zip(v, v[1:] + v[:1]):
            if y1 > y2:
                x1, y1, x2, y2 = x2, y2, x1, y1
            i0, i1 = max(0, int(y1 // step)), min(m - 1, int(y2 // step))
            i = np.arange(i0, i1 + 1)
            if y2 - y1 < 1e-9:
                xs = np.full(len(i), max(side * x1, side * x2))
            else:
                a = x1 + (x2 - x1) * np.clip((i * step - y1) / (y2 - y1), 0, 1)
                b = x1 + (x2 - x1) * np.clip(((i + 1) * step - y1) / (y2 - y1), 0, 1)
                xs = np.maximum(side * a, side * b)
            out[i0 : i1 + 1] = np.maximum(out[i0 : i1 + 1], xs)
    return out


def borrow_flips(o, S, n, placed):
    """Free-mode layout of the mix n -> per size, the number of turned sets f that leaves the least piece area to turn over:
    cost(f) = sum over piece types of area * |copies at 180 deg - f * copies per set|. Ties go to the more balanced split."""
    k = {}
    for i, deg, *_ in placed:
        if int(round(deg)) % 360 == 180:
            k[int(i)] = k.get(int(i), 0) + 1
    free = build_items(o, dict(zip(S, n)), "free")
    out = []
    for s, v in zip(S, n):
        ps = [
            (area(it.piece["vertices"]), int(it.piece["quantity"]), k.get(i, 0))
            for i, it in enumerate(free)
            if it.size == s
        ]
        out.append(min(range(v + 1), key=lambda f: (sum(a * abs(c - f * q) for a, q, c in ps), abs(2 * f - v), f)))
    return tuple(out)


def borrow_warm(o, S, n, flips, placed):
    """The free-mode layout `placed` of the mix n, re-expressed with the items of build_items(n, per_set, flips): every piece keeps its
    place, and the copies that face the wrong way are turned 180 deg about the centre of their bounding box (same box, so the layout
    stays inside the cloth; overlaps are left to the engine). Which copies of a piece type are turned is arbitrary: the last ones in
    the engine's order."""
    counts = dict(zip(S, n))
    free = build_items(o, counts, "free")
    new = build_items(o, counts, "per_set", dict(zip(S, flips)))
    key = {(id(it.piece), it.angles[0]): i for i, it in enumerate(new)}
    by = {}
    out = []
    for i, deg, tx, ty in placed:
        by.setdefault(int(i), []).append((int(round(deg)) % 360, tx, ty))
    for j, it in enumerate(free):
        v = it.piece["vertices"]
        q = int(it.piece["quantity"])
        c = by.get(j, [])
        if len(c) != len(it.slots) or any(d not in (0, 180) for d, *_ in c):
            raise ValueError("borrow: incomplete free layout")
        cx = min(x for x, _ in v) + max(x for x, _ in v)
        cy = min(y for _, y in v) + max(y for _, y in v)  # twice the centre
        want = flips[S.index(it.size)] * q
        back = [e for e in c if e[0] == 180]
        fwd = [e for e in c if e[0] == 0]
        while len(back) > want:
            _, x, y = back.pop()
            fwd.append((0, x - cx, y - cy))  # at 180 deg the centre is t - c, at 0 deg t + c
        while len(back) < want:
            _, x, y = fwd.pop()
            back.append((180, x + cx, y + cy))
        out += [(key[(id(it.piece), float(d))], float(d), x, y) for d, x, y in fwd + back]
    return out


class Borrow:
    """One per_set job that borrows the free solution: nest the mix in free mode, choose the split with borrow_flips, then let the engine
    repair and compress the turned layout with fixed angles. Same interface as MarkerRun (run, stop, err); `flips` is set by run()."""

    def __init__(self, pl, n, seconds, seed):
        self.pl, self.n, self.T, self.seed = pl, n, seconds, seed
        self.cur = None
        self.stopped = False
        self.err = ""
        self.flips = ()
        self.lock = threading.Lock()

    def stage(self, items, seconds, explore_frac, warm=None):
        run = MarkerRun(self.pl.o, items, seconds, self.seed, 1, explore_frac, warm)
        with self.lock:
            if self.stopped:
                return None
            self.cur = run
        res = run.run()
        self.err = run.err
        return res

    def run(self):
        try:
            p = self.pl
            t0 = time.time()
            counts = dict(zip(p.S, self.n))
            a = self.stage(build_items(p.o, counts, "free"), self.T * min(0.9, max(0.1, CFG["ps_share"])), 0.5)
            if not a or self.stopped:
                self.err = self.err or "borrow: no free layout"
                return None
            self.flips = borrow_flips(p.o, p.S, self.n, a[1])
            it = borrow_warm(p.o, p.S, self.n, self.flips, a[1])
            # the engine separates an overlapping warm start itself and widens the strip by 4 % per failed attempt (run_block, presep);
            # when it cannot, it prints nothing and the job counts as failed
            warm = {
                "strip_width": a[0] * (1 + CFG["ps_slack"]) + 0.05,
                "items": [(i, d, x + 0.01, y) for i, d, x, y in it],
            }
            return self.stage(
                build_items(p.o, counts, "per_set", dict(zip(p.S, self.flips))),
                max(0.5, self.T - (time.time() - t0)),
                0.4,
                warm,
            )
        except Exception as e:  # a failed borrow is a failed job, never a dead worker
            self.err = repr(e)
            return None

    def stop(self):
        with self.lock:
            self.stopped = True
            if self.cur:
                self.cur.stop()


class Planner:
    def __init__(
        self,
        o: Order,
        mode="free",
        limits=None,
        piece_rot=None,
        budget=180.0,
        on_update=None,
        procs=PROCS,
        seed=0,
        on_layout=None,
        k_cap=None,
        end_share=None,
    ):
        self.o, self.mode, self.budget, self.procs = o, mode, budget, procs
        self.lim = {k: (limits or {}).get(k) for k in ("max_layers", "max_sets", "max_length")}
        self.prot = piece_rot or {}
        self.S = o.sizes
        self.q = np.array([o.order[s] for s in self.S], float)
        self.A = np.array([o.kit_area[s] for s in self.S])
        self.pc = np.array([sum(int(p["quantity"]) for p in o.by_size[s]) for s in self.S])
        self.total_area = float(self.A @ self.q)
        self.rng = np.random.default_rng(seed)
        self.r = random.Random(seed)
        self.cols: dict[tuple, Column] = {}
        self.model = Model(len(self.S))
        self.running: dict[int, tuple] = {}
        self.lock = threading.RLock()
        self.cv = threading.Condition(self.lock)
        self.stop_flag = False
        self.t0 = time.time()
        self.on_update = on_update
        self.on_layout = on_layout
        self.followed = None
        self.jobs = 0
        self.best_u = 0.0
        self.merged: dict[tuple, int] = {}
        self.last_err = ""
        self.stats = {"fresh": 0, "merge": 0, "cont": 0}
        # size of the search space: fresh markers up to kf sets, merges up to km sets
        ms = self.lim["max_sets"] or 10**9
        self.kf = min(ms, k_cap or CFG["kf"])
        self.km = min(ms, CFG["km"])
        Lm = self.lim["max_length"] or math.inf
        if (
            CFG["small_kits"] and not k_cap
        ):  # few sizes and few pieces: larger fresh markers are cheap, and three sets would leave almost nothing to choose from
            while (
                self.kf < min(ms, CFG["small_kits"])
                and (self.kf + 1) * self.pc.max() <= 66
                and math.comb(self.kf + 1 + len(self.S), len(self.S)) - 1 <= 40
            ):
                self.kf += 1
            self.km = max(self.km, self.kf)
        self.cand = [
            n
            for k in range(1, self.kf + 1)
            for n in compositions(k, self.q)
            if self.A @ n / (o.W * (1.0 if k == 1 else 0.97)) <= Lm
        ]
        self.singles = [
            tuple(int(i == j) for j in range(len(self.S))) for i in range(len(self.S))
        ]  # one set of one size each: they make every order reachable
        self.forced = {}
        self.cand_set = set(self.cand)
        self.gapw: dict[tuple, tuple] = {}  # mix -> (L, wide-gap share) of its current layout
        self.layouts: dict[tuple, list] = {}
        self.probed: set = set()
        self.fatal = None
        self.ptab = None
        self.gains = {"merge": [0.0, 0], "cont": [0.0, 0]}
        self.belief = {k: Gain(*CFG[k + "_gain"], GAIN_WEIGHT) for k in ("merge", "cont")}
        self.law = {}
        self.expect = None
        self.ending = False
        self.end_share = (
            CFG["end_share"] if end_share is None else end_share
        )  # realised gains [sum, count]; expect: (length to beat, factor) of the job just chosen
        self.decisions: list[dict] = []
        self.dec_n: dict[
            str, int
        ] = {}  # what the model said before each job and what came out (see dec_open); a plain log, it never feeds back

    # ---- log of the model's predictions (shown to the user as "AI đã học gì?"; reads only, draws nothing from rng or r)
    DEC_CAP = 300

    def dec_open(self, kd, n, T, before=None):
        """Called under the lock when a job starts. A fresh job: what the model expects for mix n (posterior mean and sd of the utilisation,
        same features as Model.add). Merge, cont, end: the length (mm) to beat. Returns the entry, or None: a failure here never reaches the search."""
        try:
            e = {
                "t": round(self.elapsed(), 1),
                "kind": kd,
                "mix": {s: int(v) for s, v in zip(self.S, n) if v},
                "predicted": None,
                "sd": None,
                "actual": None,
                "better": None,
                "before": None if before is None else round(float(before), 1),
                "after": None,
            }
            if kd == "fresh":
                m = self.model
                x = m.x(n, T / float(self.pc @ n))
                y = np.linalg.solve(m.P, x)  # one solve: mean = x C b, variance = x C x
                mean = float(y @ m.b)
                sd = math.sqrt(max(0.0, float(x @ y)) + m.noise**2)
                if math.isfinite(mean) and math.isfinite(sd):
                    e["predicted"], e["sd"] = round(min(1.0, max(0.0, mean)), 4), round(sd, 4)
            self.dec_n[kd] = self.dec_n.get(kd, 0) + 1
            self.decisions.append(e)
            if len(self.decisions) > self.DEC_CAP:
                del self.decisions[0]
            return e
        except Exception as ex:
            self.last_err = self.last_err or f"decisions {ex!r}"
            return None

    def dec_close(self, e, n, res, ok):
        """The job ended: res = (length, placed) or None (cut, failed)."""
        if e is None:
            return
        try:
            e["better"] = bool(ok)
            if res:
                L = float(res[0])
                e["after"] = round(L, 1)
                if e["kind"] == "fresh":
                    e["actual"] = round(self.util(n, L), 4)
        except Exception as ex:
            self.last_err = self.last_err or f"decisions {ex!r}"

    def decisions_report(self):
        """Compact log for the API: None when nothing was recorded. `counts` stay right when the list was cut."""
        if not self.dec_n:
            return None
        return {"items": [dict(e) for e in list(self.decisions)], "counts": dict(self.dec_n), "cap": self.DEC_CAP}

    # ---- helpers
    def elapsed(self):
        return time.time() - self.t0

    def left(self):
        return self.budget - self.elapsed()

    def util(self, n, L):
        return float(self.A @ n) / (L * self.o.W)

    def items(self, n, flips):
        return build_items(
            self.o, dict(zip(self.S, n)), self.mode, dict(zip(self.S, flips)) if flips else None, self.prot
        )

    def usable(self):
        Lm = self.lim["max_length"]
        return {n: c for n, c in self.cols.items() if c.placed and (Lm is None or c.L <= Lm + 1e-9)}

    def lp(self, ns, L):
        if not len(ns):
            return math.inf, {}
        r = linprog(L, A_eq=np.array(ns, float).T, b_eq=self.q, method="highs")
        return (r.fun, {i: float(v) for i, v in enumerate(r.x) if v > 1e-6}) if r.status == 0 else (math.inf, {})

    def ip(self, ns, L, limit=0.4, gap=5e-4):
        """Like lp() but with whole layers; falls back to the LP when the time limit leaves no solution."""
        if not len(ns):
            return math.inf, {}
        N = np.array(ns, float).T
        ub = np.array([min(q // v for v, q in zip(n, self.q) if v) for n in ns])
        r = milp(
            np.array(L, float),
            constraints=LinearConstraint(N, self.q, self.q),
            integrality=np.ones(len(ns)),
            bounds=Bounds(0, ub),
            options={"time_limit": limit, "mip_rel_gap": gap},
        )
        return (
            self.lp(ns, L)
            if r.x is None
            else (float(r.fun), {i: float(round(v)) for i, v in enumerate(r.x) if v > 0.5})
        )

    def gap_w(self, c):
        """Share of the marker's fabric that lies in wide gaps; computed once per layout (a layout changes only together with L)."""
        with self.lock:
            L, fl, placed, hit = c.L, c.flips, c.placed, self.gapw.get(c.n)
        if hit and hit[0] == L:
            return hit[1]
        try:
            w = gap_stats([q["vertices"] for q in to_placements(self.items(c.n, fl), placed)], self.o.W, L)[
                "wide_fabric"
            ]
        except Exception as e:
            w = math.nan
            self.last_err = "gap map: " + repr(e)  # nan = no opinion (cont_scale gives 1)
        with self.lock:
            self.gapw[c.n] = (L, w)
        return w

    # ---- accepting engine results
    def accept(self, n, flips, placed):
        """Exact length from f64 geometry; layouts that overlap more than the safety margin are refused."""
        it = self.items(n, flips)
        pl = to_placements(it, placed)
        L = max(x for q in pl for x, _ in q["vertices"])
        with self.lock:
            c = self.cols.setdefault(n, Column(n))
            if L >= c.L - 1e-6 and sum(n) > 1:
                return False
        ov, out = max_overlap(pl, self.o.W)
        if ov > SAFE_OVERLAP or out > SAFE_OVERLAP:
            self.last_err = f"overlap {ov:.4f} out {out:.4f}"
            return False
        with self.lock:
            if sum(n) == 1:
                self.remember(n, L, flips, placed, pl)
            better = L < c.L - 1e-6
            if better:
                c.L, c.flips, c.placed = L, flips, placed
        if CFG["gap_cont"] and better:
            self.gap_w(c)  # outside the lock, so that choose() finds it ready
        return better

    def remember(self, n, L, flips, placed, pl):
        """Keep the shortest few layouts of a single-set marker that really differ. They make the alternative plans when the limits
        leave only one set per marker (then there is one possible choice of mixes). Larger markers offer other mixes instead."""
        at = []
        y0 = min(y for q in pl for _, y in q["vertices"])
        for (i, *_), q in zip(placed, pl):
            xs, ys = zip(*q["vertices"])
            at.append((int(i), (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2 - y0, area(q["vertices"])))
        new = Layout(n, L, flips, placed, at=tuple(at))
        keep = self.layouts.setdefault(n, [])
        same = [k for k in keep if not new.differs(k, SAME_PLACE * self.o.W)]
        if any(k.L <= L for k in same):
            return
        keep[:] = sorted([k for k in keep if k not in same] + [new], key=lambda k: k.L)[:KEEP_LAYOUTS]

    def other_layouts(self, n):
        """Remembered layouts of n, shortest first, that differ from the marker in use and fit the table."""
        Lm = self.lim["max_length"] or math.inf
        return [k for k in self.layouts.get(n, [])[1:] if k.L <= Lm + 1e-9]  # the first one is the marker in use

    # ---- expected gains of merging and of compressing further
    def expected(self, kind):
        """(mean, sd) for the next draw; the starting mean counts as one observation."""
        mean, sd = CFG[kind + "_gain"]
        if not CFG["learn_gain"]:
            return mean, sd
        if CFG["learn_gain"] == 2:
            return self.law[kind]
        total, count = self.gains[kind]
        return (mean + total) / (1 + count), sd

    def learn(self, kind, expect, L):
        """L: strip width reached, None when the job found nothing. A failed or longer result counts as no gain for "cont", at most -2 % for "merge"."""
        gain = 0.0 if L is None else 1 - L / expect[0]
        self.gains[kind][0] += max(-0.02, gain) if kind == "merge" else min(0.03, max(0.0, gain) / expect[1])
        self.gains[kind][1] += 1

    def draw_law(self):
        """learn_gain = 2: (mean, spread) of the gain for this decision, per job kind. The mean is one Thompson draw shared by all candidates: not knowing
        the mean is no reason to believe in one pair more than in another."""
        self.law = {k: (m, s * GAIN_JITTER) for k, (m, s) in ((k, g.draw(self.rng)) for k, g in self.belief.items())}

    def believe(self, kd, g, w):
        """g: realised gain of a finished job. A cont job is expected to gain w = 60 / (60 + seconds already spent) times the common mean, so g / w is
        observed, with weight w: a nearly exhausted marker says little about the mean (the estimate becomes sum of gains / sum of w).
        A result longer than its base counts as 0: the old markers stay available, so the job is worth nothing, not less than nothing."""
        self.belief[kd].add(max(0.0, g) / w, w)
        G = self.belief[kd]
        self.stats.update(
            {f"gain_{kd}": round(G.m, 5), f"gain_{kd}_sd": round(G.scatter(), 5), f"gain_{kd}_n": G.count}
        )

    def realised(self, n, flips, res, ok, base):
        """Gain of a finished merge or cont job over the base length used by choose(), from exact lengths; no layout or an invalid one: 0."""
        if not res:
            return 0.0
        pl = to_placements(self.items(n, flips), res[1])
        g = 1 - max(x for q in pl for x, _ in q["vertices"]) / base
        return g if g > 0 and (ok or max(max_overlap(pl, self.o.W)) <= SAFE_OVERLAP) else 0.0

    # ---- choosing the next job
    def rand_flips(self, n):
        if self.mode != "per_set":
            return ()
        f = [v // 2 for v in n]
        odd = [i for i, v in enumerate(n) if v % 2]
        self.r.shuffle(odd)
        for i in odd[: len(odd) // 2 + (len(odd) % 2) * self.r.randint(0, 1)]:
            f[i] += 1
        return tuple(f)

    def job_time(self, n):
        base = min(60.0, max(2.0, self.budget * CFG["base"])) * (1 + 1.5 * self.elapsed() / self.budget)
        return base * max(0.35, (float(self.pc @ n) / 60) ** 0.8)

    def choose(self):
        """Returns (kind, n, flips, warm, seconds) under the lock."""
        self.expect = None
        f = self.elapsed() / self.budget
        busy = [j[1] for j in self.running.values()]
        todo = [n for n in self.cand if sum(n) <= 2 and n not in self.cols and n not in busy]
        if todo and (len(self.cols) + len(busy) < len(self.S) or f < 0.15):
            n = todo[0]
            return "fresh", n, self.rand_flips(n), None, self.job_time(n) * (0.6 if sum(n) > 1 else 0.5)
        us = self.usable()
        ns, L, kind = [], [], []
        long = {
            e for e in self.singles if e in self.cols and self.cols[e].placed and e not in us
        }  # nested, but longer than the table
        need = [
            e
            for e in self.singles
            if e in self.cand_set and e not in us and (e in long or e not in busy and self.forced.get(e, 0) < 8)
        ]
        if (
            need and f > 0.1 and (f < 0.92 or long)
        ):  # a size without any usable single-set marker may be impossible to cut exactly: make sure it exists
            # A single set too long for the table: every marker with that size is at least as long, so nothing else can help this order.
            # All workers try, by turns compressing the best layout and starting afresh (compression alone stays in one local optimum).
            e = min(need, key=lambda e: self.forced.get(e, 0))
            self.forced[e] = self.forced.get(e, 0) + 1
            c = self.cols.get(e)
            if e in long and self.forced[e] % 2:
                return "cont", e, c.flips, {"strip_width": c.L + 0.05, "items": self.shifted(c)}, self.job_time(e) * 1.5
            return "fresh", e, self.rand_flips(e), None, self.job_time(e)
        for n, c in us.items():
            ns.append(n)
            L.append(c.L)
            kind.append(("have", None))
        if CFG["learn_gain"] == 2:
            self.draw_law()
        if f < CFG["merge_end"]:
            spp = self.job_time((1,) + (0,) * (len(self.S) - 1)) / self.pc[0]
            Lm_ = self.lim["max_length"]
            if f < CFG["fresh_end"] or not us:  # new or repeated mixes, drawn from the model
                u = np.clip(self.model.sample(self.cand, spp, self.rng, CFG["noise"]), 0.3, 0.97)
                for n, v in zip(self.cand, u):
                    c = self.cols.get(n)
                    pen = CFG["rep"] * (c.runs if c else 0) + 0.02 * busy.count(n)
                    Lp = (
                        self.A @ n / (self.o.W * max(0.05, v - pen))
                    )  # few mixes, many repeats: the penalty alone must never reach v
                    if Lm_ is not None and Lp > Lm_ * 1.01:
                        continue  # a mix the table cannot take (1 % slack: the model is uncertain)
                    ns.append(n)
                    L.append(Lp)
                    kind.append(("fresh", None))
            top = sorted(us, key=lambda n: -self.util(n, us[n].L) - 0.002 * (sum(n) > 1))[:14]
            act = self.lp(list(us), [c.L for c in us.values()])[1] if us else {}
            pool = list(dict.fromkeys([list(us)[i] for i in act] + top))
            if f > CFG["merge_from"]:
                Lm = self.lim["max_length"] or math.inf
                for a, b in itertools.combinations_with_replacement(pool, 2):
                    n = tuple(x + y for x, y in zip(a, b))
                    base = us[a].L + us[b].L
                    m = self.merged.get((a, b), 0)
                    if sum(n) > self.km or any(v > q for v, q in zip(n, self.q)):
                        continue
                    gain = max(0.0, self.rng.normal(*self.expected("merge"))) - 0.004 * m - 0.02 * busy.count(n)
                    if n in us and us[n].L < base:
                        gain -= 0.001
                    if base * (1 - gain) <= Lm:
                        ns.append(n)
                        L.append(base * (1 - gain))
                        kind.append(("merge", (a, b)))
        gw = {n: self.gap_w(c) for n, c in us.items()} if CFG["gap_cont"] and f > CFG["cont_from"] else {}
        for n, c in us.items():  # continue compressing a known marker
            if f > CFG["cont_from"]:
                s = (
                    cont_scale(gw[n], gw.values(), CFG["gap_cont"]) if gw else 1.0
                )  # 1.0 when gap_cont = 0: the same draw as before
                mu, sd = self.expected("cont")
                g = max(0.0, self.rng.normal(mu * s, sd) * 60 / (60 + c.seconds)) - 0.01 * busy.count(n)
                ns.append(n)
                L.append(c.L * (1 - g))
                kind.append(("cont", None))
        Lm_ = self.lim["max_length"]
        if Lm_ and f > 0.2:  # markers a little too long for the table: compressing them is worth a try
            for n, c in self.cols.items():
                if c.placed and Lm_ < c.L <= Lm_ * 1.04 and self.rng.random() < math.exp(-(c.L / Lm_ - 1) / 0.012):
                    ns.append(n)
                    L.append(Lm_ * (0.998 + 0.004 * c.runs))
                    kind.append(("cont", None))
        _, sol = (self.ip if f > 0.4 else self.lp)(ns, L)
        picks = [(i, y * L[i]) for i, y in sol.items() if kind[i][0] != "have"]
        if not picks:
            n = min(
                self.cand,
                key=lambda n: (self.cols[n].runs if n in self.cols else 0) + 3 * busy.count(n) + self.r.random(),
            )
            return "fresh", n, self.rand_flips(n), None, self.job_time(n)
        i = self.r.choices([p[0] for p in picks], [max(p[1], 1e-9) for p in picks])[0]
        n, (kd, ab) = ns[i], kind[i]
        T = self.job_time(n)
        if kd == "fresh":
            return kd, n, self.rand_flips(n), None, T
        if kd == "merge":
            self.merged[ab] = self.merged.get(ab, 0) + 1
            self.expect = (us[ab[0]].L + us[ab[1]].L, 1.0)
            fl, warm = self.concat(us[ab[0]], us[ab[1]])
            return kd, n, fl, warm, T
        c = us.get(n) or self.cols[n]
        self.expect = (c.L, 60 / (60 + c.seconds))
        return kd, n, c.flips, {"strip_width": c.L + 0.05, "items": self.shifted(c)}, T

    def shifted(self, c, dx=0.01):
        """placed list translated so that the layout starts at x = dx."""
        it = self.items(c.n, c.flips)
        x0 = min(x for q in to_placements(it, c.placed, shift=False) for x, _ in q["vertices"])
        return [(int(i), r, x - x0 + dx, y) for i, r, x, y in c.placed]

    def concat(self, a: Column, b: Column):
        """Warm start for a+b: tries both orders and, where the mode allows, half-turned blocks; keeps the tightest seam."""
        W = self.o.W
        best = None
        can_turn = self.mode != "one_way" and not self.prot

        def block(c, turn):
            it = self.items(c.n, c.flips)
            P = self.shifted(c, 0.0)
            if turn:
                P = [(i, (r + 180) % 360, c.L - x, W - y) for i, r, x, y in P]
            polys = [
                [[px + x, py + y] for px, py in rot(it[i].piece["vertices"], int(round(r)) % 360)] for i, r, x, y in P
            ]
            return it, P, edge_profile(polys, W, 1), edge_profile(polys, W, -1)

        B = {(k, t): block(c, t) for k, c in (("a", a), ("b", b)) for t in ((False, True) if can_turn else (False,))}
        for (k1, t1), x in B.items():
            for (k2, t2), y in B.items():
                if k1 == k2 and a is not b or (a is b and (k1, k2) != ("a", "b")):
                    continue
                s = x[2] + y[3]
                off = float(np.max(s[np.isfinite(s)], initial=0.0)) + 0.05
                c1, c2 = (a, b) if k1 == "a" else (b, a)
                tot = max(c1.L, off + c2.L)
                if best is None or tot < best[0] - 1e-6:
                    best = (tot, off, (c1, t1, x), (c2, t2, y))
        tot, off, p, q = best
        n = tuple(x + y for x, y in zip(a.n, b.n))
        flips = ()
        if self.mode == "per_set":
            tf = lambda c, t: [v - f if t else f for v, f in zip(c.n, c.flips)]
            flips = tuple(x + y for x, y in zip(tf(p[0], p[1]), tf(q[0], q[1])))
        new = self.items(n, flips)
        fixed = self.mode == "per_set"

        def names(items):
            """(size, how many-th piece of that size) of every item: two pieces of one size may carry the same id."""
            out, seen = [], {}
            for t in items:
                k = (t.size, t.angles[0] if fixed else 0)
                out.append((t.size, seen.get(k, 0)))
                seen[k] = seen.get(k, 0) + 1
            return out

        key = {(nm, it.angles[0] if fixed else 0): i for i, (nm, it) in enumerate(zip(names(new), new))}
        old = {id(it): names(it) for it, *_ in (p[2], q[2])}
        out = [
            (key[(old[id(it)][i], float(round(r) % 360) if fixed else 0)], r, x + dx + 0.01, y)
            for (it, P, *_), dx in ((p[2], 0.0), (q[2], off))
            for i, r, x, y in P
        ]
        return flips, {"strip_width": tot + 0.06, "items": out}

    # ---- main loop
    def worker(self):
        while True:
            with self.lock:
                if self.stop_flag or self.left() < 1:
                    return
                try:
                    kd, n, fl, warm, T = self.choose()
                except Exception as e:  # a failed choice must not kill the worker: repeat the least tried mix instead
                    self.expect = None
                    self.last_err = repr(e)
                    self.stats["choose_errors"] = self.stats.get("choose_errors", 0) + 1
                    n = min(self.cand, key=lambda n: self.cols[n].runs if n in self.cols else 0)
                    kd, fl, warm, T = "fresh", self.rand_flips(n), None, self.job_time(n)
                T = self.fit_time(n, T)
                self.jobs += 1
                jid = self.jobs
                self.stats[kd] += 1
                expect = self.expect
                bw = (
                    kd == "fresh"
                    and self.mode == "per_set"
                    and CFG["ps_borrow"] > 0
                    and self.r.random() < CFG["ps_borrow"]
                )
                pw = kd == "fresh" and not bw and bool(self.ptab) and self.r.random() < CFG["pair_share"]
                if bw:
                    run = Borrow(self, n, T, jid * 7919 % 100003)
                    self.stats["borrow"] = self.stats.get("borrow", 0) + 1
                elif pw:
                    run = pairs.PairRun(
                        self,
                        n,
                        fl,
                        T,
                        jid * 7919 % 100003,
                        self.ptab,
                        CFG["pair_frac"],
                        CFG["pair_gmin"],
                        CFG["pair_split"],
                    )
                    self.stats["pair"] = self.stats.get("pair", 0) + 1
                else:
                    run = MarkerRun(
                        self.o, self.items(n, fl), T, jid * 7919 % 100003, 1, 0.5 if kd == "fresh" else 0.4, warm
                    )
                self.running[jid] = (run, n)
                dec = self.dec_open(kd, n, T, expect[0] if expect else None)
            kill = threading.Timer(max(0.5, min(T + 8, self.left())), run.stop)
            kill.start()
            try:
                res = run.run() if bw or not self.on_layout else run.run(self.follower(jid, n, fl))
            finally:
                kill.cancel()
            if bw:
                fl = run.flips  # the split was chosen from the free layout
            if pw and not run.used:
                self.stats["pair_plain"] = (
                    self.stats.get("pair_plain", 0) + 1
                )  # no pair fitted, or the step failed: the plain job ran
            ok = bool(res) and self.accept(n, fl, res[1])
            if not res and run.err and not run.stopped:
                self.diagnose(n)
            g = (
                self.realised(n, fl, res, ok, expect[0])
                if CFG["learn_gain"] == 2 and expect and not self.stop_flag
                else None
            )  # exact geometry, so outside the lock
            with self.lock:
                self.running.pop(jid, None)
                c = self.cols.setdefault(n, Column(n))
                c.runs += 1
                c.seconds += T
                self.dec_close(dec, n, res, ok)
                if g is not None:
                    self.believe(kd, g, expect[1])
                elif expect and not run.stopped:
                    self.learn(kd, expect, res[0] if res else None)
                if res and kd == "fresh":
                    self.model.add(n, T / float(self.pc @ n), self.util(n, res[0]))
                elif kd == "fresh":
                    self.last_err = run.err or "no layout"
                if bw and not res:
                    self.stats["borrow_failed"] = self.stats.get("borrow_failed", 0) + 1
            if ok:
                self.improved(kd, n)

    def follower(self, jid, n, fl):
        """Live view: hands every improvement of one running job to on_layout, one job until it ends, so that the picture does not jump between markers."""

        def improved(run):
            with self.lock:
                if self.stop_flag:
                    return
                if self.followed not in self.running:
                    self.followed = jid
                if self.followed != jid:
                    return
            try:
                self.on_layout(self, n, fl, run.best[1])
            except Exception as e:
                self.last_err = "live view: " + repr(e)  # the picture must never stop the search

        return improved

    def fit_time(self, n, T):
        """Seconds for the next job. The last job takes all the time that is left, but not while another size has no marker at all."""
        left = self.left()
        busy = [j[1] for j in self.running.values()]
        waiting = [
            e
            for e in self.singles
            if e != n and e in self.cand_set and e not in busy and not (e in self.cols and self.cols[e].placed)
        ]
        T = min(T, max(1.0, left - 0.3))
        if waiting:
            return min(T, max(0.5, (left - 0.3) / math.ceil((len(waiting) + 1) / self.procs)))
        return max(1.0, left - 0.3) if left - T < 4 else T

    # ---- pieces the engine cannot handle
    def refused(self, items):
        """The engine's error message for these items alone, or None when it accepts them."""
        run = MarkerRun(self.o, items, 0.05)
        kill = threading.Timer(5, run.stop)
        kill.start()
        try:
            res = run.run()
        finally:
            kill.cancel()
        return None if res or run.stopped else run.err.strip() or None

    def diagnose(self, n):
        """The engine gave an error for mix n. A piece it refuses even alone makes the order impossible, whatever the limits and the
        time: find it, end the search and name it. Each size is examined once, and only while it has no marker."""
        with self.lock:
            sizes = [
                i
                for i, v in enumerate(n)
                if v and i not in self.probed and not any(c.placed and m[i] for m, c in self.cols.items())
            ]
            self.probed.update(sizes)
        if not sizes:
            return
        square = Item("", {"id": "", "vertices": [[0, 0], [1, 0], [1, 1], [0, 1]]}, [0.0], [1])
        side = self.o.W / 10
        square.piece["vertices"] = [[x * side, y * side] for x, y in square.piece["vertices"]]
        err = self.refused([square])
        if err:
            self.fatal = self.fatal or RuntimeError("Bộ giác sơ đồ không chạy được: " + err.splitlines()[0][:160])
            self.stop()
            return
        alone = lambda i: [Item(t.size, t.piece, t.angles, t.slots[:1]) for t in self.items(self.singles[i], ())]
        bad = {}
        for i in sizes:
            for t in alone(i):
                if self.stop_flag:
                    return
                err = self.refused([t])
                if err:
                    bad.setdefault(t.piece["id"], (err, [t.size]))
        for pid, (_, where) in bad.items():  # the same piece is usually wrong in every size: say so at once
            for i, s in enumerate(self.S):
                if s not in where and any(t.piece["id"] == pid and self.refused([t]) for t in alone(i)):
                    where.append(s)
        if not bad:
            return

        def why(err):
            for key, text in (
                ("intersecting edges", "đường viền tự cắt"),
                ("duplicate points", "đường viền chạm vào chính nó (có đỉnh lặp lại)"),
                ("initial placement", f"không đặt vừa khổ vải {self.o.W:g} mm"),
            ):
                if key in err:
                    return text
            return 'bộ giác báo lỗi "' + err.splitlines()[0][:160] + '"'

        parts = [
            f"chi tiết {pid} cỡ {', '.join(sorted(where, key=self.S.index))}: {why(err)}"
            for pid, (err, where) in list(bad.items())[:5]
        ]
        self.fatal = self.fatal or Infeasible(
            "Bộ giác sơ đồ không xử lý được hình dạng rập ("
            + "; ".join(parts)
            + "). Nới giới hạn hoặc tăng thời gian không giúp được; hãy kiểm tra lại rập này."
        )
        self.stop()

    def shorten_missing(self):
        """Last chance for sizes whose only marker is a little too long for the table: the exact shortening of polish.py."""
        from .polish import slp  # numpy/scipy only; imported here because no other path of the planner needs it

        Lm = self.lim["max_length"]
        near = [c for e, c in self.cols.items() if sum(e) == 1 and c.placed and Lm and Lm < c.L <= 1.04 * Lm]
        for c in near:
            try:
                self.accept(
                    c.n,
                    c.flips,
                    slp(self.items(c.n, c.flips), c.placed, self.o.W, min(3.0, 0.05 * self.budget) / len(near))[0],
                )
            except Exception as e:
                self.last_err = f"polish {e!r}"

    def improved(self, kd, n):
        with self.lock:
            us = self.usable()
            v, _ = self.ip(list(us), [c.L for c in us.values()]) if us else (math.inf, {})
            u = self.total_area / (v * self.o.W)
            if u > self.best_u + 1e-6:
                self.best_u = u
                if self.on_update:
                    self.on_update(self, kd, n, u)

    def run(self):
        total = self.budget
        end = endgame.share(self, self.end_share) * total
        self.budget = total - end  # the whole schedule of the search moves forward
        self.precheck()
        self.start_pairs()
        self.t0 = time.time()
        th = [threading.Thread(target=self.worker, daemon=True) for _ in range(self.procs)]
        for t in th:
            t.start()
        for t in th:
            t.join()
        if self.fatal:
            raise self.fatal
        self.budget = total
        self.shorten_missing()
        us = self.usable()
        miss = [s for i, s in enumerate(self.S) if not any(n[i] for n in us)]
        if (
            miss
            or not math.isfinite(self.lp(list(us), [c.L for c in us.values()])[0])
            or (self.single_plan(us) is None and self.ilp(us, limit=8.0) is None)
        ):  # single-set markers for every size always reach the order
            raise Infeasible(self.why_infeasible(miss))
        if end:
            self.ending = True
            if CFG["end_replan"]:
                from .endgame_replan import endgame as replan

                replan(self, self.left(), endgame.WORKERS)
            else:
                endgame.run(self, self.left())
        return self

    def start_pairs(self):
        """The pair table in a thread of its own (cached by order): jobs use pairs from the moment it is ready and never wait for it."""
        if not CFG["pair_share"]:
            return

        def go():
            try:
                t = pairs.table(self.o, min(CFG["pair_secs"], 0.15 * self.budget))
                self.ptab = {k: v for k, v in t.items() if v[0] > CFG["pair_gmin"]}
            except Exception as e:
                self.last_err = f"pairs {e!r}"

        threading.Thread(target=go, daemon=True).start()

    def why_infeasible(self, miss):
        """Vietnamese explanation: which size could not be placed under the limits, and how long the best layout found is."""
        Lm, ms = self.lim["max_length"], self.lim["max_sets"]
        parts = []
        for s in miss or self.S:
            i = self.S.index(s)
            ls = [c.L for n, c in self.cols.items() if c.placed and n[i]]
            if Lm and ls:
                parts.append(
                    f"cỡ {s}: sơ đồ ngắn nhất giác được dài {min(ls):.0f} mm, vượt chiều dài bàn cắt {Lm:.0f} mm"
                )
            elif Lm:
                parts.append(
                    f"cỡ {s}: không giác được sơ đồ nào ngắn hơn bàn cắt {Lm:.0f} mm (một bộ cần tối thiểu {self.A[i] / self.o.W:.0f} mm)"
                )
            else:
                parts.append(f"cỡ {s}")
        tail = (
            " Hãy tăng chiều dài bàn cắt" + (", số bộ tối đa" if ms else "") + " hoặc tăng thời gian tính."
            if Lm
            else " Hãy nới giới hạn đã nhập hoặc tăng thời gian tính."
        )
        return "Không tìm được sơ đồ hợp lệ với giới hạn đã nhập (" + "; ".join(parts) + ")." + tail

    def precheck(self):
        Lm = self.lim["max_length"]
        for i, s in enumerate(self.S):
            for p in self.o.by_size[s]:
                h = max(y for _, y in p["vertices"]) - min(y for _, y in p["vertices"])
                w = max(x for x, _ in p["vertices"]) - min(x for x, _ in p["vertices"])
                if h > self.o.W + 0.01:
                    raise Infeasible(
                        f"Chi tiết {p['id']} cỡ {s} cao {h:.0f} mm, lớn hơn khổ vải {self.o.W:.0f} mm (chỉ được xoay 0° hoặc 180°)."
                    )
                if Lm and w > Lm:
                    raise Infeasible(
                        f"Chi tiết {p['id']} cỡ {s} dài {w:.0f} mm, lớn hơn chiều dài bàn cắt {Lm:.0f} mm."
                    )
            if Lm and self.A[i] / self.o.W > Lm:
                raise Infeasible(
                    f"Bàn cắt {Lm:.0f} mm quá ngắn: một bộ cỡ {s} cần tối thiểu {self.A[i] / self.o.W:.0f} mm (diện tích bộ chia khổ vải), thực tế thường dài hơn."
                )

    def stop(self):
        self.stop_flag = True
        with self.lock:
            for run, _ in self.running.values():
                run.stop()

    # ---- final integer programme
    def ilp(self, us, obj="fabric", forbid=(), limit=3.0, retry=True):
        """obj: fabric | markers (fewest different markers) | spreads (fewest spreads). forbid: supports already used.
        The fabric plan never comes back empty while the order is reachable: a time-out without a solution is retried with more time,
        then replaced by one marker per size when single-set markers exist. retry = False: `limit` is a hard bound and None may come back."""
        y = self._ilp(us, obj, forbid, limit)
        if y is None and retry and obj == "fabric" and not forbid and us:
            y = self._ilp(us, obj, forbid, max(limit * 4, 12.0)) or self.single_plan(us)
        return y

    def single_plan(self, us):
        y = {}
        for i, q in enumerate(self.q):
            e = tuple(int(i == j) for j in range(len(self.S)))
            if e not in us:
                return None
            y[e] = int(round(q))
        return y

    def _ilp(self, us, obj, forbid, limit):
        ns = list(us)
        L = np.array([us[n].L for n in ns])
        m = len(ns)
        N = np.array(ns, float).T
        cap = self.lim["max_layers"] or DEFAULT_LAYERS
        ub = np.array([min(q // v for v, q in zip(n, self.q) if v) for n in ns])
        if obj == "fabric" and not forbid:
            r = milp(
                L,
                constraints=LinearConstraint(N, self.q, self.q),
                integrality=np.ones(m),
                bounds=Bounds(0, ub),
                options={"time_limit": limit, "mip_rel_gap": 1e-6},
            )
            self.ilp_status = r.status
            return self.pick(r, ns, m)
        scale = float(L @ (self.q.sum() / m / np.maximum(1, np.array(ns).sum(1)))) or 1.0
        w = {"fabric": (0, 0), "markers": (1, 0), "spreads": (0, 1)}[obj]  # weights on binaries z, spreads t
        big = 0.02 * self.total_area / self.o.W  # one marker/spread is worth 2 % of the fabric
        c = np.concatenate([L, np.full(m, w[0] * big), np.full(m, w[1] * big)])
        cons = [
            LinearConstraint(np.hstack([N, np.zeros((len(self.S), 2 * m))]), self.q, self.q),
            LinearConstraint(np.hstack([np.eye(m), -np.diag(ub), np.zeros((m, m))]), -np.inf, 0),
            LinearConstraint(np.hstack([-np.eye(m), np.eye(m), np.zeros((m, m))]), -np.inf, 0),
            LinearConstraint(np.hstack([np.eye(m), np.zeros((m, m)), -cap * np.eye(m)]), -np.inf, 0),
        ]
        for sup in forbid:
            row = np.zeros(3 * m)
            row[m : 2 * m] = -1.0
            k = 0
            for n in sup:
                if n in us:
                    row[m + ns.index(n)] = 1.0
                    k += 1
            cons.append(LinearConstraint(row[None, :], -np.inf, k - 1))
        r = milp(
            c,
            constraints=cons,
            integrality=np.ones(3 * m),
            bounds=Bounds(0, np.concatenate([ub, np.ones(m), np.full(m, 1e4)])),
            options={"time_limit": limit, "mip_rel_gap": 1e-4},
        )
        return self.pick(r, ns, m)

    @staticmethod
    def pick(r, ns, m):
        return None if r.x is None else {ns[i]: int(round(v)) for i, v in enumerate(r.x[:m]) if v > 0.5}
