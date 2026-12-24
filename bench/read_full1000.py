#!/usr/bin/env python3
"""Reads the 1000-file run by the rule in docs/luat_doc_1000_file.md and writes its report package.

    python read_full1000.py FOLDER OUT      FOLDER holds the opened runs-* folders, OUT gets
                                            runs.csv, files.csv, summary.md and config.json
    python read_full1000.py selftest

A missing, repeated or mixed run is an error: nothing is skipped. The environment names the build:
GITHUB_SHA, REF and REF_SHA. Standard library only.
"""
import csv
import os
import random
import re
import statistics
import sys
import tomllib
from collections import Counter
from pathlib import Path

sys.dont_write_bytecode = True
from hpfn_lab import LabError, bootstrap, fmt, max_t, need, read_json, write_atomic, write_json  # noqa: E402
from read_final100 import ALPHA, SEED, failed, judge  # noqa: E402

CODES = ["H0", "HR", "HE", "PE", "PZ"]
NEW = ("HE", "PE", "PZ")
CAD = ("PE", "PZ")
MIN_LESS = 0.01  # PE or PZ must waste at least this share less than HE to replace it
TOP = 20
GROUPS = {"new": "chưa dùng", "dev": "phát triển", "study28": "28 file đo", "final100": "100 file cũ"}
SAME = 1e-9  # m², rounding only


# ---------------------------------------------------------------- reading

def load(folder):
    """Every run of the study, or an error that names what is missing, repeated or mixed."""
    dirs = sorted(p for p in Path(folder).iterdir() if p.is_dir())
    need(dirs, f"no run folder in {folder}")
    metas = {d: read_json(d / "meta.json") for d in dirs}
    jobs = {d: read_json(d / "job.json") for d in dirs}
    for what, get in (("plans", lambda m: m["plan_sha256"]), ("lab scripts", lambda m: m["lab_sha256"]),
                      ("original programs", lambda m: m["exes"]["ref"]["sha256"]), ("new programs", lambda m: m["exes"]["new"]["sha256"])):
        need(len({get(m) for m in metas.values()}) == 1, f"the jobs used different {what}")
    plan = next(iter(metas.values()))["plan"]
    rows, seen, bad = {}, Counter(), []
    for d in dirs:
        for home in sorted((d / "runs").glob("*/*")):
            f, c = home.parent.name, home.name
            if not (home / "row.json").is_file() or ".interrupted" in c:
                bad.append(f"{d.name}: {f}/{c} was started but not finished")
                continue
            r = read_json(home / "row.json")
            if (r["file"], r["code"]) != (f, c) or f not in jobs[d]["files"].split(","):
                bad.append(f"{d.name}: {f}/{c} holds {r['file']}/{r['code']} of the job for {jobs[d]['files']}")
            m = metas[d]
            exe = next((m["exes"][x["exe"]]["sha256"] for x in plan["codes"] if x["id"] == c), None)
            if (r["plan_sha256"], r["host_id"], r["exe_sha256"], r["input_sha256"]) != (
                    m["plan_sha256"], m["host_id"], exe, m["inputs"].get(f, {}).get("sha256")):
                bad.append(f"{d.name}: {f}/{c} does not belong to its job")
            seen[f, c] += 1
            rows[f, c] = dict(r, job=jobs[d]["job"], attempt=jobs[d]["attempt"], cpu=m["host"]["cpu"])
    want = {(f["id"], c) for f in plan["files"] for c in CODES}
    bad += [f"{f}/{c} is missing" for f, c in sorted(want - set(seen))]
    bad += [f"{f}/{c} is not in the plan" for f, c in sorted(set(seen) - want)]
    bad += [f"{f}/{c} appears {k} times" for (f, c), k in sorted(seen.items()) if k > 1]
    bad += [f"job {j} appears {k} times" for j, k in sorted(Counter(x["job"] for x in jobs.values()).items()) if k > 1]
    need(not bad, f"{len(bad)} problems, no conclusion:\n  " + "\n  ".join(bad[:50]))
    return plan, rows, list(metas.values()), sorted(jobs.values(), key=lambda j: j["job"])


# ---------------------------------------------------------------- the rule

def choose(accepted, p_he, waste):
    """The base for the next round. p_he holds the p-values of the comparisons with HE."""
    if not accepted:
        return "HPFN gốc"
    if "HE" not in accepted:
        return min(accepted, key=waste.get)
    return min((c for c in CAD if all(replaces(c, accepted, p_he, waste))), key=waste.get, default="HE")


