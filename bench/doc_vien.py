#!/usr/bin/env python3
"""Đọc dòng "hpfn-debug" trong stderr.txt để kiểm các nhận xét về viên, nhân đôi, dừng sớm và nén,
và phần "period" trong stats để xem khối tuần hoàn.

    python bench/doc_vien.py THU_MUC_CHUA_CAC_runs_DA_MO [--out FILE.md]
    python bench/doc_vien.py selftest

Chỉ dùng thư viện chuẩn. Độ dày viên = diện tích các bộ / (1500 x (chiều dài viên + 1,01)).
Độ dày khi lát = diện tích một bộ / (1500 x bước lát mỗi bộ), tính trên viên lát khít nhất.
Độ dày khối tuần hoàn = diện tích hai bộ / (1500 x chu kỳ), so thẳng được với độ dày khi lát.
"""
import json
import re
import statistics as st
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

GROUPS = [(1, 14), (15, 18), (19, 25), (26, 32), (33, 40)]
NEED_MM = [0, 15, 30, 45, 60, 75, 90, 125]
SIZES = range(1, 7)
ORDER = "H0 HR HE PE G6 P6 P8 PT GT KT".split()
PAIR = re.compile(r"(\w+)=(\S+)")


def parse(text):
    """One run: pieces per set, tiles, doubled tiles, pitches and squeeze attempts."""
    run = dict(items=None, cells=[], doubles=[], pitch={}, squeezes=[], skips=[])
    for line in text.splitlines():
        if not line.startswith("hpfn-debug: "):
            continue
        body = line[len("hpfn-debug: "):]
        v = dict(PAIR.findall(body))
        if body.startswith("tile unit"):
            run["items"] = int(v["items"])
        elif body.startswith("cell "):
            run["cells"].append(dict(k=int(v["k"]), seed=int(v["seed"]), width=float(v["width"]),
                                     late=float(v["last_improve"]) / max(float(v["elapsed"]), 1e-9)))
        elif body.startswith("double ") and v.get("best") != "none":
            run["doubles"].append(dict(warm=float(v["warm"]), best=float(v["best"]), ok=v["accepted"] == "true"))
        elif body.startswith("variant "):
            run["pitch"][int(body.split()[1])] = (int(v["k"]), float(v["self_pitch"]))
        elif body.startswith("squeeze skip"):
            run["skips"].append(v["reason"])
        elif body.startswith("squeeze round") and "target" in v:
            run["squeezes"].append(dict(need=float(v["need"]), won=False, secs=None))
        elif body.startswith("squeeze round") and v.get("accepted") == "true" and run["squeezes"]:
            run["squeezes"][-1].update(won=True, secs=float(v["secs"]))
    return run


def tiled(run, area):
    """Density in percent of the best tiling step: cold tiles alone, then with the doubled ones."""
    step = run["pitch"]
    cold, own = len({c["k"] for c in run["cells"]}), len(step) // 2  # the second half holds the turned copies
    if not cold or own < cold:
        return None
    dens = [100 * step[i][0] * area / (1500 * step[i][1]) for i in range(own)]
    return max(dens[:cold]), max(dens)


def load(root):
    runs = {}
    for p in sorted(Path(root).rglob("row.json")):
        if ".interrupted" in p.parent.name:
            continue
        row, err = json.loads(p.read_text(encoding="utf-8")), p.with_name("stderr.txt")
        run = parse(err.read_text(encoding="utf-8", errors="replace")) if err.is_file() else parse("")
        area = row["set_area_mm2"]
        for c in run["cells"]:
            c["dens"] = 100 * c["k"] * area / (1500 * (c["width"] + 1.01))
        run["tiled"] = tiled(run, area)
        run["stats"], run["n"] = row.get("stats") or {}, row.get("n", 0)
        runs[row["file"], row["code"]] = run
    return runs


def mean(v):
    return f"{st.fmean(v):.2f}" if v else "-"


