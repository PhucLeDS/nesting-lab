#!/usr/bin/env python3
"""Đọc vòng lọc của đợt 7: 16 thứ thử cùng lúc trên nền mới (tao_plan_loc7.py).

    python bench/doc_loc7.py THU_MUC     kết quả của plan_loc7_4cpu, chứa các thư mục runs-* đã mở bằng crypt.sh open
    python bench/doc_loc7.py selftest

Chỉ dùng thư viện chuẩn. Hai thước đo, đều so 16 mã có một thứ với 16 mã không có nó, trên cả hai seed:

    chiều dài  dải m bộ trước khi nén, m = số bộ chưa nén của L00 seed đầu + 1, như các đợt trước
    số bộ      số bộ hợp lệ của bài nộp, đổi ra cho 1.000 file

Luật viết trước khi có kết quả: "giữ" khi lợi trên 0 và ít nhất 2 lần sai số chuẩn, từ 1 đến 2 lần thì "xem thêm", còn lại
"loại". B đọc theo số bộ, vì nó lấy giờ của hai đầu cho bước nén, mà chiều dài thì đo trước khi nén. Các thứ khác đọc theo
chiều dài, vì thước này ít nhiễu hơn. Sai số chuẩn tính theo file, sau khi lấy trung bình các mã và hai seed.
"""
import statistics as st
import sys
from itertools import combinations
from math import prod

sys.dont_write_bytecode = True
from doc_dot3 import bad, opened, wa, whole  # noqa: E402
from doc_dot4 import cell, ends, length, mean_se, panics  # noqa: E402
from doc_loc5 import apart  # noqa: E402
from doc_loc6 import row_of, verdict  # noqa: E402
from hpfn_lab import LabError, need  # noqa: E402
from tao_plan_loc7 import SEEDS, TAIL, THINGS, keys_of  # noqa: E402

GRID = {f"L{i:02}": keys_of(i) for i in range(32)}
BASE, ALL = "L00", "L31"
CODES = ["KT", "KF", *GRID]
TAILS = dict(zip(SEEDS, ("", TAIL)))
BY_SETS = "B"
VERSUS = [("KF", "KT", "tăng tốc"), (BASE, "KF", "mảnh lớn trước"), (BASE, "KT", "tăng tốc và mảnh lớn trước"), (ALL, BASE, "cả 16 thứ")]
MAX_WALL_S = 118.0


def effect(size, pick):
    """Mean of the codes that `pick` leaves out less that of the picked ones, per file."""
    return apart(size, [c for c, k in GRID.items() if not pick(k)], [c for c, k in GRID.items() if pick(k)])


def tangles(size):
    """Effects of pairs of things. The plan cannot tell some pairs apart, so these stand together."""
    groups = {}
    for a, b in combinations(THINGS, 2):
        groups.setdefault(tuple((a in k) == (b in k) for k in GRID.values()), []).append(a + b)
    out = []
    for same, pairs in groups.items():
        picked = {k for k, s in zip(GRID.values(), same) if s}
        gain, se = mean_se(effect(size, picked.__contains__))
        out.append((gain / se if se else 0.0, gain, se, pairs))
    return sorted(out, key=lambda x: -abs(x[0]))


