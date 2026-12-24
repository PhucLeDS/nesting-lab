#!/usr/bin/env python3
"""Reads the 1000-file run by the rule in docs/luat_doc_1000_file.md and prints its conclusions.

    python read_full1000.py FOLDER      FOLDER holds the opened runs-* folders (crypt.sh open)
    python read_full1000.py selftest

Standard library only. Gains and failed runs are handled as in read_final100.py.
"""
import random
import statistics
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from hpfn_lab import LabError, bootstrap, fmt, load_rows, max_t, need, read_json  # noqa: E402
from read_final100 import ALPHA, SEED, failed, judge  # noqa: E402

NEW = ("HE", "PE", "PZ")
GROUPS = {"dev": "8 file phát triển", "study28": "28 file đo", "final100": "100 file lượt trước", "new": "file chưa dùng"}


def choose(accepted, p_he, waste):
    """The base for the next round. p_he holds the p-values of the comparisons with HE."""
    if not accepted:
        return "HPFN gốc"
    if "HE" in accepted:
        return min((c for c in ("PE", "PZ") if c in accepted and p_he[f"{c}>HE"] <= ALPHA), key=waste.get, default="HE")
    return min(accepted, key=waste.get)


def study(group, rows):
    """group maps every file of the plan to its group."""
    r = judge(list(group), rows)
    kept = r["kept"]
    gain = {"HE": r["main"], "PE": r["second"]["PE"], "PZ": r["second"]["PZ"]}
    wa = {c: [rows[f, c]["wa_mm2"] / 1e6 for f in kept] for c in NEW}
    sets = {c: [rows[f, c]["n"] for f in kept] for c in NEW}
    refs = [[rows[f, c] for c in ("H0", "HR") if not failed(rows[f, c])] for f in kept]
    sets["ref"] = [statistics.fmean(x["n"] for x in y) for y in refs]
    wa["ref"] = [statistics.fmean(x["wa_mm2"] for x in y) / 1e6 for y in refs]
    fresh = [i for i, f in enumerate(kept) if group[f] == "new"]
    need(fresh, "no unused file in this run")
    p_all = max_t(gain, random.Random(SEED))
    p_new = max_t({c: [v[i] for i in fresh] for c, v in gain.items()}, random.Random(SEED))
    over = {c: [x - y for x, y in zip(wa["HE"], wa[c])] for c in ("PE", "PZ")}
    pairs = {}
    for c, v in over.items():
        pairs[f"{c}>HE"], pairs[f"HE>{c}"] = v, [-x for x in v]
    p_he = max_t(pairs, random.Random(SEED))
    waste = {c: sum(wa[c]) for c in NEW}
    accepted = [c for c in NEW if max(p_all[c], p_new[c]) <= ALPHA]
    ci = {c: bootstrap(v, random.Random(SEED)) for c, v in [*gain.items(), *((f"{c}-HE", v) for c, v in over.items())]}
    return dict(r, group=group, gain=gain, wa=wa, sets=sets, n_new=len(fresh), p_all=p_all, p_new=p_new, over=over, p_he=p_he,
                accepted=accepted, ci=ci, base=choose(accepted, p_he, waste),
                wall={c: statistics.median(rows[f, c]["wall_ms"] / 1000 for f in kept) for c in ("H0", *NEW)},
                sheet=sum(rows[f, "H0"]["sheet_mm2"] for f in kept) / 1e6)


