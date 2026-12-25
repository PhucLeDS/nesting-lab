#!/usr/bin/env python3
"""Đọc kết quả đợt 3 theo đúng luật ở mục 6 của Dot_3_VI.md.

    python bench/doc_dot3.py chon THU_MUC               100 file đã dùng: xếp hạng và chọn mã
    python bench/doc_dot3.py nghiemthu THU_MUC --ma GT  1.000 file: mã đã chọn có hơn HE không
    python bench/doc_dot3.py dela THU_MUC MO_TA.csv     24 đề lạ: liệt kê lỗi
    python bench/doc_dot3.py selftest

THU_MUC chứa các thư mục runs-* đã mở bằng crypt.sh open. Chỉ dùng thư viện chuẩn.
"""
import csv
import random
import statistics as st
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from hpfn_lab import LabError, load_rows, max_t, need, read_json  # noqa: E402

BASE, FIXED, OLD = "HE", ("H0", "HR", "HE"), ("H0", "HR", "HE", "PE")
MIN_SETS, MAX_WALL_S, ALPHA, SEED = 4, 115.0, 0.05, 50
HERE = Path(__file__).resolve().parent


def bad(row):
    return row["status"] not in ("ok", "empty")


def wa(row):
    return row["wa_mm2"] / 1e6


def whole(files, codes, rows):
    lack = [f"{f}/{c}" for f in files for c in codes if (f, c) not in rows]
    need(not lack, f"thieu {len(lack)} luot, chua ket luan: {', '.join(lack[:10])}")
    mixed = [f for f in files if len({rows[f, c]["host_id"] for c in codes}) > 1]
    need(not mixed, f"file do tren nhieu may: {', '.join(mixed)}")


def reference():
    """Sets per file that BOLT published and that the original HPFN reached on an i9-12900K with 16 threads."""
    with open(HERE / "tham_khao.csv", encoding="utf-8-sig") as f:
        return {r["file"]: (int(r["n_bolt"]), int(r["n_hpfn_goc_i9"])) for r in csv.DictReader(f)}


def table(files, codes, rows, ref):
    L = ["| Mã | Số bộ | Vải thừa (m²) | Lợi so HE (m²) | Hơn/kém HE (file) | Bộ thêm trong giờ thừa | Lỗi | Giây giữa (dài nhất) |",
         "|---|---:|---:|---:|---|---:|---:|---|"]
    stats = {}
    for c in codes:
        rs = [rows[f, c] for f in files]
        gain = [wa(rows[f, BASE]) - wa(rows[f, c]) for f in files]
        d = [rows[f, c]["n"] - rows[f, BASE]["n"] for f in files]
        walls = [r["wall_ms"] / 1000 for r in rs]
        stats[c] = dict(n=sum(r["n"] for r in rs), waste=sum(map(wa, rs)), gain=gain, bad=sum(map(bad, rs)), slow=max(walls))
        # n_hpfn is the count when the plain solver ended. It is 0 for codes without spare time.
        late = [r["n"] - r["stats"]["n_hpfn"] for r in rs if not bad(r) and (r.get("stats") or {}).get("n_hpfn")]
        L.append(f"| {c} | {stats[c]['n']} | {stats[c]['waste']:.3f} | {sum(gain):+.3f} | "
                 f"{sum(x > 0 for x in d)}/{sum(x < 0 for x in d)} | {sum(late) if late else '-'} | {stats[c]['bad']} | "
                 f"{st.median(walls):.0f} ({max(walls):.0f}) |")
    if all(f in ref for f in files):
        names = ("BOLT công bố", "HPFN gốc trên máy i9 16 luồng")
        L += ["", f"Tham khảo trên đúng {len(files)} file này, đo ở máy khác: "
              + "; ".join(f"{name} {sum(ref[f][i] for f in files)} bộ" for i, name in enumerate(names)) + "."]
    return L, stats


