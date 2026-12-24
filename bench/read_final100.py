#!/usr/bin/env python3
"""Reads the 100-file run by the rule in docs/luat_doc_100_file.md and prints its conclusions.

    python read_final100.py FOLDER      FOLDER holds the opened runs-* folders (crypt.sh open)
    python read_final100.py selftest

Standard library only. The test and the row format come from hpfn_lab.py.
"""
import random
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from hpfn_lab import LabError, fmt, load_rows, max_t, need, read_json  # noqa: E402

CODES = ["H0", "HR", "HE", "PE", "PZ"]
ALPHA, SEED = 0.05, 50


def failed(row):
    return row["status"] not in ("ok", "empty")


def choose(p_main, p, waste, pe_bad):
    """The branch of the rule and the base for the next round. pe_bad lists the files where PE failed or lost sets."""
    passed = [c for c in ("PE", "PZ") if p[c] <= ALPHA]
    if passed:
        return 1, min(passed, key=waste.get)
    if p_main <= ALPHA:
        return 2, "HE" if pe_bad else "PE"
    return 3, "PA"


def judge(files, rows):
    lack = [f"{f}/{c}" for f in files for c in CODES if (f, c) not in rows]
    need(not lack, f"{len(lack)} runs are missing, no conclusion: {', '.join(lack[:10])}")
    mixed = [f for f in files if len({rows[f, c]["host_id"] for c in CODES}) > 1]
    need(not mixed, f"files measured on more than one machine: {', '.join(mixed)}")
    both = [f for f in files if failed(rows[f, "H0"]) and failed(rows[f, "HR"])]
    kept = [f for f in files if f not in both]
    need(kept, "H0 and HR failed on every file")
    # hpfn_lab counts a failed run as 0 sets, so its waste is the whole sheet.
    wa = {c: [rows[f, c]["wa_mm2"] / 1e6 for f in kept] for c in CODES}
    base = []
    for i, f in enumerate(kept):
        refs = [wa[c][i] for c in ("H0", "HR") if not failed(rows[f, c])]
        base.append(sum(refs) / len(refs))
    gain = {c: [b - x for b, x in zip(base, wa[c])] for c in ("HE", "PE", "PZ")}
    second = {"PE": gain["PE"], "PE-HE": [x - y for x, y in zip(wa["HE"], wa["PE"])], "PZ": gain["PZ"]}
    p = max_t(second, random.Random(SEED))
    cad = {f: rows[f, "PE"]["n"] - rows[f, "PE"]["stats"]["n_hpfn"] for f in kept if not failed(rows[f, "PE"])}
    waste = {c: sum(wa[c]) for c in ("HE", "PE", "PZ")}
    p_main = max_t({"HE": gain["HE"]}, random.Random(SEED))["HE"]
    pe_bad = [f for f in files if failed(rows[f, "PE"]) or rows[f, "PE"]["n"] < rows[f, "PE"]["stats"]["n_hpfn"]]
    return dict(files=files, kept=kept, dropped=both, main=gain["HE"], second=second, waste=waste, cad=cad,
                p_main=p_main, p=p, pe_bad=pe_bad, base=choose(p_main, p, waste, pe_bad),
                errors=[(f, c, rows[f, c]["status"]) for f in files for c in CODES if failed(rows[f, c])])


def render(r):
    def line(name, gain, p):
        return f"| {name} | {fmt(sum(gain), 3, True)} | {fmt(p, 4)} | {'đạt' if p <= ALPHA else 'không đạt'} |"
    head = ["| Phép so | Lợi (m²) | p một phía | p ≤ 0,05 |", "|---|---:|---:|---|"]
    names = {"PE": "PE so với mốc", "PE-HE": "PE so với HE", "PZ": "PZ so với mốc"}
    up = [f for f, x in r["cad"].items() if x > 0]
    branch, base = r["base"]
    why = {(1, base): "PE hoặc PZ đạt so với mốc. Tổng vải thừa: " + ", ".join(f"{c} {fmt(r['waste'][c])} m²" for c in ("PE", "PZ")) + ".",
           (2, "PE"): "chỉ HE đạt, và PE = HE + CAD trong giờ thừa. **Không** có nghĩa là PE đã được xác nhận tốt hơn mốc.",
           (2, "HE"): f"chỉ HE đạt, nhưng PE lỗi hoặc mất bộ so với n_hpfn ở file: {', '.join(r['pe_bad'])}.",
           (3, "PA"): "cả HE, PE, PZ đều không đạt."}[branch, base]
    L = ["# Kết luận theo docs/luat_doc_100_file.md", "",
         f"- Số file: {len(r['files'])}, dùng {len(r['kept'])}.",
         f"- File bị loại vì cả H0 và HR lỗi: {', '.join(r['dropped']) or 'không có'}.",
         f"- Lượt lỗi: {', '.join(f'{f} {c} ({s})' for f, c, s in r['errors']) or 'không có'}.", "",
         "## Câu hỏi chính", "", *head, line("HE so với mốc", r["main"], r["p_main"]), "",
         "**Xác nhận HE tốt hơn HPFN gốc.**" if r["p_main"] <= ALPHA else
         "**Chưa xác nhận được HE tốt hơn HPFN gốc.** Không có nghĩa là HE kém hơn.", "",
         "## Câu hỏi phụ (hiệu chỉnh cùng nhau)", "", *head,
         *(line(names[k], r["second"][k], r["p"][k]) for k in names), ""]
    if r["p"]["PE-HE"] > ALPHA:
        L += ["PE so với HE không đạt **không** có nghĩa là phần CAD vô ích: đó là hai lần chạy riêng nên khó phát hiện khác biệt.", ""]
    L += ["## Đóng góp của CAD trong lượt PE", "",
          f"CAD thêm {sum(r['cad'].values())} bộ, tăng ở {len(up)}/{len(r['cad'])} file: {', '.join(up) or 'không có'}.", "",
          "## Nền cho đợt sau", "",
          f"**{base}** (nhánh {branch}): {why}", "",
          "Nền này vẫn phải nghiệm thu lại một lần trên 100 file khác chưa dùng."]
    return "\n".join(L)