def replaces(c, accepted, p_he, waste):
    return c in accepted, p_he[f"{c}>HE"] <= ALPHA, waste[c] <= (1 - MIN_LESS) * waste["HE"]


def study(group, rows):
    """group maps every file of the plan to its group."""
    r = judge(list(group), rows)
    kept = r["kept"]
    wa = {c: [rows[f, c]["wa_mm2"] / 1e6 for f in kept] for c in CODES}
    refs = [[rows[f, c] for c in ("H0", "HR") if not failed(rows[f, c])] for f in kept]
    ref = [statistics.fmean(x["wa_mm2"] for x in y) / 1e6 for y in refs]
    gain = {c: [b - x for b, x in zip(ref, wa[c])] for c in CODES}
    need(all(abs(a - b) < SAME for a, b in zip(gain["HE"], r["main"])), "the reference differs from read_final100.py")
    fresh = [i for i, f in enumerate(kept) if group[f] == "new"]
    need(fresh, "no unused file in this run")
    tested = {c: gain[c] for c in NEW}
    p_all = max_t(tested, random.Random(SEED))
    p_new = max_t({c: [v[i] for i in fresh] for c, v in tested.items()}, random.Random(SEED))
    over = {c: [x - y for x, y in zip(wa["HE"], wa[c])] for c in CAD}
    pairs = {}
    for c, v in over.items():
        pairs[f"{c}>HE"], pairs[f"HE>{c}"] = v, [-x for x in v]
    p_he = max_t(pairs, random.Random(SEED))
    waste = {c: sum(wa[c]) for c in NEW}
    accepted = [c for c in NEW if max(p_all[c], p_new[c]) <= ALPHA]
    return dict(files=list(group), group=group, kept=kept, dropped=r["dropped"], errors=r["errors"], cad=r["cad"], rows=rows,
                wa=wa, ref=ref, ref_sets=[statistics.fmean(x["n"] for x in y) for y in refs], gain=gain, over=over,
                p_all=p_all, p_new=p_new, p_he=p_he, waste=waste, accepted=accepted, base=choose(accepted, p_he, waste))


# ---------------------------------------------------------------- the package

def error_text(r):
    parts = [f"exit code {r['exit_code']}"] if r["exit_code"] else []
    parts += [str(x) for x in r["errors"]]
    return "; ".join(parts + [f"validate --mode {m} exits with {x}" for m, x in r["native_exit"].items() if x])


def seed_of(code):
    return "built-in" if "args" in code else str(code["seed"])


def write_csv(path, head, lines):
    with open(path, "w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows([head, *lines])


def write_tables(out, plan, r):
    seeds = {c["id"]: seed_of(dict(plan["common_config"], **c)) for c in plan["codes"]}
    lines = []
    for f in r["files"]:
        for c in CODES:
            x = r["rows"][f, c]
            # H0, HR and HE have no CAD part, so the HPFN part gives their final sets.
            hpfn = "" if failed(x) else x["stats"]["n_hpfn"] if c in CAD else x["n"]
            lines.append([f"set_{f}.json", r["group"][f], c, seeds[c], x["n"], hpfn, round(x["wa_mm2"] / 1e6, 9), x["sheet_mm2"] / 1e6,
                          round(100 * (1 - x["wa_mm2"] / x["sheet_mm2"]), 6), round(x["wall_ms"] / 1000, 3),
                          x["status"], error_text(x), x["job"], x["attempt"], x["cpu"]])
    write_csv(out / "runs.csv", ["file", "group", "code", "seed", "n_sets", "n_hpfn", "WA_m2", "sheet_m2", "used_pct", "seconds",
                                 "status", "error", "job", "job_attempt", "cpu"], lines)
    at = {f: i for i, f in enumerate(r["kept"])}
    lines = []
    for f in r["files"]:
        i = at.get(f)  # None when H0 and HR both failed: there is no reference
        more = [""] * 6 if i is None else [r["ref"][i], *(r["gain"][c][i] for c in NEW), *(-r["over"][c][i] for c in CAD)]
        lines.append([f"set_{f}.json", r["group"][f], *(round(r["rows"][f, c]["wa_mm2"] / 1e6, 9) for c in CODES),
                      *(x if x == "" else round(x, 9) + 0.0 for x in more)])
    write_csv(out / "files.csv", ["file", "group", *(f"WA_{c}_m2" for c in CODES), "reference_m2", *(f"gain_{c}_m2" for c in NEW),
                                  "WA_PE_minus_WA_HE_m2", "WA_PZ_minus_WA_HE_m2"], lines)


def check_tables(out, r):
    """Reads both tables back, so summary.md is known to agree with the files next to it."""
    def read(name):
        with open(out / name, encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))
    runs, files = read("runs.csv"), read("files.csv")
    need(len(runs) == len({(x["file"], x["code"]) for x in runs}) == len(r["files"]) * len(CODES), "runs.csv has missing or repeated lines")
    need(len(files) == len({x["file"] for x in files}) == len(r["files"]), "files.csv has missing or repeated lines")
    kept = {f"set_{f}.json" for f in r["kept"]}
    for c in CODES:
        mine = [x for x in runs if x["code"] == c and x["file"] in kept]
        need(sum(int(x["n_sets"]) for x in mine) == sum(r["rows"][f, c]["n"] for f in r["kept"]), f"runs.csv: sets of {c}")
        need(abs(sum(float(x["WA_m2"]) for x in mine) - sum(r["wa"][c])) < 1e-5, f"runs.csv: waste of {c}")
        need(abs(sum(float(x[f"WA_{c}_m2"]) for x in files if x["file"] in kept) - sum(r["wa"][c])) < 1e-5, f"files.csv: waste of {c}")


