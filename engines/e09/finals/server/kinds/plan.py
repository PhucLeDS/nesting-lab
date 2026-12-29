"""kind=plan: choose size mixes, nest them, then pick layers with an integer programme (three or more alternative plans)."""

from __future__ import annotations
import time
from ..core import to_placements
from ..job import Job
from ..plans import PLAN_TITLES, build_plan, mix_text, split_layers
from ..planner import CFG, DEFAULT_LAYERS, Infeasible, Planner
from ..polish import polish_columns

PHASES = ((0.2, "Khảo sát tỷ lệ cỡ"), (0.65, "Giác và ghép các sơ đồ tốt"), (1.0, "Nén các sơ đồ được chọn"))
ACTIONS = {"fresh": "Giác mới", "merge": "Ghép và nén", "cont": "Nén tiếp", "end": "Nén kỹ"}
MAX_PLANS = 3


def finishing_time(budget: float) -> float:
    """Seconds kept free after the search for picking layers, the last shortening and writing the plans: 13-15 s were needed at 300 s, and
    the whole job has to end inside the budget."""
    return min(
        17.0, 0.13 * budget + 3.0
    )  # +3 s: a 30 s run went 1 to 3 s over its budget with .13 * budget alone (F53)


def run(job: Job):
    job.phase = PHASES[0][1]
    planner = Planner(
        job.o,
        job.mode,
        job.lim,
        job.prot,
        max(3.0, job.budget - finishing_time(job.budget)),
        _progress_reporter(job),
        on_layout=_live_layout(job),
    )
    job.add_stopper(planner.stop)
    job.say(f"{len(planner.cand)} tỷ lệ cỡ ứng viên, {planner.procs} luồng tính")
    if CFG["islands"] > 1:
        from ..pool import pooled_run

        pooled_run(planner, CFG["islands"], job)
    else:
        planner.run()
    job.decisions = planner.decisions_report()
    job.phase = "Chọn số lớp và kiểm tra"
    usable = planner.usable()
    job.say(f"Đã giác {planner.jobs} lượt, có {len(usable)} sơ đồ hợp lệ. Giải quy hoạch nguyên để chọn số lớp")
    t = time.time()
    picks = _choose_layer_assignments(planner, usable, max(0.5, min(3.0, 0.12 * (job.budget - job.elapsed()))))
    choosing = time.time() - t
    if picks and _polish(job, planner, usable, picks, choosing):
        usable = planner.usable()
        picks = _choose_again(job, planner, usable, picks)
    if not picks:
        raise Infeasible("Không ghép được các sơ đồ thành phương án đúng số lượng với giới hạn đã nhập.")
    for i, (objective, layers) in enumerate(picks):
        job.plans.append(_plan_from_layers(job, planner, usable, i, objective, layers))
    if len(picks) < MAX_PLANS:
        _add_variants(job, planner, usable, picks)
    if len(job.plans) < MAX_PLANS:
        job.say("Đơn hàng và giới hạn này chỉ cho ít hơn 3 phương án khác nhau")


def _live_layout(job: Job):
    """Planner callback for the marker that is being nested right now, so the page moves from the first second to the last."""

    def show(planner, mix, flips, placed):
        if not job.preview_due():
            return
        pieces = to_placements(planner.items(mix, flips), placed)
        length = max(x for q in pieces for x, _ in q["vertices"])
        job.set_preview(dict(zip(planner.S, mix)), length, 100 * planner.util(mix, length), pieces)

    return show


def _progress_reporter(job: Job):
    """Planner callback: efficiency trace, phase, live preview and a log line at most once a second."""
    last_log = [0.0]

    def report(planner, action, mix, utilisation):
        job.note_efficiency(100 * utilisation)
        done = 0.99 if planner.ending else 0.99 * planner.elapsed() / planner.budget
        job.phase = next((text for limit, text in PHASES if done < limit), PHASES[-1][1])
        column = planner.cols.get(mix)
        if column is not None and column.placed and job.preview_due():
            job.set_preview(
                dict(zip(planner.S, mix)),
                column.L,
                100 * planner.util(mix, column.L),
                to_placements(planner.items(mix, column.flips), column.placed),
            )
        if time.time() - last_log[0] > 1:
            last_log[0] = time.time()
            job.say(
                f"{ACTIONS[action]} sơ đồ {mix_text(mix, planner.S)}: hiệu suất toàn đơn hàng {100 * utilisation:.2f}%"
            )

    return report


def _choose_again(job: Job, planner: Planner, usable: dict, picks: list) -> list:
    """The choice after the last shortening, with the time that is left. The earlier plans stay valid (their markers only became shorter), so
    they are kept when the solver finds nothing cheaper in time."""
    cost = lambda ps: min(sum(usable[mix].L * v for mix, v in layers.items()) for _, layers in ps)
    new = _choose_layer_assignments(
        planner, usable, max(0.5, min(3.0, (job.budget - job.elapsed() - 2) / 4)), retry=False
    )
    if new and len(new) >= len(picks) and cost(new) <= cost(picks) + 1e-6:
        return new
    return sorted(picks, key=lambda p: cost([p]))