def render(runs):
    codes = sorted({c for _, c in runs}, key=lambda c: (ORDER.index(c) if c in ORDER else len(ORDER), c))
    of = {c: [r for (_, code), r in runs.items() if code == c] for c in codes}
    L = ["# Viên, nhân đôi, dừng sớm và nén của từng mã", ""]
    empty = [f"{f}/{c}" for (f, c), r in runs.items() if not r["cells"] and not r["stats"].get("period")]
    if empty:
        L += [f"Không có dòng viên: {len(empty)} lượt, ví dụ {', '.join(empty[:5])}", ""]

    L += ["## 1. Tổng hợp", "",
          "| Mã | Độ dày khi lát, chưa nhân đôi | Nhân đôi thêm (điểm %) | Dừng sớm, không nén lần nào | Có nén | Nén thêm được bộ | Giây tới lúc nén xong: giữa / 95% |",
          "|---|---:|---:|---:|---:|---:|---|"]
    for c in codes:
        t = [r["tiled"] for r in of[c] if r["tiled"]]
        tried = [r for r in of[c] if any(q["need"] > 0 for q in r["squeezes"])]
        won = sorted(q["secs"] for r in tried for q in r["squeezes"] if q["won"] and q["secs"] is not None)
        time = f"{st.median(won):.1f} / {won[min(len(won) - 1, int(0.95 * len(won)))]:.1f}" if won else "-"
        L.append(f"| {c} | {mean([a for a, _ in t])} | {mean([b - a for a, b in t])} | {len(of[c]) - len(tried)}/{len(of[c])} | "
                 f"{len(tried)} | {sum(any(q['won'] for q in r['squeezes']) for r in tried)} | {time} |")

    L += ["", "## 2. Độ dày viên theo cỡ (%)", "",
          "Cột k là số bộ trong viên. Cột thắng: số file mà cỡ đó dày nhất, từ k=1 tới k=6.", "",
          "| Mã | Mảnh/bộ | File | " + " | ".join(f"k={k}" for k in SIZES) + " | Dày nhất | Thắng | Cải thiện cuối ở % giờ |",
          "|---|---|---:|" + "---:|" * (len(SIZES) + 1) + "---|---:|"]
    for c in codes:
        for a, b in GROUPS:
            rs = [r for r in of[c] if r["cells"] and r["items"] and a <= r["items"] <= b]
            if not rs:
                continue
            best, wins, per = [], [0] * len(SIZES), defaultdict(list)
            for r in rs:
                top = {}
                for x in r["cells"]:
                    top[x["k"]] = max(top.get(x["k"], 0), x["dens"])
                for k, d in top.items():
                    per[k].append(d)
                k = max(top, key=top.get)
                best.append(top[k])
                if k in SIZES:
                    wins[k - 1] += 1
            late = [100 * x["late"] for r in rs for x in r["cells"]]
            L.append(f"| {c} | {a}-{b} | {len(rs)} | " + " | ".join(mean(per[k]) for k in SIZES) +
                     f" | {mean(best)} | {'/'.join(map(str, wins))} | {mean(late)} |")

    L += ["", "## 3. Hạt giống phụ", ""]
    for c in codes:
        gain = []
        for r in of[c]:
            by = defaultdict(list)
            for x in r["cells"]:
                by[x["k"]].append((x["seed"], x["dens"]))
            gain += [max(d for _, d in v) - min(v)[1] for v in by.values() if len(v) > 1]
        if gain:
            L.append(f"- {c}: lấy bản tốt nhất thay vì bản đầu, dày thêm {st.fmean(gain):.2f} điểm % ({len(gain)} viên)")

    L += ["", "## 4. Nén tấm n + 1 bộ theo độ dài vượt", "", "| Mã | " +
          " | ".join(f"{a}-{b} mm" for a, b in zip(NEED_MM, NEED_MM[1:])) + " |", "|---|" + "---|" * (len(NEED_MM) - 1)]
    for c in codes:
        q = [x for r in of[c] for x in r["squeezes"] if x["need"] > 0]
        cells = []
        for a, b in zip(NEED_MM, NEED_MM[1:]):
            z = [x for x in q if a < x["need"] <= b]
            cells.append(f"{sum(x['won'] for x in z)}/{len(z)}" if z else "-")
        L.append(f"| {c} | " + " | ".join(cells) + " |")
    L += ["", "Mỗi ô: số lần nén được / số lần thử."]
    return "\n".join(L + repeating(codes, of)) + "\n"


def repeating(codes, of):
    """The cells, ends and squeezes of the codes that search a repeating cell."""
    L = ["", "## 5. Khối tuần hoàn", "",
         "| Mã | File có khối | Độ dày khối (%) | Thừa ở mỗi đầu tấm (mm) | Bộ của khối, chưa nén | Bộ của HPFN trước đó | Bộ cuối | Nén dải của khối, theo độ vượt: "
         + " / ".join(f"{a}-{b}" for a, b in zip(NEED_MM, NEED_MM[1:])) + " mm |",
         "|---|---:|---:|---:|---:|---:|---:|---|"]
    for c in codes:
        rs = [r for r in of[c] if r["stats"].get("period")]
        if not rs:
            continue
        cells = [max(r["stats"]["period"], key=lambda p: (p["n"], p["density"])) for r in rs]
        q = [a for r in rs for a in r["stats"].get("attempts", []) if a["from"] == "period" and a["excess_mm"] > 0]
        z = [[a["ok"] for a in q if lo < a["excess_mm"] <= hi] for lo, hi in zip(NEED_MM, NEED_MM[1:])]
        before = sum(r["stats"].get("n_hpfn", 0) for r in rs)
        L.append(f"| {c} | {len(rs)}/{len(of[c])} | {mean([100 * p['density'] for p in cells])} | {mean([e for p in cells for e in p['ends_mm']])} | "
                 f"{sum(p['n'] for p in cells)} | {before or '-'} | {sum(r['n'] for r in rs)} | " + " / ".join(f"{sum(x)}/{len(x)}" for x in z) + " |")
    return L if len(L) > 5 else ["", "Không mã nào dùng khối tuần hoàn."]