def config(plan, metas, jobs):
    env = {k: os.environ.get(k) for k in ("GITHUB_SHA", "REF", "REF_SHA")}
    need(all(env.values()), "GITHUB_SHA, REF and REF_SHA must be set")
    here = Path(__file__).resolve().parent
    build = dict(re.findall(r'^(?:export )?(TOOLCHAIN|BUILD_ARGS|RUSTFLAGS)="([^"]*)"', (here / "build.sh").read_text(encoding="utf-8"), re.M))
    need(len(build) == 3, "build.sh no longer names its settings")
    lock = tomllib.loads((here.parent / "Cargo.lock").read_text(encoding="utf-8"))
    codes = {}
    for c in plan["codes"]:
        new = c["exe"] == "new"
        codes[c["id"]] = dict(label=c["label"], program="hpfn_new" if new else "hpfn_orig", arguments=c.get("args") or plan["new_args"])
        if new:
            codes[c["id"]]["config"] = dict(plan["common_config"], **c["config"], code=c["id"])
    common = plan["common_config"]
    return dict(
        commit=env["GITHUB_SHA"], ref_commit=dict(given=env["REF"], commit=env["REF_SHA"]),
        plan=dict(name=plan["protocol"], sha256=metas[0]["plan_sha256"], files=len(plan["files"]), files_per_job=plan["files_per_job"],
                  groups=Counter(f["group"] for f in plan["files"])),
        codes=codes,
        seed=dict(HPFN="constants in src/solve.rs, the same in all five codes; no option changes them",
                  CAD=f"{common['seed']} from the plan; only PE and PZ have a CAD part",
                  statistics=SEED,
                  note="the solvers run threads against the clock, so a seed does not make a run repeatable"),
        time_limits_s=dict(killed_after=plan["limits"]["hard_wall_s"], deadline=common["deadline_s"], stop=common["stop_s"],
                           spare_time_until=common["repair_until_s"], hpfn_tiles=common["hpfn"]["cell_budget_s"],
                           hpfn_squeeze=common["hpfn"]["squeeze_s"]),
        cpus_per_run=plan["resources"]["threads"],
        machines=dict(jobs=len(jobs), cpu=Counter(m["host"]["cpu"] for m in metas), system=Counter(m["host"]["system"] for m in metas),
                      runner_image=Counter(j["image"] for j in jobs)),
        programs={k: metas[0]["exes"][n]["sha256"] for k, n in (("hpfn_orig", "ref"), ("hpfn_new", "new"))},
        lab_sha256=metas[0]["lab_sha256"],
        python=dict(run=Counter(m["python"] for m in metas), report=sys.version.split()[0], libraries="standard library only"),
        rust=dict(build, libraries={f"{p['name']} {p['version']}" for p in lock["package"]}))