def _choose_layer_assignments(planner: Planner, usable: dict, limit: float = 3.0, retry: bool = True) -> list:
    """[(objective, {mix: layers})], cheapest fabric first: best fabric, fewest markers, fewest spreads, then alternatives. `limit`: seconds per programme."""
    picks, seen = [], []
    for objective in ("fabric", "markers", "spreads"):
        layers = planner.ilp(usable, objective, limit=limit, retry=retry)
        if layers and set(layers) not in seen:
            seen.append(set(layers))
            picks.append((objective, layers))
    while len(picks) < MAX_PLANS:
        layers = planner.ilp(usable, "fabric", forbid=seen, limit=limit)
        if not layers or set(layers) in seen:
            break
        seen.append(set(layers))
        picks.append(("alt", layers))
    picks.sort(key=lambda t: sum(usable[mix].L * v for mix, v in t[1].items()))
    return picks


def _polish(job: Job, planner: Planner, usable: dict, picks: list, choosing: float) -> int:
    """Shorten the markers of the chosen plans with the time that is left (a few seconds; less when the user pressed stop). `choosing` = seconds
    the first choice of layers took: the second one, after this, takes about as long."""
    job.phase = "Rút ngắn lần cuối"
    before = sum(usable[mix].L * v for mix, v in picks[0][1].items())
    t = time.time()
    _specs(planner, usable, picks[0][1])
    writing = (
        time.time() - t
    )  # writing and checking the plans takes about five times this; seconds for very detailed outlines
    left = (
        3.0 if planner.stop_flag else job.budget - (time.time() - job.t0) - max(3.0, 1.2 * choosing + 5 * writing + 1.5)
    )
    shorter = polish_columns(
        planner,
        list({mix: 0 for _, layers in picks for mix in layers}),
        min(8.0, max(min(2.0, 0.1 * job.budget), left)),
    )  # a 5 s job must not spend 2 s more on this
    if shorter:
        after = sum(planner.cols[mix].L * v for mix, v in picks[0][1].items())
        job.say(
            f"Rút ngắn lần cuối: {shorter} sơ đồ ngắn hơn, bớt {(before - after) / 1000:.2f} m vải ({100 * (1 - after / before):.2f}%)"
        )
        job.note_efficiency(100 * planner.total_area / (after * planner.o.W))
    return shorter


def _add_variants(job: Job, planner: Planner, usable: dict, picks: list):
    """Few choices of mixes (one set per marker, a short table, a tiny order): complete the list with plans that keep the mixes of a plan
    found above but lay the pieces out differently, then with lower stacks of cloth. Nothing is added when neither exists."""
    fabric = lambda layers, columns: sum(columns[mix].L * y for mix, y in layers.items()) / 1000
    best = fabric(picks[0][1], usable)
    variants = []
    for base, (_, layers) in enumerate(picks):
        others = {mix: found for mix in layers if (found := planner.other_layouts(mix))}
        for k in range(max(map(len, others.values()), default=0)):
            changed = {mix: found[k] for mix, found in others.items() if k < len(found)}
            columns = {**usable, **changed}
            text = {
                "base": job.plans[base]["name"],
                "n": len(changed),
                "mixes": ", ".join(mix_text(mix, planner.S) for mix in changed),
                "cost": f"Tốn hơn phương án tốt nhất {extra:.2f} m vải."
                if (extra := fabric(layers, columns) - best) >= 0.005
                else "Lượng vải gần như bằng phương án tốt nhất.",
            }
            variants.append(("layout", layers, columns, None, text))
        if variants:
            break  # the cheapest plan with other layouts is enough
    variants = variants[: MAX_PLANS - len(picks)]
    limit = planner.lim["max_layers"] or DEFAULT_LAYERS
    layers = picks[0][1]
    spreads = lambda cap: [v for y in layers.values() for v in split_layers(y, cap)]
    before = max(spreads(limit))
    cap = before
    for part in range(2, 2 + MAX_PLANS - len(picks) - len(variants)):
        if (lower := -(-before // part)) >= cap:
            break
        cap = lower
        variants.append(
            (
                "thin",
                layers,
                usable,
                cap,
                {"cap": cap, "before": before, "spreads": len(spreads(cap)), "spreads_before": len(spreads(limit))},
            )
        )
    for kind, layers, columns, cap, text in variants:
        name, description = PLAN_TITLES[kind]
        job.plans.append(
            build_plan(
                job.o,
                job.req,
                job.lim,
                job.mode,
                job.piece_rot,
                _specs(planner, columns, layers),
                plan_id="",
                name=name,
                description=description.format(**text),
                recommended=False,
                whole_order=True,
                minutes=job.elapsed() / 60,
                layer_cap=cap,
            )
        )
    job.plans[1:] = sorted(
        job.plans[1:], key=lambda p: (round(p["metrics"]["total_fabric_m"], 6), p["metrics"]["n_spreads"])
    )  # best first, as without variants
    names = [plan["name"] for plan in job.plans]
    for i, plan in enumerate(job.plans):
        plan["id"] = f"P{i + 1}"
        nth = names[:i].count(names[i]) + 1
        if nth > 1 and names[i] in (PLAN_TITLES["layout"][0], PLAN_TITLES["thin"][0]):
            plan["name"] = f"{names[i]} ({nth})"


def _specs(planner: Planner, columns: dict, layers: dict) -> list:
    longest_first = sorted(layers.items(), key=lambda t: -columns[t[0]].L * t[1])
    return [
        (dict(zip(planner.S, mix)), y, to_placements(planner.items(mix, columns[mix].flips), columns[mix].placed))
        for mix, y in longest_first
    ]


def _plan_from_layers(job: Job, planner: Planner, usable: dict, rank: int, objective: str, layers: dict) -> dict:
    name, description = PLAN_TITLES["fabric" if rank == 0 else "alt" if objective == "fabric" else objective]
    return job.make_plan(job.o, _specs(planner, usable, layers), f"P{rank + 1}", name, description, rank == 0)