def choose(files, codes, rows, ref):
    whole(files, codes, rows)
    L, s = table(files, codes, rows, ref)
    ok = [c for c in codes if c not in OLD and not s[c]["bad"] and s[c]["slow"] <= MAX_WALL_S]
    out = [c for c in codes if c not in OLD and c not in ok]
    best = min(ok, key=lambda c: s[c]["waste"], default=None)
    pick = best if best and s[best]["n"] - s[BASE]["n"] >= MIN_SETS else BASE
    L = ["# Chọn mã đợt 3", "", *L, ""]
    if out:
        L += [f"Loại vì có lượt lỗi hoặc quá {MAX_WALL_S:.0f} giây: {', '.join(out)}.", ""]
    L += [f"**Chọn: {pick}**" + ("" if pick != BASE else f" (không mã nào hơn HE từ {MIN_SETS} bộ trở lên)"), "",
          "Đây mới là bước chọn. 100 file này đã dùng nhiều lần nên con số của mã đứng đầu thường cao hơn thực lực."]
    return pick, "\n".join(L)


def accept(files, code, rows, ref, group):
    """group maps every file to its group in the plan. Files of the group "new" never chose a code."""
    codes = [*FIXED, code] if code not in FIXED else list(FIXED)
    whole(files, codes, rows)
    L, s = table(files, codes, rows, ref)
    gain = s[code]["gain"]
    fresh = [i for i, f in enumerate(files) if group[f] == "new"]
    need(fresh, "khong co file nao thuoc nhom new")
    p_all = max_t({code: gain}, random.Random(SEED))[code]
    p_new = max_t({code: [gain[i] for i in fresh]}, random.Random(SEED))[code]
    passed = max(p_all, p_new) <= ALPHA and not s[code]["bad"]
    sets = {c: sum(rows[files[i], c]["n"] for i in fresh) for c in ("HE", code)}
    L = [f"# Nghiệm thu {code} trên {len(files)} file", "", *L, "",
         f"Riêng {len(fresh)} file chưa dùng để chỉnh hay chọn mã: HE {sets['HE']} bộ, {code} {sets[code]} bộ.", "",
         f"Câu hỏi chính, {code} có ít vải thừa hơn HE không: lợi {sum(gain):+.3f} m², p một phía {p_all:.4f} trên cả {len(files)} file "
         f"và {p_new:.4f} trên {len(fresh)} file chưa dùng.", "",
         f"**Xác nhận {code} tốt hơn HE. Dùng {code}.**" if passed else
         f"**Chưa xác nhận được {code} tốt hơn HE. Giữ HE.** Không có nghĩa là {code} kém hơn."]
    if s[code]["bad"]:
        L += ["", f"{code} có {s[code]['bad']} lượt lỗi, nên không được chọn dù p là bao nhiêu."]
    return passed, "\n".join(L)


def odd(files, codes, rows, about):
    L = ["# Đề lạ", "", "| Đề | Tên | Bộ mẫu | " + " | ".join(codes) + " | Ghi chú |", "|---|---|---:|" + "---:|" * len(codes) + "---|"]
    faults = []
    for f in files:
        info, cells, notes = about[f], [], []
        for c in codes:
            r = rows.get((f, c))
            if r is None:
                cells.append("-")
                continue
            cells.append(str(r["n"]))
            if bad(r):
                cells[-1] = r["status"]
                notes.append(f"{c} LỖI")
                faults.append(f"{f}/{c}: {r['status']}")
            elif r["n"] < int(info["so_bo_mau"]):
                notes.append(f"{c} dưới mẫu")
        L.append(f"| {f} | {info['ten']} | {info['so_bo_mau']} | " + " | ".join(cells) + f" | {', '.join(notes)} |")
    L += ["", f"**Lượt lỗi: {len(faults)}.** " + ("; ".join(faults) if faults else "Không có.")]
    return faults, "\n".join(L)