def summary(r, jobs):
    rows, kept, ref = r["rows"], r["kept"], r["ref"]

    def span(v, d=1):
        lo, hi = bootstrap(v, random.Random(SEED))
        return f"{fmt(lo, d, True)} đến {fmt(hi, d, True)}"

    def yes(x):
        return "có" if x else "không"

    def table(at):
        base, sheet = sum(ref[i] for i in at), sum(rows[kept[i], "H0"]["sheet_mm2"] for i in at) / 1e6
        L = ["| Mã | Số bộ | Vải thừa (m²) | Giảm vải thừa | Vải dùng được | Lợi (m²) | Khoảng 95% | Tốt hơn / bằng / kém mốc | Giây trung bình | Giây lớn nhất |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
             f"| *Mốc* | {fmt(sum(r['ref_sets'][i] for i in at), 1)} | {fmt(base, 3)} | | {fmt(100 * (1 - base / sheet), 2)}% | | | | | |"]
        for c in CODES:
            g, w = [r["gain"][c][i] for i in at], sum(r["wa"][c][i] for i in at)
            s = [rows[kept[i], c]["wall_ms"] / 1000 for i in at]
            L.append(f"| {c} | {sum(rows[kept[i], c]['n'] for i in at)} | {fmt(w, 3)} | {fmt(100 * sum(g) / base, 2, True)}% | "
                     f"{fmt(100 * (1 - w / sheet), 2)}% | {fmt(sum(g), 3, True)} | {span(g)} | "
                     f"{sum(x > SAME for x in g)} / {sum(abs(x) <= SAME for x in g)} / {sum(x < -SAME for x in g)} | "
                     f"{fmt(statistics.fmean(s), 1)} | {fmt(max(s), 1)} |")
        return L

    def of(group):
        return [i for i, f in enumerate(kept) if r["group"][f] == group]

    fresh = of("new")
    L = ["# Kết quả lượt 1000 file", "", "Đọc theo `docs/luat_doc_1000_file.md`. Mọi con số chỉ lấy từ lượt này.", "",
         f"- Số lượt chạy: {len(rows)} = {len(r['files'])} file × {len(CODES)} mã, không thiếu và không trùng.",
         f"- Dùng {len(kept)} file, trong đó {len(fresh)} file chưa từng dùng.",
         f"- File bị loại vì cả H0 và HR lỗi: {', '.join(r['dropped']) or 'không có'}.",
         "- Mốc của mỗi file = trung bình của H0 và HR. H0 và HR là hai lần chạy cùng một thuật toán, nên lợi của chúng chỉ là nhiễu.", "",
         "## Kết luận", "",
         f"- Được nghiệm thu: **{', '.join(r['accepted']) or 'không mã nào'}**.",
         f"- Nền cho đợt sau: **{r['base']}**.", "",
         f"## 1. Cả {len(kept)} file", "", *table(range(len(kept))), "",
         f"## 2. {len(fresh)} file chưa từng dùng", "", *table(fresh), "", "## 3. Từng nhóm file cũ", ""]
    for g in list(GROUPS)[1:]:
        if of(g):
            L += [f"### {GROUPS[g]} (`{g}`, {len(of(g))} file)", "", *table(of(g)), ""]
    L += ["## 4. Mã nào được nghiệm thu (câu 2)", "", f"Được nghiệm thu khi p ≤ {fmt(ALPHA, 2)} ở cả hai cột.", "",
          f"| Mã | p trên {len(kept)} file | p trên {len(fresh)} file chưa dùng | Được nghiệm thu |", "|---|---:|---:|---|",
          *(f"| {c} | {fmt(r['p_all'][c], 4)} | {fmt(r['p_new'][c], 4)} | {yes(c in r['accepted'])} |" for c in NEW), "",
          "## 5. PE và PZ so với HE (câu 3)", "",
          "| Mã | Vải thừa ít hơn HE (m²) | Khoảng 95% | p tốt hơn HE | p kém hơn HE | Kết luận |", "|---|---:|---:|---:|---:|---|"]
    for c in CAD:
        up, down = r["p_he"][f"{c}>HE"], r["p_he"][f"HE>{c}"]
        say = f"{c} tốt hơn HE" if up <= ALPHA else f"{c} kém hơn HE" if down <= ALPHA else "chưa phân biệt được"
        L.append(f"| {c} | {fmt(sum(r['over'][c]), 3, True)} | {span(r['over'][c])} | {fmt(up, 4)} | {fmt(down, 4)} | {say} |")
    L += ["", "## 6. Chọn nền", "", "PE hoặc PZ chỉ thay HE khi đạt cả ba điều kiện.", "",
          "| Mã | Được nghiệm thu | p ≤ 0,05 ở câu 3 | Vải thừa ít hơn HE ít nhất 1% | Thay HE |", "|---|---|---|---|---|"]
    for c in CAD:
        ok = replaces(c, r["accepted"], r["p_he"], r["waste"])
        less = 100 * (1 - r["waste"][c] / r["waste"]["HE"])
        L.append(f"| {c} | {yes(ok[0])} | {yes(ok[1])} | {yes(ok[2])} ({fmt(less, 2, True)}%) | {yes('HE' in r['accepted'] and all(ok))} |")
    L += ["", f"Nền được chọn: **{r['base']}**.", "", "## 7. Thời gian chạy mỗi file", "",
          "| Mã | Giây trung bình | Giây trung vị | Giây lớn nhất |", "|---|---:|---:|---:|"]
    wall = {c: [rows[f, c]["wall_ms"] / 1000 for f in kept] for c in CODES}
    L += [f"| {c} | {fmt(statistics.fmean(v), 1)} | {fmt(statistics.median(v), 1)} | {fmt(max(v), 1)} |" for c, v in wall.items()]
    slower = [x - (a + b) / 2 for x, a, b in zip(wall["HE"], wall["H0"], wall["HR"])]
    mean, base = statistics.fmean(slower), statistics.fmean(wall["H0"] + wall["HR"])
    lo, hi = (x / len(slower) for x in bootstrap(slower, random.Random(SEED)))
    L += ["", (f"**HE chạy lâu hơn H0 và HR trung bình {fmt(mean, 1)} giây mỗi file ({fmt(100 * mean / base, 1, True)}%).**" if mean > 0 else
               f"HE không lâu hơn H0 và HR: trung bình {fmt(mean, 1, True)} giây mỗi file ({fmt(100 * mean / base, 1, True)}%).")
          + f" Khoảng 95%: {fmt(lo, 1, True)} đến {fmt(hi, 1, True)} giây.", "",
          "## 8. Phần CAD trong lượt PE", "",
          f"CAD thêm {sum(r['cad'].values())} bộ, tăng ở {sum(x > 0 for x in r['cad'].values())}/{len(r['cad'])} file.", "",
          f"## 9. {TOP} file lợi nhất và {TOP} file kém nhất của mỗi mã", ""]
    old = [i for i, f in enumerate(kept) if r["group"][f] != "new"]
    L += [f"Chỉ lấy từ {len(old)} file cũ. Đơn vị: lợi so với mốc (m²).", ""]
    for c in CODES:
        best = sorted(old, key=lambda i: (-round(r["gain"][c][i], 6), kept[i]))[:TOP]
        worst = sorted(old, key=lambda i: (round(r["gain"][c][i], 6), kept[i]))[:TOP]
        L += [f"### {c}" + (" (chỉ là nhiễu)" if c in ("H0", "HR") else ""), "",
              "| STT | File lợi nhất | Nhóm | Lợi | File kém nhất | Nhóm | Lợi |", "|---:|---|---|---:|---|---|---:|"]
        L += [f"| {k} | " + " | ".join(f"{kept[i]} | {r['group'][kept[i]]} | {fmt(r['gain'][c][i], 3, True)}" for i in (a, b)) + " |"
              for k, (a, b) in enumerate(zip(best, worst), 1)]
        L.append("")
    L += ["## 10. Lượt lỗi và job đã chạy lại", ""]
    if r["errors"]:
        L += ["Lỗi do mã giải nên không chạy lại, tính theo luật.", "", "| File | Mã | Trạng thái | Job | Lỗi |", "|---|---|---|---:|---|",
              *(f"| {f} | {c} | {s} | {rows[f, c]['job']} | {error_text(rows[f, c]).replace('|', '/') or '-'} |" for f, c, s in r["errors"]), ""]
    else:
        L += ["Lượt lỗi do mã giải: không có.", ""]
    odd = [k for k, x in sorted(rows.items()) if not failed(x) and any(x["native_exit"].values())]
    L += [f"Lượt mà bộ kiểm của HPFN gốc không đồng ý với bộ kiểm của lượt đo: {', '.join('/'.join(k) for k in odd) or 'không có'}.", ""]
    again = [j for j in jobs if j["attempt"] > 1]
    if again:
        L += ["| Job đã chạy lại | File | Lần chạy được dùng |", "|---:|---|---:|",
              *(f"| {j['job']} | {j['files'].replace(',', ', ')} | {j['attempt']} |" for j in again)]
    else:
        L += [f"Job đã chạy lại: không có (tổng {len(jobs)} job)."]
    return "\n".join(L) + "\n"


