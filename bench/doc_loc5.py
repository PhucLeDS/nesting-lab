#!/usr/bin/env python3
"""Đọc vòng lọc của đợt 5: khóa D, T, L, N, H nào của bước tìm khối đáng đi tiếp.

    python bench/doc_loc5.py THU_MUC [THU_MUC_2]   kết quả của plan_loc5a_4cpu, plan_loc5b_4cpu hoặc cả hai
    python bench/doc_loc5.py selftest

Mỗi thư mục chứa các thư mục runs-* của một plan, đã mở bằng crypt.sh open. Chỉ dùng thư viện chuẩn.

Thước đo là chiều dài dải m bộ trước khi nén, như doc_dot4.py. m = số bộ chưa nén của KT seed 42 + 1, cùng m cho
mọi mã và cả hai seed của một file. Luật đề xuất viết trước khi có kết quả: "giữ" khi khóa rút ngắn trên 0 và ít
nhất 1 lần sai số chuẩn. Đây là vòng lọc nên luật nới hơn đợt 4.
"""
import itertools
import statistics as st
import sys

sys.dont_write_bytecode = True
from doc_dot3 import bad, opened, wa, whole  # noqa: E402
from doc_dot4 import cell, ends, length, mean_se, panics  # noqa: E402
from hpfn_lab import LabError, need  # noqa: E402
from tao_plan_loc5 import KEYS, SIXTEEN, keys_of  # noqa: E402

BASE, FIRST_SEED = "KT", 42
MORE = ["KT0", "GT", "GV"]
VERSUS = [("KT", "KT0", "PGO"), ("GV", "GT", "khối đầu tiên từ viên 1 bộ"), ("GT", "KT", "có viên trước khối")]
KEEP_SE, MARK_SE = 1.0, 2.0


def apart(size, without, with_):
    """Mean length of some codes less that of others, per file."""
    # Rounded, or codes with equal lengths would differ by the last digit of a float.
    return [round(st.fmean(s[c] for c in without) - st.fmean(s[c] for c in with_), 9) + 0.0 for s in size.values()]


def effect(size, key):
    return apart(size, [c for c in SIXTEEN if key not in keys_of(c)], [c for c in SIXTEEN if key in keys_of(c)])


def double(size, pair):
    """Half of what the first key gains more with the second one than without it."""
    count = {c: sum(k in keys_of(c) for k in pair) for c in SIXTEEN}
    return apart(size, [c for c in SIXTEEN if count[c] == 1], [c for c in SIXTEEN if count[c] != 1])


