#!/usr/bin/env python3
"""Đọc kết quả đợt 4: thay đổi A, B, C nào của bước tìm khối đáng giữ.

    python bench/doc_dot4.py THU_MUC     100 file đã dùng, 8 mã của plan_dot4_4cpu
    python bench/doc_dot4.py selftest

24 đề lạ của plan_dela4_4cpu đọc bằng: python bench/doc_dot3.py dela THU_MUC MO_TA.csv
THU_MUC chứa các thư mục runs-* đã mở bằng crypt.sh open. Chỉ dùng thư viện chuẩn.

Thước đo chính là chiều dài dải m bộ trước khi nén, m = số bộ chưa nén của KT + 1, cùng m cho 8 mã:
m x chu kỳ / 2 + phần thừa hai đầu. Luật chọn viết trước khi có kết quả, xem hàm choose.
"""
import statistics as st
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from doc_dot3 import bad, opened, wa, whole  # noqa: E402
from hpfn_lab import LabError, need  # noqa: E402

BASE = "KT"
CHANGES = {"A": "khởi đầu 8 lần, giữ 4", "B": "dùng chung từ 20%", "C": "chia giờ 90 + 10"}
CODES = ["KT", "KA", "KB", "KC", "KAB", "KAC", "KBC", "KABC"]
MIN_MM, MIN_SE, MAX_WALL_S = 3.0, 2.0, 115.0
EXCESS_MM = [0, 15, 30, 45, 60, 90, 125]


def code(letters):
    return "K" + "".join(sorted(letters)) if letters else BASE


def cell(row):
    """The cell that a run used. None if it found none."""
    return max((row.get("stats") or {}).get("period") or [], key=lambda e: (e["n"], e["density"]), default=None)


def ends(e, m):
    """Both ends of a strip of m sets. Two kinds of cuts take turns, and the better first cut counts."""
    a = e["ends_mm"]
    return min(a[h] + a[(h + m) % 2] for h in (0, 1))


def length(e, m):
    return m * e["period_mm"] / 2 + ends(e, m)


def pairs(letter):
    """The four pairs of codes that differ in this change only."""
    others = [x for x in CHANGES if x != letter]
    for rest in ([], others[:1], others[1:], others):
        yield code(rest), code([*rest, letter])


def mean_se(v):
    return st.fmean(v), st.stdev(v) / len(v) ** 0.5