def report(folder, out):
    plan, rows, metas, jobs = load(folder)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    r = study({f["id"]: f["group"] for f in plan["files"]}, rows)
    write_tables(out, plan, r)
    check_tables(out, r)
    conf = config(plan, metas, jobs)
    conf["rust"]["libraries"] = sorted(conf["rust"]["libraries"])
    write_json(out / "config.json", conf)
    text = summary(r, jobs)
    if plan["protocol"] != "hpfn-full1000-4cpu":
        text = "**CHỈ ĐỂ THỬ: đây không phải lượt 1000 file, đừng đọc như kết quả.**\n\n" + text
    write_atomic(out / "summary.md", text)
    print(f"Wrote {len(rows)} runs of {len(r['files'])} files from {len(jobs)} jobs to {out}")


# ---------------------------------------------------------------- self-test

def selftest():
    import copy
    import json
    import shutil
    import tempfile
    names = [f"{i:06}" for i in range(60)]
    group = {f: ("dev", "study28", "final100")[i % 3] if i < 30 else "new" for i, f in enumerate(names)}

    def table(sets, used=None):  # a 9 m² sheet with sets of 1 m²; `used` replaces the sets on files used before
        def row(f, c, n):
            return dict(file=f, code=c, status="ok", n=n, wa_mm2=(9 - n) * 1e6, sheet_mm2=9e6, wall_ms=1000, host_id="h", exit_code=0,
                        errors=[], native_exit={}, stats=dict(n_hpfn=n) if c in CAD else None, job=1, attempt=1, cpu="x")
        return {(f, c): row(f, c, n) for f in names for c, n in zip(CODES, used if used and group[f] != "new" else sets)}
    jobs = [dict(job=1, attempt=1, files="000000", image="i")]
    r = study(group, table((4, 6, 6, 7, 5)))
    need([sum(r["gain"][c]) for c in CODES] == [-60, 60, 60, 120, 0], "gains")
    need(r["accepted"] == ["HE", "PE"] and r["base"] == "PE", "PE beats HE by more than 1%")
    text = summary(r, jobs)
    need("| HE | 360 | 180,000 | +25,00% | 66,67% | +60,000 |" in text and "| 60 / 0 / 0 |" in text and "PZ kém hơn HE" in text, "text")
    r = study(group, table((5, 5, 6, 6, 5)))
    need(r["base"] == "HE" and "chưa phân biệt được" in summary(r, jobs), "HE stays without a difference")
    r = study(group, table((5, 5, 5, 5, 5), used=(5, 5, 7, 7, 7)))
    need(max(r["p_all"].values()) <= ALPHA and not r["accepted"] and r["base"] == "HPFN gốc", "a gain only on used files does not count")

    rows = table((5, 5, 6, 5, 5))
    rows[names[0], "H0"].update(status="crash", n=0, wa_mm2=9e6, exit_code=101)  # the reference is HR alone
    rows[names[1], "PE"].update(status="timeout", n=0, wa_mm2=9e6, stats=None)  # 0 sets, still complete data
    rows[names[2], "H0"].update(status="invalid", n=0, wa_mm2=9e6, errors=["a | b"])
    rows[names[2], "HR"].update(status="invalid", n=0, wa_mm2=9e6)  # the file is dropped
    r = study(group, rows)
    text = summary(r, [dict(jobs[0], attempt=2)])
    need(r["dropped"] == [names[2]] and sum(r["gain"]["PE"]) == -5 and len(r["errors"]) == 4, "failed runs")
    need("| 000000 | H0 | crash | 1 | exit code 101 |" in text and "| 1 | 000000 | 2 |" in text and "a / b" in text, "failed runs and repeated jobs in the text")

    yes, no = {"PE>HE": 0.01, "PZ>HE": 0.01}, {"PE>HE": 0.2, "PZ>HE": 0.2}
    waste = {"HE": 100, "PE": 99, "PZ": 98}
    need(choose(["HE", "PE", "PZ"], yes, waste) == "PZ" and choose(["HE", "PE"], yes, waste) == "PE", "better than HE")
    need(choose(["HE", "PE"], yes, dict(waste, PE=99.01)) == "HE", "less than 1% better is not enough")
    need(choose(["HE"], yes, waste) == "HE" and choose(["HE", "PE", "PZ"], no, waste) == "HE", "accepted and p are both needed")
    need(choose(["PE", "PZ"], no, waste) == "PZ", "HE not accepted")

    # The package from run folders, and every way they can be incomplete.
    base = dict(plan_sha256="p", lab_sha256="l", host_id="h", python="3", host=dict(cpu="x", system="s"),
                exes=dict(ref=dict(sha256="a"), new=dict(sha256="b")), inputs={f: dict(sha256="i") for f in names})
    base["plan"] = read_json(Path(__file__).with_name("plan_full1000_smoke_4cpu.json"))
    base["plan"]["files"] = [dict(id=f, group=group[f]) for f in names]
    exes = {c["id"]: base["exes"][c["exe"]]["sha256"] for c in base["plan"]["codes"]}

    def folders(root, change=None):
        rows = table((5, 5, 6, 6, 5))
        for k in range(30):
            d, two = Path(root) / f"runs-{k}", names[2 * k:2 * k + 2]
            write(d / "meta.json", base)
            write(d / "job.json", dict(job=k + 1, attempt=1, files=",".join(two), image="i"))
            for f in two:
                for c in CODES:
                    x = {k: v for k, v in rows[f, c].items() if k not in ("job", "attempt", "cpu")}
                    write(d / "runs" / f / c / "row.json", dict(x, plan_sha256="p", exe_sha256=exes[c], input_sha256="i"))
        if change:
            change(Path(root))

    def write(path, x):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(x), encoding="utf-8")

    def copied(root):
        write(root / "runs-1/runs/000000/H0/row.json", read_json(root / "runs-0/runs/000000/H0/row.json"))

    def edit(name, **new):
        return lambda root: write(root / name, dict(copy.deepcopy(read_json(root / name)), **new))

    def cut(root):
        for p in (root / "runs-3").rglob("*.json"):
            p.unlink()

    os.environ.update(GITHUB_SHA="c", REF="t", REF_SHA="s")
    with tempfile.TemporaryDirectory() as t:
        folders(f"{t}/good")
        report(f"{t}/good", f"{t}/out")
        need(sorted(p.name for p in Path(f"{t}/out").iterdir()) == ["config.json", "files.csv", "runs.csv", "summary.md"], "package")
        need(len(Path(f"{t}/out/runs.csv").read_text(encoding="utf-8").splitlines()) == 301, "runs.csv")
        row = "runs-0/runs/000000/H0/row.json"
        cases = {"000000/H0 is missing": lambda root: shutil.rmtree((root / row).parent),
                 "000000/H0 was started but not finished": lambda root: (root / row).unlink(),
                 "000000/H0 appears 2 times": copied,
                 "000099/H0 is not in the plan": lambda root: write(root / "runs-0/runs/000099/H0/row.json", read_json(root / row)),
                 "runs-0: 000000/H0 holds 000001/H0": edit(row, file="000001"),
                 "runs-0: 000000/H0 does not belong": edit(row, host_id="other"),
                 "job 1 appears 2 times": edit("runs-5/job.json", job=1),
                 "different new programs": edit("runs-5/meta.json", exes=dict(ref=dict(sha256="a"), new=dict(sha256="z"))),
                 "runs-3": cut}
        for i, (want, change) in enumerate(cases.items()):
            folders(f"{t}/{i}", change)
            try:
                report(f"{t}/{i}", f"{t}/out{i}")
            except (LabError, OSError) as e:
                need(want in str(e), f"wanted '{want}', got: {e}")
                need(not Path(f"{t}/out{i}").exists(), "an incomplete run wrote a report")
            else:
                raise LabError(f"accepted: {want}")
    print("Self-test passed.")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if sys.argv[1:] == ["selftest"]:
            selftest()
        elif len(sys.argv) == 3:
            report(sys.argv[1], sys.argv[2])
        else:
            print(__doc__)
            return 2
        return 0
    except (LabError, OSError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