def read(files, runs):
    """runs: rows of one plan by its seed. Returns the proposal per key and the report."""
    need(files and runs, "khong co ket qua nao")
    codes = [*SIXTEEN, *MORE]
    for rows in runs.values():
        whole(files, codes, rows)
    first = runs.get(FIRST_SEED) or runs[min(runs)]
    found = {(f, c): all(cell(rows[f, c]) for rows in runs.values()) for f in files for c in codes}
    used = [f for f in files if cell(first[f, BASE]) and all(found[f, c] for c in SIXTEEN)]
    need(len(used) > 1, "qua it file co khoi tuan hoan")
    sets = {f: cell(first[f, BASE])["n"] + 1 for f in used}

    def over_seeds(f, c, value):
        return st.fmean(value(cell(rows[f, c])) for rows in runs.values())
    size = {f: {c: over_seeds(f, c, lambda e: length(e, sets[f])) for c in codes if found[f, c]} for f in used}

    seeds = sorted(runs)
    L = ["# Đợt 5: vòng lọc 5 khóa của bước tìm khối", "",
         f"{len(files)} file, {len(codes)} mã, seed {' và '.join(map(str, seeds))}. Mọi mã của một file và một seed chạy trên "
         "cùng một máy. Số dương là ngắn hơn, tức là tốt hơn. Sai số chuẩn tính theo file, sau khi lấy trung bình các seed.", ""]
    if FIRST_SEED not in runs:
        L += [f"Chưa có seed {FIRST_SEED}, nên m lấy theo KT của seed {min(runs)}.", ""]
    if len(used) < len(files):
        L += [f"Bỏ khỏi phần đo chiều dài vì có mã lọc không tìm được khối: {', '.join(f for f in files if f not in used)}.", ""]
    L += ["## Tác dụng của từng khóa", "", "Trung bình 8 mã không có khóa trừ trung bình 8 mã có khóa.", "",
          "| Khóa | Rút ngắn (mm) | Sai số chuẩn | Tỉ lệ | Đề xuất |", "|---|---:|---:|---:|---|"]
    keep = {}
    for k, (name, _) in KEYS.items():
        gain, se = mean_se(effect(size, k))
        keep[k] = gain > 0 and gain >= KEEP_SE * se
        L.append(f"| {k}: {name} | {gain:+.2f} | {se:.2f} | {gain / se if se else 0:+.1f} | {'giữ' if keep[k] else 'loại'} |")

    L += ["", "## Tác dụng kép", "",
          "Số dương: hai khóa bật cùng nhau được nhiều hơn tổng của từng khóa. Số âm: được ít hơn. "
          f"Đánh dấu khi vượt {MARK_SE:.0f} lần sai số chuẩn; riêng may rủi đã làm trung bình 0,5 trong 10 cặp vượt mức này. "
          "Vì chỉ chạy 16 trong 32 tổ hợp, số của một cặp gồm cả tác dụng chung của ba khóa còn lại.", "",
          "| Cặp | Tác dụng kép (mm) | Sai số chuẩn | Tỉ lệ | Đánh dấu |", "|---|---:|---:|---:|---|"]
    marked = []
    for pair in itertools.combinations(KEYS, 2):
        gain, se = mean_se(double(size, pair))
        mark = abs(gain) > MARK_SE * se
        marked += ["".join(pair)] * mark
        L.append(f"| {''.join(pair)} | {gain:+.2f} | {se:.2f} | {gain / se if se else 0:+.1f} | {'◄' if mark else ''} |")

    L += ["", "## So từng đôi mã", "", "| Mã | So với | Khác nhau ở | Ngắn hơn (mm) | Sai số chuẩn | Tỉ lệ | Số file |",
          "|---|---|---|---:|---:|---:|---:|"]
    for new, old, name in VERSUS:
        d = [s[old] - s[new] for s in size.values() if new in s and old in s]
        gain, se = mean_se(d) if len(d) > 1 else (0, 0)
        L.append(f"| {new} | {old} | {name} | {gain:+.2f} | {se:.2f} | {gain / se if se else 0:+.1f} | {len(d)} |")

    L += ["", "## Từng mã", "",
          "| Mã | Chiều dài (mm) | Độ dày khối (%) | Hai đầu (mm) | Số bộ | WA (m²) | Lỗi | Giây giữa (dài nhất) | Số file đo dài |",
          "|---|---:|---:|---:|---:|---:|---:|---|---:|"]
    for c in codes:
        rs = [rows[f, c] for rows in runs.values() for f in files]
        have = [f for f in used if found[f, c]]
        walls = [r["wall_ms"] / 1000 for r in rs]
        cells = ["-"] * 3
        if have:
            cells = [f"{st.fmean(size[f][c] for f in have):.1f}",
                     f"{100 * st.fmean(over_seeds(f, c, lambda e: e['density']) for f in have):.2f}",
                     f"{st.fmean(over_seeds(f, c, lambda e: ends(e, sets[f])) for f in have):.1f}"]
        L.append(f"| {c} | {' | '.join(cells)} | {sum(r['n'] for r in rs)} | {sum(map(wa, rs)):.3f} | {sum(map(bad, rs))} | "
                 f"{st.median(walls):.0f} ({max(walls):.0f}) | {len(have)} |")
    L += ["", f"Chiều dài, độ dày và hai đầu là trung bình theo file. Số bộ, WA và lỗi cộng cả {len(files) * len(runs)} lượt của mã.", "",
          f"**Đề xuất giữ: {', '.join(k for k in KEYS if keep[k]) or 'không khóa nào'}.** "
          f"Cặp có tác dụng kép rõ: {', '.join(marked) or 'không có'}."]
    return keep, "\n".join(L)