def choose(files, rows):
    """Keep a change that shortens the strip by 3 mm and by 2 standard errors. The code with exactly the kept
    changes wins if it has no fault, no run over 115 s and no fewer sets than KT. Else KT stays."""
    whole(files, CODES, rows)
    lack = [f for f in files if not all(cell(rows[f, c]) for c in CODES)]
    used = [f for f in files if f not in lack]
    need(len(used) > 1, "qua it file co khoi tuan hoan")
    sets = {f: cell(rows[f, BASE])["n"] + 1 for f in used}
    size = {c: {f: length(cell(rows[f, c]), sets[f]) for f in used} for c in CODES}

    L = ["# Đợt 4: ba thay đổi trong bước tìm khối", "",
         f"{len(files)} file, 8 mã, cả 8 mã của một file chạy trên cùng một máy. Số dương là ngắn hơn, tức là tốt hơn.", ""]
    if lack:
        L += [f"Bỏ khỏi phần đo chiều dài vì có mã không tìm được khối: {', '.join(lack)}.", ""]
    L += ["## Tác dụng riêng của từng thay đổi", "",
          "| Thay đổi | Rút ngắn (mm) | Sai số chuẩn | Tỉ lệ | Từng cặp mã (mm) | Giữ |", "|---|---:|---:|---:|---|---|"]
    kept = []
    for x, name in CHANGES.items():
        two = list(pairs(x))
        gain, se = mean_se([st.fmean(size[a][f] - size[b][f] for a, b in two) for f in used])
        keep = gain >= MIN_MM and gain >= MIN_SE * se
        kept += [x] * keep
        each = "; ".join(f"{a}→{b} {st.fmean(size[a][f] - size[b][f] for f in used):+.1f}" for a, b in two)
        L.append(f"| {x}: {name} | {gain:+.2f} | {se:.2f} | {gain / se if se else 0:+.1f} | {each} | {'có' if keep else 'không'} |")

    L += ["", "## Từng mã so với KT", "",
          "| Mã | Chiều dài (mm) | Ngắn hơn KT (mm) | Độ dày khối (%) | Hai đầu (mm) | Số bộ | Hơn/kém KT (file) | WA (m²) | WA bớt so KT (m²) | Lỗi | Giây giữa (dài nhất) |",
          "|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---|"]
    total, waste, faults, slow = {}, {}, {}, {}
    for c in CODES:
        rs = [rows[f, c] for f in files]
        total[c], faults[c] = sum(r["n"] for r in rs), sum(map(bad, rs))
        waste[c] = sum(map(wa, rs))
        walls = [r["wall_ms"] / 1000 for r in rs]
        slow[c] = max(walls)
        d = [rows[f, c]["n"] - rows[f, BASE]["n"] for f in files]
        gain, se = mean_se([size[BASE][f] - size[c][f] for f in used])
        L.append(f"| {c} | {st.fmean(size[c].values()):.1f} | {'-' if c == BASE else f'{gain:+.2f} ± {se:.2f}'} | "
                 f"{100 * st.fmean(cell(rows[f, c])['density'] for f in used):.2f} | "
                 f"{st.fmean(ends(cell(rows[f, c]), sets[f]) for f in used):.1f} | {total[c]} | "
                 f"{sum(x > 0 for x in d)}/{sum(x < 0 for x in d)} | {waste[c]:.3f} | "
                 f"{'-' if c == BASE else f'{waste[BASE] - waste[c]:+.3f}'} | {faults[c]} | {st.median(walls):.0f} ({slow[c]:.0f}) |")
    L += ["", "Hai đầu: tính cho dải m bộ ở trên. Sau dấu ±: sai số chuẩn theo file.",
          "WA: tổng diện tích vải thừa trên mọi file. WA bớt là số dương khi mã thừa ít vải hơn KT.", "",
          "## Nén: số lần được / số lần thử, theo mức vượt", "",
          "| Mã | " + " | ".join(f"{a}-{b} mm" for a, b in zip(EXCESS_MM, EXCESS_MM[1:])) + f" | trên {EXCESS_MM[-1]} mm | Tất cả |",
          "|---|" + "---:|" * (len(EXCESS_MM) + 1)]
    for c in CODES:
        tries = [t for f in files for t in (rows[f, c].get("stats") or {}).get("attempts") or []]
        cells = [[t["ok"] for t in tries if a < t["excess_mm"] <= b] for a, b in zip(EXCESS_MM, [*EXCESS_MM[1:], 1e9])]
        cells.append([t["ok"] for t in tries])
        L.append(f"| {c} | " + " | ".join(f"{sum(v)}/{len(v)}" if v else "-" for v in cells) + " |")

    want = code(kept)
    why = [text for wrong, text in [
        (faults[want], f"có {faults[want]} lượt lỗi"),
        (slow[want] > MAX_WALL_S, f"có lượt {slow[want]:.0f} giây, quá {MAX_WALL_S:.0f} giây"),
        (total[want] < total[BASE], f"{total[want]} bộ, thấp hơn KT {total[BASE]} bộ")] if wrong]
    pick = BASE if why else want
    L += ["", "## Chọn", "", f"Thay đổi được giữ: {', '.join(kept) or 'không có'}.", ""]
    if why and want != BASE:
        L += [f"{want} không đạt điều kiện: {'; '.join(why)}.", ""]
    L.append(f"**Chọn: {pick}**")
    return pick, "\n".join(L)