def selftest():
    files = [f"{i:06}" for i in range(20)]

    def row(c, n, status="ok", n_hpfn=6):  # a 9 m² sheet with sets of 1 m²
        return dict(status=status, n=n, wa_mm2=(9 - n) * 1e6, host_id="x", stats=dict(n_hpfn=n_hpfn) if c == "PE" else None)

    def table(*sets, n_hpfn=6):
        return {(f, c): row(c, n, n_hpfn=n_hpfn) for f in files for c, n in zip(CODES, sets)}
    rows = table(5, 5, 6, 7, 5)
    clean = judge(files, rows)
    need(clean["main"] == [1] * 20 and clean["second"] == {"PE": [2] * 20, "PE-HE": [1] * 20, "PZ": [0] * 20}, "plain gains")
    need(clean["p_main"] < 0.001 and clean["p"]["PE"] < 0.001 and clean["p"]["PZ"] > ALPHA and clean["base"] == (1, "PE"), "plain verdicts")
    need(sum(clean["cad"].values()) == 20 and not clean["errors"] and not clean["dropped"], "plain CAD part")

    rows[files[0], "H0"] = row("H0", 0, "crash")  # the reference is HR alone
    rows[files[1], "HR"] = row("HR", 0, "timeout")  # the reference is H0 alone
    rows[files[2], "H0"] = rows[files[2], "HR"] = row("H0", 0, "invalid")  # the file is dropped
    rows[files[3], "PE"] = dict(row("PE", 0, "crash"), stats=None)  # 0 sets, no CAD part
    rows[files[4], "H0"] = row("H0", 0, "empty")  # valid with 0 sets, so it stays in the mean
    r = judge(files, rows)
    need(r["dropped"] == [files[2]] and len(r["kept"]) == 19 and len(r["errors"]) == 5, "failed runs")
    need(r["main"] == [1, 1, 1, 3.5] + [1] * 15, "reference with a failed H0 or HR")
    need(r["second"]["PE"] == [2, 2, -5, 4.5] + [2] * 15 and r["second"]["PE-HE"] == [1, 1, -6] + [1] * 16, "failed PE")
    need(len(r["cad"]) == 18 and sum(r["cad"].values()) == 18, "CAD part without the failed run")
    text = render(r)
    need(f"loại vì cả H0 và HR lỗi: {files[2]}." in text and f"{files[0]} H0 (crash)" in text, "failed runs in the text")

    need(choose(0.9, {"PE": 0.05, "PZ": 0.01}, {"PE": 9, "PZ": 8}, []) == (1, "PZ"), "both pass")
    need(choose(0.9, {"PE": 0.05, "PZ": 0.051}, {"PE": 9, "PZ": 8}, []) == (1, "PE"), "one passes")
    # Only HE passes: PE is the base, unless one of its runs failed or lost sets, even on a dropped file.
    only_he = table(5, 5, 6, 5, 5, n_hpfn=5)
    r = judge(files, only_he)
    need(r["base"] == (2, "PE") and "**PE** (nhánh 2)" in render(r) and "**Không** có nghĩa là PE đã" in render(r), "only HE passes")
    f = files[0]
    crash, lost = dict(row("PE", 0, "crash"), stats=None), row("PE", 5, n_hpfn=6)
    gone = {(f, c): row(c, 0, "crash") for c in ("H0", "HR")}
    for change in ({(f, "PE"): crash}, {(f, "PE"): lost}, {**gone, (f, "PE"): crash}):
        r = judge(files, {**only_he, **change})
        need(r["base"] == (2, "HE") and f"ở file: {f}." in render(r), "only HE passes and PE is not sound")
    r = judge(files, table(5, 5, 5, 5, 5, n_hpfn=5))
    need(r["base"] == (3, "PA") and "**PA** (nhánh 3)" in render(r), "none passes")
    del rows[files[5], "PZ"]
    try:
        judge(files, rows)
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
        if plan["protocol"] != "hpfn-final100-4cpu":
            print("**CHỈ ĐỂ THỬ SCRIPT: đây không phải lượt 100 file.**\n")
        print(render(judge([f["id"] for f in plan["files"]], load_rows(runs))))
        return 0
    except (LabError, OSError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