def selftest():
    files = [f"{i:06}" for i in range(28)]
    codes = [*SIXTEEN, *MORE]
    need(all(sum(k in keys_of(c) for c in SIXTEEN) == 8 for k in KEYS) and len(set(SIXTEEN)) == 16, "each key is in 8 codes")

    def make(gain, pairs={}, spread=2.0, n=17, shift=0.0, **more):
        """gain: millimetres per key, pairs: per pair on top of that. The gain of a file moves by up to `spread`."""
        rows = {}
        for i, f in enumerate(files):
            for c in codes:
                keys = keys_of(c) if c in SIXTEEN else ""
                short = shift + sum(gain.get(k, 0) + spread * ((i % 7) - 3) / 3 for k in keys)
                short += sum(v for p, v in pairs.items() if set(p) <= set(keys))
                rows[f, c] = dict(status="ok", n=n, wa_mm2=5e5, host_id="x", wall_ms=106e3, stats=dict(
                    period=[dict(period_mm=600 - short / 9, density=0.88, ends_mm=[10.0, 30.0], n=n)]))
                rows[f, c].update(more.get(c, {}))
        return rows

    keep, text = read(files, {42: make(dict(D=5, T=0.2, L=0.6, N=-3))})
    need(keep == dict(D=True, T=False, L=True, N=False, H=False), "one standard error decides")
    need("| D: cắt hai bên | +5.00 | 0.26 | +19.5 | giữ |" in text and "| N: mảnh lớn trước | -3.00 |" in text, "effects of keys")
    need("| KDT | 5414.8 | 88.00 | 20.0 | 476 | 14.000 | 0 | 106 (106) | 28 |" in text and "seed 42." in text, "row of a code")
    need("Cặp có tác dụng kép rõ: không có." in text, "no pair")

    # A pair that gains 8 mm more together: 4 mm in each of its keys and 4 mm as their double effect.
    keep, text = read(files, {42: make({}, dict(TL=8))})
    need("| TL | +4.00 | 0.00 |" in text and text.count("◄") == 1 and "rõ: TL." in text, "double effect")
    need("| T: cắt ở cột trống | +4.00 |" in text and "| D: cắt hai bên | +0.00 |" in text, "a pair is no effect of a third key")

    # Both seeds: the mean of them, with the sets of seed 42 for both.
    both = {42: make(dict(D=6)), 7042: make(dict(D=2), n=16)}
    keep, text = read(files, both)
    need("| D: cắt hai bên | +4.00 |" in text and "seed 42 và 7042." in text and "cả 56 lượt" in text, "mean of two seeds")
    need("| KT | 5420.0 |" in text and read(files, {7042: both[7042]})[1].count("| KT | 5140.0 |") == 1, "sets of seed 42")
    need("m lấy theo KT của seed 7042" in read(files, {7042: both[7042]})[1], "only the second plan")

    slow = dict(stats=dict(period=[dict(period_mm=601, density=0.87, ends_mm=[10.0, 30.0], n=17)]))
    text = read(files, {42: make({}, KT0=slow, GT=slow)})[1]
    need("| KT | KT0 | PGO | +9.00 |" in text and "| GV | GT | khối đầu tiên từ viên 1 bộ | +9.00 |" in text
         and "| GT | KT | có viên trước khối | -9.00 |" in text, "pairs of codes")
    rows = make({})
    rows[files[3], "KDL"]["stats"], rows[files[4], "GT"]["stats"] = {}, dict(period=[])
    rows[files[5], "KTH"].update(status="crash", wall_ms=119e3)
    text = read(files, {42: rows})[1]
    need("không tìm được khối: 000003." in text and "| khối đầu tiên từ viên 1 bộ | +0.00 | 0.00 | +0.0 | 26 |" in text,
         "runs without a cell")
    need("| 1 | 106 (119) | 27 |" in text, "faults and times")
    for change in (lambda r: r.pop((files[3], "GV")), lambda r: r[files[3], "KDT"].update(host_id="y")):
        rows = make({})
        change(rows)
        try:
            read(files, {42: rows})
        except LabError:
            continue
        raise LabError("a missing run or two machines for one file were accepted")
    print("doc_loc5.py: tu kiem tra dat")


def main(a):
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if a == ["selftest"]:
            selftest()
        elif len(a) in (1, 2):
            runs, lists = {}, []
            for folder in a:
                plan, files, _, rows = opened(folder)
                need(plan["protocol"] == "hpfn-dot5-loc", f"{folder} la ket qua cua {plan['protocol']}, khong phai plan_loc5")
                seed = plan["common_config"]["seed"]
                need(seed not in runs, f"hai thu muc cung seed {seed}")
                runs[seed] = rows
                lists.append(files)
            need(lists[0] == lists[-1], "hai plan khac danh sach file")
            print(read(lists[0], runs)[1])
            odd = [x for folder in a for x in panics(folder)]
            print(f"\nLượt có luồng bị sập nhưng bài vẫn xong: {', '.join(odd) or 'không có'}.")
        else:
            print(__doc__)
            return 2
        return 0
    except (LabError, OSError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