def panics(folder):
    """A panic that the solver caught does not make the run faulty, but it needs a look."""
    logs = sorted(Path(folder).glob("runs-*/runs/*/*/stderr.txt"))
    return [f"{p.parts[-3]}/{p.parts[-2]}" for p in logs if b"panicked at" in p.read_bytes()]


def selftest():
    files = [f"{i:06}" for i in range(40)]

    def make(gain, spread=2.0, **more):
        """gain: millimetres per change. Every file moves the gain by up to `spread`."""
        rows = {}
        for i, f in enumerate(files):
            for c in CODES:
                short = sum(gain.get(x, 0) + spread * ((i % 5) - 2) / 2 for x in c[1:] if x in CHANGES)
                rows[f, c] = dict(status="ok", n=17, wa_mm2=5e5, host_id="x", wall_ms=106e3, stats=dict(
                    period=[dict(period_mm=600 - short / 9, density=0.88, ends_mm=[10.0, 30.0], n=17)],
                    attempts=[dict(excess_mm=20.0, ok=c == "KA", secs=5.0)]))
                rows[f, c].update(more.get(c, {}))
        return rows

    e = dict(period_mm=600, ends_mm=[10.0, 30.0])
    need(length(e, 17) == 5140 and length(e, 18) == 5420, "odd strips have one end of each kind, even ones the better twice")
    need([code(x) for x in ([], "A", "CA", "BCA")] == ["KT", "KA", "KAC", "KABC"], "names of codes")
    need(list(pairs("B")) == [("KT", "KB"), ("KA", "KAB"), ("KC", "KBC"), ("KAC", "KABC")], "pairs")
    pick, text = choose(files, make(dict(A=5, B=2.9, C=4)))
    need(pick == "KAC", "3 mm decide")
    need("| A: khởi đầu 8 lần, giữ 4 | +5.00 | 0.23 |" in text and "KBC→KABC +5.0" in text, "effect and its error over files")
    need("| KAC | 5411.0 | +9.00 ± 0.45 | 88.00 | 20.0 | 680 | 0/0 | 20.000 | +0.000 | 0 | 106 (106) |" in text, "row of a code")
    need("| KA | - | 40/40 | - | - | - | - | - | 40/40 |" in text and "| KT | - | 0/40 |" in text, "squeezes by excess")
    need(choose(files, make(dict(A=5), spread=30.0))[0] == "KT", "two standard errors decide")
    need(choose(files, make({}))[0] == "KT", "nothing gained keeps KT")
    need(choose(files, make(dict(A=5), KA=dict(n=16)))[0] == "KT", "fewer sets than KT")
    need("| 720 | 40/0 | 10.000 | +10.000 | 0 |" in choose(files, make({}, KB=dict(n=18, wa_mm2=2.5e5)))[1], "less waste than KT")
    need(choose(files, make(dict(A=5), KA=dict(status="invalid")))[0] == "KT", "a fault")
    need(choose(files, make(dict(A=5), KA=dict(wall_ms=116e3)))[0] == "KT", "too slow")
    need(choose(files, make(dict(A=5), KB=dict(status="crash")))[0] == "KA", "a fault of another code does not count")
    rows = make(dict(A=5))
    rows[files[3], "KBC"]["stats"] = {}
    need("không tìm được khối: 000003." in choose(files, rows)[1], "a run without a cell")
    for change in (lambda r: r.pop((files[3], "KB")), lambda r: r[files[3], "KB"].update(host_id="y")):
        rows = make({})
        change(rows)
        try:
            choose(files, rows)
        except LabError:
            continue
        raise LabError("a missing run or two machines for one file were accepted")
    print("doc_dot4.py: tu kiem tra dat")


def main(a):
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if a == ["selftest"]:
            selftest()
        elif len(a) == 1:
            plan, files, _, rows = opened(a[0])
            need(plan["protocol"] == "hpfn-dot4-chon", f"day la ket qua cua {plan['protocol']}, khong phai plan_dot4_4cpu")
            print(choose(files, rows)[1])
            odd = panics(a[0])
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