def render(r):
    def span(k):
        return f"{fmt(r['ci'][k][0], 1, True)} đến {fmt(r['ci'][k][1], 1, True)}"
    ref_sets, ref_waste, n = sum(r["sets"]["ref"]), sum(r["wa"]["ref"]), len(r["kept"])
    L = ["# Kết luận theo docs/luat_doc_1000_file.md", "",
         f"- Số file: {len(r['files'])}, dùng {n}, trong đó {r['n_new']} file chưa từng dùng.",
         f"- File bị loại vì cả H0 và HR lỗi: {', '.join(r['dropped']) or 'không có'}.",
         f"- Lượt lỗi: {', '.join(f'{f} {c} ({s})' for f, c, s in r['errors']) or 'không có'}.", "",
         f"## 1. Mức cải thiện cuối cùng trên {n} file", "",
         "| Mã | Số bộ | So với mốc | Vải thừa (m²) | Lợi (m²) | Khoảng 95% | Giảm vải thừa | Vải dùng được | Giây (trung vị) |",
         "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
         f"| HPFN gốc (mốc) | {fmt(ref_sets, 1)} | | {fmt(ref_waste, 1)} | | | | {fmt(100 * (1 - ref_waste / r['sheet']), 2)}% | {fmt(r['wall']['H0'], 1)} |"]
    for c in NEW:
        s, w, g = sum(r["sets"][c]), sum(r["wa"][c]), sum(r["gain"][c])
        L.append(f"| {c} | {s} | {fmt(s - ref_sets, 1, True)} | {fmt(w, 1)} | {fmt(g, 1, True)} | {span(c)} | "
                 f"{fmt(100 * g / ref_waste, 2)}% | {fmt(100 * (1 - w / r['sheet']), 2)}% | {fmt(r['wall'][c], 1)} |")
    L += ["", "## 2. Mã nào được nghiệm thu", "",
          f"| Mã | p trên {n} file | p trên {r['n_new']} file chưa dùng | Kết luận |", "|---|---:|---:|---|"]
    L += [f"| {c} | {fmt(r['p_all'][c], 4)} | {fmt(r['p_new'][c], 4)} | {'**được nghiệm thu**' if c in r['accepted'] else 'chưa được'} |" for c in NEW]
    L += ["", "## 3. PE và PZ so với HE", "",
          "| Mã | Vải thừa ít hơn HE (m²) | Khoảng 95% | p tốt hơn HE | p kém hơn HE | Kết luận |", "|---|---:|---:|---:|---:|---|"]
    for c in ("PE", "PZ"):
        up, down = r["p_he"][f"{c}>HE"], r["p_he"][f"HE>{c}"]
        say = f"{c} tốt hơn HE" if up <= ALPHA else f"{c} kém hơn HE" if down <= ALPHA else "chưa phân biệt được"
        L.append(f"| {c} | {fmt(sum(r['over'][c]), 1, True)} | {span(c + '-HE')} | {fmt(up, 4)} | {fmt(down, 4)} | {say} |")
    up = [f for f, x in r["cad"].items() if x > 0]
    L += ["", "## Nền cho đợt sau", "", f"**{r['base']}**", "", "## Tham khảo", "",
          f"CAD trong lượt PE thêm {sum(r['cad'].values())} bộ, tăng ở {len(up)}/{len(r['cad'])} file: {', '.join(up) or 'không có'}.", "",
          "| Nhóm file | Số file | Bộ của mốc | HE | PE | PZ | Lợi HE (m²) | Lợi PE (m²) | Lợi PZ (m²) |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for g, name in GROUPS.items():
        at = [i for i, f in enumerate(r["kept"]) if r["group"][f] == g]
        sets = [fmt(sum(r["sets"]["ref"][i] for i in at), 1), *(str(sum(r["sets"][c][i] for i in at)) for c in NEW)]
        L.append(f"| {name} | {len(at)} | " + " | ".join([*sets, *(fmt(sum(r["gain"][c][i] for i in at), 1, True) for c in NEW)]) + " |")
    return "\n".join(L)


def selftest():
    names = [f"{i:06}" for i in range(60)]
    group = {f: ("dev", "study28", "final100")[i % 3] if i < 30 else "new" for i, f in enumerate(names)}

    def table(sets, used=None):  # a 9 m² sheet with sets of 1 m²; `used` replaces the sets on files used before
        def row(c, n, status="ok"):
            return dict(status=status, n=n, wa_mm2=(9 - n) * 1e6, sheet_mm2=9e6, wall_ms=1000, host_id="x",
                        stats=dict(n_hpfn=n) if c == "PE" else None)
        return {(f, c): row(c, n) for f in names
                for c, n in zip(("H0", "HR", *NEW), used if used and group[f] != "new" else sets)}
    r = study(group, table((4, 6, 6, 7, 5)))
    need(sum(r["gain"]["HE"]) == 60 and sum(r["gain"]["PE"]) == 120 and sum(r["gain"]["PZ"]) == 0, "gains")
    need(r["accepted"] == ["HE", "PE"] and r["base"] == "PE" and r["n_new"] == 30, "accepted codes")
    text = render(r)
    need("| HE | 360 | +60" in text and "PE tốt hơn HE" in text and "PZ kém hơn HE" in text and "**PE**" in text, "text")
    r = study(group, table((5, 5, 6, 6, 5)))
    need(r["base"] == "HE" and "| PE | +0,0 |" in render(r) and "chưa phân biệt được" in render(r), "HE wins a tie")
    r = study(group, table((5, 5, 5, 5, 5), used=(5, 5, 7, 7, 7)))
    need(max(r["p_all"].values()) <= ALPHA and not r["accepted"] and r["base"] == "HPFN gốc", "a gain only on used files does not count")
    rows = table((5, 5, 6, 5, 5))
    rows[names[0], "H0"] = dict(rows[names[0], "H0"], status="crash", n=0, wa_mm2=9e6)
    rows[names[1], "PE"] = dict(rows[names[1], "PE"], status="timeout", n=0, wa_mm2=9e6, stats=None)
    r = study(group, rows)
    need(sum(r["sets"]["ref"]) == 300 and sum(r["gain"]["PE"]) == -5 and len(r["errors"]) == 2, "failed runs")
    waste = {"HE": 9, "PE": 8, "PZ": 7}
    yes, no = {"PE>HE": 0.01, "PZ>HE": 0.01}, {"PE>HE": 0.2, "PZ>HE": 0.2}
    need(choose(["HE", "PE", "PZ"], yes, waste) == "PZ" and choose(["HE", "PE"], yes, waste) == "PE", "better than HE")
    need(choose(["HE", "PE", "PZ"], no, waste) == "HE" and choose(["PE", "PZ"], no, waste) == "PZ", "base without a clear winner")
    del rows[names[5], "PZ"]
    try:
        study(group, rows)
    except LabError:
        print("Self-test passed.")
        return
    raise LabError("a missing run was accepted")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    try:
        if sys.argv[1] == "selftest":
            selftest()
            return 0
        runs = [p.parent for p in sorted(Path(sys.argv[1]).glob("runs-*/meta.json"))]
        need(runs, "no opened runs-* folder here")
        plans = {m["plan_sha256"]: m["plan"] for m in (read_json(x / "meta.json") for x in runs)}
        need(len(plans) == 1, "run folders use different plans")
        plan = next(iter(plans.values()))
        if plan["protocol"] != "hpfn-full1000-4cpu":
            print("**CHỈ ĐỂ THỬ: đây không phải lượt 1000 file, đừng đọc như kết quả.**\n")
        print(render(study({f["id"]: f["group"] for f in plan["files"]}, load_rows(runs))))
        return 0
    except (LabError, OSError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