def read(files, rows):
    """Returns the verdict per thing and the report."""
    whole(files, [c + t for c in CODES for t in TAILS.values()], rows)
    runs = {s: {(f, c): rows[f, c + t] for f in files for c in CODES} for s, t in TAILS.items()}
    found = {(f, c): all(cell(r[f, c]) for r in runs.values()) for f in files for c in CODES}
    used = [f for f in files if all(found[f, c] for c in CODES)]
    need(len(used) > 1, "qua it file co khoi tuan hoan")
    m = {f: cell(runs[SEEDS[0]][f, BASE])["n"] + 1 for f in used}
    each = {s: {f: {c: length(cell(r[f, c]), m[f]) for c in CODES} for f in used} for s, r in runs.items()}
    size = {f: {c: st.fmean(each[s][f][c] for s in SEEDS) for c in CODES} for f in used}
    # Less is better in `apart`, so sets count as negative, for 1000 files.
    sets = {f: {c: -1000 * st.fmean(r[f, c]["n"] for r in runs.values()) for c in CODES} for f in files}

    def pm(v):
        gain, se = mean_se(v)
        return f"{gain:+.2f} ± {se:.2f}"

    L = ["# Đợt 7: 16 thứ trên nền mới", "",
         f"{len(files)} file, {len(CODES)} mã, seed {' và '.join(map(str, SEEDS))}, {len(files) * len(CODES) * len(SEEDS)} lượt. "
         "Mọi lượt của một file chạy trên cùng một máy. Số dương là tốt hơn: ngắn hơn, hoặc nhiều bộ hơn. "
         f"Chiều dài đo trên {len(used)} file, số bộ trên cả {len(files)} file.", ""]
    if len(used) < len(files):
        L += [f"Bỏ khỏi phần đo chiều dài vì có lượt không tìm được khối: {', '.join(f for f in files if f not in used)}.", ""]

    L += ["## Tác dụng của từng thứ", "",
          "Trung bình 16 mã không có trừ trung bình 16 mã có. Luật viết trước: giữ khi trên 0 và ít nhất 2 lần sai số chuẩn, từ 1 đến "
          "2 lần thì xem thêm, còn lại loại. Tỉ lệ và kết luận của B theo số bộ, của các thứ khác theo chiều dài.", "",
          "| Thứ | Phần | Rút ngắn (mm) | Số bộ thêm / 1.000 file | Tỉ lệ | Kết luận |", "|---|---:|---:|---:|---:|---|"]
    result, gains = {}, {}
    for t, (name, part, _) in THINGS.items():
        both = {"mm": effect(size, lambda k: t in k), "sets": effect(sets, lambda k: t in k)}
        gain, se = gains[t] = mean_se(both["sets" if t in BY_SETS else "mm"])
        result[t] = verdict(gain, se)
        L.append(f"| {t}: {name} | {part} | {pm(both['mm'])} | {pm(both['sets'])} | {gain / se if se else 0:+.1f} | {result[t]} |")
    L += ["", "Từng seed, chỉ để xem, không dùng để kết luận (mm ± sai số chuẩn):", "",
          f"| Thứ | {' | '.join(f'Seed {s}' for s in SEEDS)} |", "|---|" + "---:|" * len(SEEDS)]
    L += [f"| {t} | {' | '.join(pm(effect(each[s], lambda k: t in k)) for s in SEEDS)} |" for t in THINGS]

    L += ["", "## So từng đôi mã", "", "| Mã | So với | Khác nhau ở | Rút ngắn (mm) | Sai số chuẩn | Tỉ lệ | Số bộ thêm / 1.000 file |",
          "|---|---|---|---:|---:|---:|---:|"]
    for new, old, name in VERSUS:
        L.append(row_of(f"{new} | {old} | {name}", apart(size, [old], [new]), pm(apart(sets, [old], [new]))))

    L += ["", "## Các cặp có thể vướng nhau", "",
          "Lợi thêm khi hai thứ cùng bật hoặc cùng tắt, so với chỉ bật một thứ (mm). Plan không tách được các cặp trong cùng một dòng. "
          "Chỉ dòng nào lớn hơn 3 lần sai số chuẩn mới đáng để ý.", "", "| Cặp | Lợi thêm (mm) | Tỉ lệ |", "|---|---:|---:|"]
    L += [f"| {' '.join(pairs)} | {gain:+.2f} ± {se:.2f} | {ratio:+.1f} |" for ratio, gain, se, pairs in tangles(size)[:5]]

    L += ["", "## Từng mã, gộp hai seed", "",
          "| Mã | Có thêm | Chiều dài (mm) | Độ dày khối (%) | Hai đầu (mm) | Số bộ | WA (m²) | Lỗi | Giây dài nhất | Swaps | Quits |",
          "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    slow = []
    for c in CODES:
        rs = [r[f, c] for r in runs.values() for f in files]
        both = [(f, cell(r[f, c])) for r in runs.values() for f in used]
        middle = [f"{st.median(e.get(k, 0) for _, e in both):.0f}" for k in ("swaps", "quits")]
        wall = max(r["wall_ms"] for r in rs) / 1000
        slow += [c] * (wall > MAX_WALL_S)
        L.append(f"| {c} | {GRID.get(c) or '-'} | {st.fmean(size[f][c] for f in used):.1f} | "
                 f"{100 * st.fmean(e['density'] for _, e in both):.2f} | {st.fmean(ends(e, m[f]) for f, e in both):.1f} | "
                 f"{sum(r['n'] for r in rs)} | {sum(map(wa, rs)):.3f} | {sum(map(bad, rs))} | {wall:.1f} | {' | '.join(middle)} |")
    kept = {word: "".join(t for t in THINGS if result[t] == word) for word in ("giữ", "xem thêm", "loại")}
    good = [t for t in kept["giữ"] if t not in BY_SETS]
    L += ["", f"Chiều dài, độ dày và hai đầu là trung bình theo file. Số bộ, WA và lỗi cộng cả {len(files) * len(SEEDS)} lượt của mã. "
          "Swaps và quits là giá trị giữa của các lượt.", "",
          *(f"**{word.capitalize()}: {', '.join(v) or 'không thứ nào'}.**  " for word, v in kept.items()),
          f"Mã có lượt quá {MAX_WALL_S:.0f} giây: {', '.join(slow) or 'không có'}.", "",
          f"Đề nghị nghiệm thu 1.000 file: KT cũ, nền mới + {kept['giữ'] or 'không thêm gì'}"
          + (f", nền mới + {''.join(sorted(kept['giữ'] + kept['xem thêm']))}" if kept["xem thêm"] else "") + ". "
          f"Cộng tác dụng của {', '.join(good) or 'không thứ nào'}: ngắn hơn L00 khoảng {sum(gains[t][0] for t in good):.1f} mm. "
          "Con số này thường cao hơn thực tế, vì đã chọn những thứ đo ra tốt."]
    return result, "\n".join(L)


def selftest():
    files = [f"{i:06}" for i in range(28)]
    need(len(set(GRID.values())) == 32 and GRID[BASE] == "" and GRID[ALL] == "".join(THINGS), "32 different codes")
    sign = {t: [1 if t in k else -1 for k in GRID.values()] for t in THINGS}
    need(all(sum(v) == 0 for v in sign.values()), "each thing is in half of the codes")
    for k, what in ((2, "two things"), (3, "a thing and a pair")):
        need(not any(sum(map(prod, zip(*c))) for c in combinations(sign.values(), k)), f"{what} are apart")

    def make(gain, pair=0.0, extra=None, spread=2.0, **more):
        """gain: millimetres per thing. `pair` is for A and B together, `extra` sets for files 0 to 11 per thing."""
        rows = {}
        for s, tail in enumerate(TAILS.values()):
            for i, f in enumerate(files):
                for c in CODES:
                    keys = GRID.get(c, "")
                    short = sum(gain.get(k, 0) + spread * ((i % 7) - 3) / 3 for k in keys) + pair * ("A" in keys and "B" in keys)
                    short -= dict(KT=20, KF=8).get(c, 0)
                    n = 17 + sum((extra or {}).get(k, 0) for k in keys if i % 2)
                    rows[f, c + tail] = dict(status="ok", n=n, wa_mm2=5e5, host_id="x", wall_ms=106e3, stats=dict(period=[
                        dict(period_mm=600 - short / 9, density=0.88, ends_mm=[10.0, 30.0], n=17, swaps=300 + s, quits=7)]))
                    rows[f, c + tail].update(more.get(c + tail, {}))
        return rows

    result, text = read(files, make(dict(B=9, C=5, D=0.2, E=0.35, F=-3), extra=dict(B=1)))
    need(result == {**dict.fromkeys(THINGS, "loại"), "B": "giữ", "C": "giữ", "E": "xem thêm"}, f"verdicts {result}")
    need("| B: thêm 5 giây cho nén, nén bước dài | 4 | +9.00 ± 0.26 | +500.00 ± 96.23 | +5.2 | giữ |" in text, "B counts by sets")
    need("| C: dừng ở giây 114 thay vì 108,5, dùng hết giờ dư | 3, 5 | +5.00 ± 0.26 |" in text, "effects")
    need("| KF | KT | tăng tốc | +12.00 | 0.00 |" in text and "| L00 | KF | mảnh lớn trước | +8.00 |" in text
         and "| L00 | KT | tăng tốc và mảnh lớn trước | +20.00 |" in text, "pairs of codes")
    need("nền mới + BC, nền mới + BCE." in text and "Cộng tác dụng của C: ngắn hơn L00 khoảng 5.0 mm" in text, "last lines")
    need("| L00 | - | 5420.0 | 88.00 | 20.0 | 952 | 28.000 | 0 | 106.0 | 300 | 7 |" in text, "row of the base")
    need("1904 lượt" in text, "number of runs")

    ratio, gain, _, pairs = tangles({f: {c: 5400 - 8 * ("A" in k and "B" in k) + (i % 3) * 0.1 * ("C" in k) for c, k in GRID.items()}
                                     for i, f in enumerate(files)})[0]
    need("AB" in pairs and abs(gain - 4) < 0.2, f"a pair that helps each other {gain} {pairs}")

    rows = make({})
    rows[files[3], "L07" + TAIL]["stats"] = {}
    rows[files[5], "L09"].update(status="crash", n=0, wall_ms=119e3)
    text = read(files, rows)[1]
    need("không tìm được khối: 000003." in text and "Chiều dài đo trên 27 file" in text, "a run without a cell")
    need("| 1 | 119.0 |" in text and "quá 118 giây: L09." in text, "faults and times")
    for change in (lambda r: r.pop((files[3], "KT")), lambda r: r[files[3], "L20" + TAIL].update(host_id="y")):
        rows = make({})
        change(rows)
        try:
            read(files, rows)
        except LabError:
            continue
        raise LabError("a missing run or two machines for one file were accepted")
    print("doc_loc7.py: tu kiem tra dat")


def main(a):
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if a == ["selftest"]:
            selftest()
        elif len(a) == 1:
            plan, files, _, rows = opened(a[0])
            need(plan["protocol"] == "hpfn-dot7-loc", f"{a[0]} la ket qua cua {plan['protocol']}, khong phai plan_loc7_4cpu")
            print(read(files, rows)[1])
            print(f"\nLượt có luồng bị sập nhưng bài vẫn xong: {', '.join(panics(a[0])) or 'không có'}.")
        else:
            print(__doc__)
            return 2
        return 0
    except (LabError, OSError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