def opened(folder):
    runs = [p.parent for p in sorted(Path(folder).glob("runs-*/meta.json"))]
    need(runs, "khong thay thu muc runs-* da mo")
    plans = {m["plan_sha256"]: m["plan"] for m in (read_json(x / "meta.json") for x in runs)}
    need(len(plans) == 1, "cac thu muc dung plan khac nhau")
    plan, rows = next(iter(plans.values())), load_rows(runs)
    have = {c for _, c in rows}
    return plan, [f["id"] for f in plan["files"]], [c["id"] for c in plan["codes"] if c["id"] in have], rows


def selftest():
    files = [f"{i:06}" for i in range(40)]

    def row(n, status="ok", wall=60e3):
        return dict(status=status, n=n, wa_mm2=(9 - n) * 1e6, host_id="x", wall_ms=wall, stats=dict(n_hpfn=0))
    rows = {(f, c): row(n) for f in files for c, n in zip(("H0", "HR", "HE", "G4", "G6"), (4, 4, 5, 5, 5))}
    codes = ["H0", "HR", "HE", "G4", "G6"]
    need(choose(files, codes, rows, {})[0] == "HE", "no gain keeps HE")
    for f in files[:9]:
        rows[f, "G6"] = row(6)
    for f in files[:3]:
        rows[f, "G4"] = row(6)
    need(choose(files, codes, rows, {})[0] == "G6", "best code")
    new = dict.fromkeys(files, "new")
    passed, text = accept(files, "G6", rows, dict.fromkeys(files, (5, 6)), new)
    need(passed and "BOLT công bố 200 bộ; HPFN gốc trên máy i9 16 luồng 240 bộ" in text, "clear gain passes")
    need(not accept(files, "G4", rows, {}, new)[0], "3 files of 40 are not enough")
    seen = {f: "study28" if i < 9 else "new" for i, f in enumerate(files)}
    need(not accept(files, "G6", rows, {}, seen)[0], "a gain on used files alone is not enough")
    late = {**rows, **{(f, "G6"): dict(rows[f, "G6"], stats=dict(n_hpfn=5)) for f in files}}
    need("| 9/0 | 9 | 0 |" in table(files, codes, late, {})[0][-1], "sets won in spare time")
    rows[files[20], "G6"] = row(0, "invalid")
    need(choose(files, codes, rows, {})[0] == "HE" and not accept(files, "G6", rows, {}, new)[0], "a faulty run is never picked")
    rows[files[20], "G6"] = row(5, wall=118e3)
    need("Loại" in choose(files, codes, rows, {})[1], "too slow")
    about = {f: dict(ten="x", so_bo_mau="5") for f in files}
    faults, text = odd(files, codes, {**rows, (files[0], "G4"): row(0, "crash")}, about)
    need(faults == [f"{files[0]}/G4: crash"] and "H0 dưới mẫu" in text, "odd inputs")
    del rows[files[3], "HE"]
    try:
        choose(files, codes, rows, {})
    except LabError:
        print("doc_dot3.py: tu kiem tra dat")
        return
    raise LabError("a missing run was accepted")


def main(a):
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if a == ["selftest"]:
            selftest()
        elif len(a) >= 2 and a[0] == "chon":
            _, files, codes, rows = opened(a[1])
            print(choose(files, codes, rows, reference())[1])
        elif len(a) == 4 and a[0] == "nghiemthu" and a[2] == "--ma":
            plan, files, codes, rows = opened(a[1])
            need(a[3] in codes, f"khong co ma {a[3]}")
            if plan["protocol"] != "hpfn-dot3-nghiem-thu":
                print("**CHỈ ĐỂ THỬ SCRIPT: đây không phải lượt nghiệm thu.**\n")
            group = {f["id"]: f.get("group", "new") for f in plan["files"]}
            print(accept(files, a[3], rows, reference(), group)[1])
        elif len(a) == 3 and a[0] == "dela":
            _, files, codes, rows = opened(a[1])
            with open(a[2], encoding="utf-8-sig") as f:
                about = {r["id"]: r for r in csv.DictReader(f)}
            print(odd(files, codes, rows, about)[1])
        else:
            print(__doc__)
            return 2
        return 0
    except (LabError, OSError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