SAMPLE = """hpfn-debug: tile unit=1 n_max=24 items=30
hpfn-debug: cell j=1 k=1 seed=1 angles=aligned width=290.5 kept=true last_improve=50.1 elapsed=60.02
hpfn-debug: cell j=2 k=2 seed=1 angles=aligned width=560.25 kept=true last_improve=30 elapsed=60
hpfn-debug: cell j=2 k=2 seed=2002 angles=aligned width=555 kept=true last_improve=58 elapsed=60
hpfn-debug: double level=1 k=4 warm=1112 best=1100.5 per_set=275.1 accepted=true last_improve=9 elapsed=10
hpfn-debug: variant 0 k=1 width=290.5 self_pitch=290.0 best_in=285.0
hpfn-debug: variant 1 k=2 width=555.0 self_pitch=550.0 best_in=550.0
hpfn-debug: variant 2 k=4 width=1100.5 self_pitch=1090.0 best_in=1090.0
hpfn-debug: variant 3 k=1 width=290.5 self_pitch=290.0 best_in=285.0
hpfn-debug: variant 4 k=2 width=555.0 self_pitch=550.0 best_in=550.0
hpfn-debug: variant 5 k=4 width=1100.5 self_pitch=1090.0 best_in=1090.0
hpfn-debug: boxed n=21 len=5900.1; pitched n=21 len=5880.0
hpfn-debug: squeeze round=0 target=22 len=6050 need=50 ratio=0.00826 lanes=4
hpfn-debug: squeeze round=0 lane=2 len=6000 reached=true steps_ok=3 steps_failed=0 sweeps=9 secs=4.1 accepted=true n=22
hpfn-debug: squeeze skip target=23 reason=too-long ratio=0.031
"""
CELL = dict(period=[dict(period_mm=460.0, density=0.8, ends_mm=[20.0, 40.0], n=23, from_s=57.0, until_s=91.0),
                    dict(period_mm=450.0, density=0.85, ends_mm=[10.0, 20.0], n=24, from_s=92.0, until_s=99.0)], n_hpfn=23,
            attempts=[{"m": 25, "kind": "squeeze", "from": "period", "excess_mm": 50.0, "ok": True, "secs": 3.0},
                      {"m": 26, "kind": "squeeze", "from": "hpfn", "excess_mm": 20.0, "ok": False, "secs": 3.0}])
EARLY = "\n".join(x for x in SAMPLE.splitlines() if "squeeze round" not in x) + "\n"


def selftest():
    with tempfile.TemporaryDirectory() as d:
        for f, c, text, stats in (("000001", "G6", SAMPLE, None), ("000002", "G6", EARLY, None), ("000001", "PT", SAMPLE, CELL)):
            home = Path(d) / "runs-x" / "runs" / f / c
            home.mkdir(parents=True)
            (home / "row.json").write_text(json.dumps(dict(file=f, code=c, set_area_mm2=350000.0, n=25, stats=stats)), encoding="utf-8")
            (home / "stderr.txt").write_text(text, encoding="utf-8")
        runs = load(d)
        r = runs["000001", "G6"]
        assert r["items"] == 30 and len(r["cells"]) == 3 and r["doubles"][0]["ok"]
        assert r["squeezes"] == [dict(need=50.0, won=True, secs=4.1)] and r["skips"] == ["too-long"]
        assert abs(r["cells"][2]["dens"] - 100 * 2 * 350000 / (1500 * 556.01)) < 1e-9
        cold, both = r["tiled"]
        assert abs(cold - 100 * 350000 / (1500 * 275)) < 1e-9 and abs(both - 100 * 350000 / (1500 * 272.5)) < 1e-9
        text = render(runs)
        assert "| G6 | 84.85 | 0.78 | 1/2 | 1 | 1 | 4.1 / 4.1 |" in text, text
        assert "| G6 | 26-32 | 2 |" in text and "| 0/2/0/0/0/0 |" in text and "dày thêm 0.79 điểm %" in text
        assert "| G6 | - | - | - | 1/1 | - | - | - |" in text
        assert "| PT | 1/1 | 85.00 | 15.00 | 24 | 23 | 25 | 0/0 / 0/0 / 0/0 / 1/1 / 0/0 / 0/0 / 0/0 |" in text, text
    print("doc_vien.py: tu kiem tra dat")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    if sys.argv[1] == "selftest":
        selftest()
    else:
        text = render(load(sys.argv[1]))
        if "--out" in sys.argv:
            Path(sys.argv[sys.argv.index("--out") + 1]).write_text(text, encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
        print(text)
