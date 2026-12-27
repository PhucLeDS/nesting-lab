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

Luật riêng cho L và N, vì hai thứ này từng chống nhau ở lượt ngắn. 32 mã chia thành bốn nhóm: nền, chỉ L, chỉ N, cả hai.
T = lợi (cả hai) - lợi (chỉ L) - lợi (chỉ N).
    1. |T| dưới 2 lần sai số của nó: đọc L và N theo luật chung.
    2. Còn lại: đọc theo nhóm. Trong các nhóm lợi từ 2 lần sai số lấy nhóm lợi nhiều nhất. Không có thì "xem thêm" nhóm lợi
       nhiều nhất trong các nhóm từ 1 đến 2 lần. Không có nữa thì loại cả hai.
    3. Đếm lượt không ra khối trong mọi lượt của 16 mã có N (4.096 lượt), dù nhóm nào được chọn:
           0 lượt         đọc như trên.
           1 đến 4 lượt   N cao nhất là "xem thêm". Đọc theo nhóm mà nhóm được chọn có N thì L lấy kết luận của nhóm chỉ có L.
           từ 5 lượt      loại N. Đọc theo nhóm thì chỉ còn xét nhóm chỉ có L.
       Chủ dự án sửa bước này ngày 27/12/2026, trước khi có kết quả. Luật cũ loại N chỉ vì một lượt.
Và C không vào bản gộp nếu có lượt nào của mã chứa C quá 118 giây. Các bảng ở mục "Chỉ để xem" không dùng để kết luận.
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
N_OUT = 5
FOUR = {"": "Nền: không L, không N", "L": "Chỉ L", "N": "Chỉ N", "LN": "Cả L và N"}
EXCESS_MM = [0, 15, 30, 45, float("inf")]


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


def group(four):
    return [c for c, k in GRID.items() if "".join(t for t in "LN" if t in k) == four]


def large_pieces(size, lost):
    """Verdicts for L and N by the rule of their own, what the kept ones gain, which of them go into the second build to
    check, and the reasons. `lost` counts the runs without a cell per group."""
    gain = {g: apart(size, group(""), group(g)) for g in FOUR if g}
    t, se = mean_se([round(b - x - y, 6) for b, x, y in zip(gain["LN"], gain["L"], gain["N"])])
    say = [f"T = lợi (cả hai) − lợi (chỉ L) − lợi (chỉ N) = **{t:+.2f} ± {se:.2f} mm**."]
    gone = lost["N"] + lost["LN"]
    if gone:
        say.append(f"Các mã có N có {gone} lượt không ra khối, " + (
            f"từ {N_OUT} lượt trở lên, nên loại N." if gone >= N_OUT else f"từ 1 đến {N_OUT - 1}, nên N cao nhất là xem thêm."))
    if not t or abs(t) < 2 * se:
        say.append("T dưới 2 lần sai số, nên coi như L và N không vướng nhau và đọc theo luật chung, 16 mã với 16 mã.")
        each = {x: mean_se(effect(size, lambda k: x in k)) for x in "LN"}
        result = {x: verdict(*v) for x, v in each.items()}
        if gone >= N_OUT:
            result["N"] = "loại"
        elif gone and result["N"] == "giữ":
            result["N"] = "xem thêm"
        return result, sum(each[x][0] for x in "LN" if result[x] == "giữ"), "".join(x for x in "LN" if result[x] != "loại"), say
    say.append("T từ 2 lần sai số trở lên, nên L và N vướng nhau và đọc theo nhóm.")
    each = {g: mean_se(v) for g, v in gain.items()}

    def pick(groups):
        for word in ("giữ", "xem thêm"):
            good = [g for g in groups if verdict(*each[g]) == word]
            if good:
                return max(good, key=lambda g: each[g][0]), word
        return "", "loại"

    best, word = pick(each if gone < N_OUT else ["L"])
    say.append(f"Nhóm được chọn{' khi chỉ xét nhóm chỉ có L' * (gone >= N_OUT)}: {FOUR[best]} ({word})." if best else "Không nhóm nào đạt.")
    result = {x: word if x in best else "loại" for x in "LN"}
    if gone and "N" in best:
        result = {"L": verdict(*each["L"]), "N": "xem thêm"}
        say.append(f"N chỉ được xem thêm, còn L lấy kết luận của nhóm chỉ có L ({result['L']}). Hai thứ vướng nhau, nên bản nghiệm thu "
                   f"có N lấy đúng nhóm được chọn: {FOUR[best]}.")
    kept = "".join(x for x in "LN" if result[x] == "giữ")
    return result, each[kept][0] if kept else 0.0, best, say


def look(files, runs, lost):
    """Tables that explain the results and decide nothing."""
    def entries(codes):
        return [e for r in runs.values() for f in files for c in codes if (e := cell(r[f, c]))]

    def split(t):
        return [(f"{word} {t}", [c for c, k in GRID.items() if (t in k) == on]) for word, on in (("Có", True), ("Không", False))]

    L = ["", "## Chỉ để xem", "", "Không bảng nào dưới đây dùng để kết luận.", "", "### Pha mảnh lớn", "",
         "Số lượt theo số luồng không kịp gỡ sạch mảnh lớn nên phải khởi tạo ngẫu nhiên, và giây mà luồng chậm nhất xong pha này.", "",
         "| Nhóm | 0 luồng | 1 | 2 | 3 | 4 | Giây xong, giữa | Lâu nhất |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for g, name in FOUR.items():
        es = entries(group(g))
        late = [e.get("late_starts", 0) for e in es]
        took = [e.get("large_s", 0.0) for e in es] or [0.0]
        L.append(f"| {name} | {' | '.join(str(late.count(k)) for k in range(5))} | {st.median(took):.1f} | {max(took):.1f} |")

    L += ["", "### Nén được theo mức vượt", "", "| Mã | " + " | ".join(
        f"{a} đến {b} mm" if b < 1e9 else f"Từ {a} mm" for a, b in zip(EXCESS_MM, EXCESS_MM[1:])) + " |", "|---|" + "---:|" * (len(EXCESS_MM) - 1)]
    for name, codes in split("B"):
        tries = [a for r in runs.values() for f in files for c in codes for a in (r[f, c].get("stats") or {}).get("attempts", [])
                 if a["kind"] == "squeeze" and a["from"] == "period"]
        out = []
        for a, b in zip(EXCESS_MM, EXCESS_MM[1:]):
            some = [x["ok"] for x in tries if a <= x["excess_mm"] < b]
            out.append(f"{sum(some)}/{len(some)} ({100 * sum(some) / len(some):.0f}%)" if some else "-")
        L.append(f"| {name} | {' | '.join(out)} |")

    L += ["", "### Khối thắng bắt đầu từ đâu", "",
          "Khối đi theo luồng khác thì mang theo nguồn gốc. Chiều dài viên so với một bộ của khối thắng.", "",
          "| Mã | Viên | Mảnh lớn | Ngẫu nhiên | Đã qua khối thứ hai | Viên dài hơn (%) |", "|---|---:|---:|---:|---:|---:|"]
    for name, codes in split("A") + split("F"):
        es = entries(codes)
        share = [f"{100 * sum(e.get('begun') == b for e in es) / max(len(es), 1):.0f}%" for b in ("tile", "large", "random")]
        via = 100 * sum(bool(e.get("via_second")) for e in es) / max(len(es), 1)
        wide = [200 * e["tile_mm"] / e["period_mm"] - 100 for e in es if e.get("tile_mm")]
        L.append(f"| {name} | {' | '.join(share)} | {via:.0f}% | {f'{st.fmean(wide):+.1f}' if wide else '-'} |")
    L += ["", f"Lượt không ra khối: {', '.join(f'{c}/{f}' for c, f in lost) or 'không có'}."]
    return L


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
    lost = [(c + t, f) for s, t in TAILS.items() for c in CODES for f in files if not cell(runs[s][f, c])]
    if lost:
        L += [f"Bỏ khỏi phần đo chiều dài vì có lượt không tìm được khối: {', '.join(f for f in files if f not in used)}.", "",
              f"Các lượt đó: {', '.join(f'{c}/{f}' for c, f in lost)}. Những file này thường khó, nên chiều dài bên dưới có thể đẹp hơn "
              "thật với mã làm mất khối. Cột số bộ tính trên đủ mọi file.", ""]
    lost_in = {g: sum(c.removesuffix(TAIL) in group(g) for c, _ in lost) for g in FOUR}
    own, own_gain, own_second, say = large_pieces(size, lost_in)

    L += ["## Tác dụng của từng thứ", "",
          "Trung bình 16 mã không có trừ trung bình 16 mã có. Luật viết trước: giữ khi trên 0 và ít nhất 2 lần sai số chuẩn, từ 1 đến "
          "2 lần thì xem thêm, còn lại loại. Tỉ lệ và kết luận của B theo số bộ, của các thứ khác theo chiều dài. Kết luận của L và N "
          "theo luật riêng ở mục sau.", "",
          "| Thứ | Phần | Rút ngắn (mm) | Số bộ thêm / 1.000 file | Tỉ lệ | Kết luận |", "|---|---:|---:|---:|---:|---|"]
    result, gains = {}, {}
    for t, (name, part, _) in THINGS.items():
        both = {"mm": effect(size, lambda k: t in k), "sets": effect(sets, lambda k: t in k)}
        gain, se = gains[t] = mean_se(both["sets" if t in BY_SETS else "mm"])
        result[t] = own.get(t) or verdict(gain, se)
        L.append(f"| {t}: {name} | {part} | {pm(both['mm'])} | {pm(both['sets'])} | {gain / se if se else 0:+.1f} | {result[t]}{' (luật riêng)' * (t in own)} |")
    L += ["", "## L và N, theo luật riêng", "", "| Nhóm | Số mã | Rút ngắn so với nền (mm) | Số bộ thêm / 1.000 file | Lượt không ra khối |",
          "|---|---:|---:|---:|---:|"]
    for g, name in FOUR.items():
        gains_ = [pm(apart(v, group(""), group(g))) for v in (size, sets)] if g else ["mốc", "mốc"]
        L.append(f"| {name} | {len(group(g))} | {' | '.join(gains_)} | {lost_in[g]} |")
    L += ["", *(s + "  " for s in say), f"**L: {result['L']}. N: {result['N']}.**"]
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
    late = [c for c in slow if "C" in GRID.get(c, "")]
    merged = {word: v.replace("C", "") if late else v for word, v in kept.items()}
    good = [t for t in merged["giữ"] if t not in BY_SETS]
    total = sum(gains[t][0] for t in good if t not in "LN") + own_gain
    second = "".join(sorted(set(merged["giữ"] + merged["xem thêm"]) - set("LN") | set(own_second)))
    L += ["", f"Chiều dài, độ dày và hai đầu là trung bình theo file. Số bộ, WA và lỗi cộng cả {len(files) * len(SEEDS)} lượt của mã. "
          "Swaps và quits là giá trị giữa của các lượt.", "",
          *(f"**{word.capitalize()}: {', '.join(v) or 'không thứ nào'}.**  " for word, v in kept.items()),
          f"Mã có lượt quá {MAX_WALL_S:.0f} giây: {', '.join(slow) or 'không có'}."
          + (" Vì vậy không đưa C vào bản gộp." if late else ""), "",
          f"Đề nghị nghiệm thu 1.000 file: KT cũ, nền mới + {merged['giữ'] or 'không thêm gì'}"
          + (f", nền mới + {second}" if merged["xem thêm"] else "") + ". "
          f"Cộng tác dụng của {', '.join(good) or 'không thứ nào'}: ngắn hơn L00 khoảng {total:.1f} mm. "
          "Con số này thường cao hơn thực tế, vì đã chọn những thứ đo ra tốt."]
    L += look(files, runs, lost)
    return result, "\n".join(L)


def selftest():
    files = [f"{i:06}" for i in range(28)]
    need(len(set(GRID.values())) == 32 and GRID[BASE] == "" and GRID[ALL] == "".join(THINGS), "32 different codes")
    sign = {t: [1 if t in k else -1 for k in GRID.values()] for t in THINGS}
    need(all(sum(v) == 0 for v in sign.values()), "each thing is in half of the codes")
    for k, what in ((2, "two things"), (3, "a thing and a pair")):
        need(not any(sum(map(prod, zip(*c))) for c in combinations(sign.values(), k)), f"{what} are apart")

    def make(gain, pair=0.0, extra=None, spread=2.0, **more):
        """gain: millimetres per thing. `pair` is for L and N together, `extra` sets for every other file per thing."""
        rows = {}
        for s, tail in enumerate(TAILS.values()):
            for i, f in enumerate(files):
                for c in CODES:
                    keys = GRID.get(c, "")
                    short = sum(gain.get(k, 0) + spread * ((i % 7) - 3) / 3 for k in keys) + pair * ("L" in keys and "N" in keys)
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

    # L and N by the rule of their own.
    need({g: group(g) for g in FOUR} == {
        "": "L00 L01 L10 L11 L22 L23 L28 L29".split(), "L": "L04 L05 L14 L15 L18 L19 L24 L25".split(),
        "N": "L06 L07 L12 L13 L16 L17 L26 L27".split(), "LN": "L02 L03 L08 L09 L20 L21 L30 L31".split()}, "four groups")
    none = dict.fromkeys(FOUR, 0)

    def own(x, n, both, wild=0.0, lost=none):
        """Gains of L, of N and of both. Every file moves them by up to 2 mm, and that of both by `wild` more or less."""
        gain = {"": 0, "L": x, "N": n, "LN": both}
        size = {f: {c: 5400 - gain["".join(t for t in "LN" if t in k)] - bool(set("LN") & set(k)) * 2 * ((i % 7) - 3) / 3
                    - wild * (-1) ** (i // 7) * ("L" in k and "N" in k) for c, k in GRID.items()} for i, f in enumerate(files)}
        result, total, second, say = large_pieces(size, lost)
        lines = [2 * gain for _, gain, _, pairs in tangles(size) if "LN" in pairs]
        need(len(lines) == 1 and f"**{lines[0]:+.2f} ±" in say[0], f"T is twice the line of LN {lines} {say[0]}")
        return result["L"], result["N"], round(total, 2), "theo nhóm" in " ".join(say), second

    for args, want in {
        # Each one helps and both together do harm. The common rule would drop them.
        (10, 13, -14.5): ("loại", "giữ", 13, True, "N"),
        (13, 10, -14.5): ("giữ", "loại", 13, True, "L"),
        (3, 4, 20): ("giữ", "giữ", 20, True, "LN"),
        (0.3, 0.1, -9): ("xem thêm", "loại", 0, True, "L"),
        (-3, -4, -20): ("loại", "loại", 0, True, ""),
        # They add up, or nearly so for the spread of the files: the common rule.
        (5, 6, 11): ("giữ", "giữ", 11, False, "LN"),
        (5, -6, -1): ("giữ", "loại", 5, False, "L"),
        (5, 6, 12, 9): ("giữ", "giữ", 12, False, "LN"),
        (5, 6, 12, 1): ("giữ", "giữ", 12, True, "LN"),
    }.items():
        need(own(*args) == want, f"L and N {args}: {own(*args)}")
    # Runs without a cell: none, 1 to 4 and 5 or more in all codes with N, whichever group they are in.
    for args, few, many in (
            ((10, 13, -14.5), ("giữ", "xem thêm", 10, True, "N"), ("giữ", "loại", 10, True, "L")),
            ((3, 4, 20), ("giữ", "xem thêm", 3, True, "LN"), ("giữ", "loại", 3, True, "L")),
            ((-3, 4, 20), ("loại", "xem thêm", 0, True, "LN"), ("loại", "loại", 0, True, "")),
            ((0.3, 4, -9), ("xem thêm", "xem thêm", 0, True, "N"), ("xem thêm", "loại", 0, True, "L")),
            ((-9, 0.3, -20), ("loại", "xem thêm", 0, True, "N"), ("loại", "loại", 0, True, "")),
            ((13, 10, -14.5), ("giữ", "loại", 13, True, "L"), ("giữ", "loại", 13, True, "L")),
            ((-3, -4, -20), ("loại", "loại", 0, True, ""), ("loại", "loại", 0, True, "")),
            ((5, 6, 11), ("giữ", "xem thêm", 5, False, "LN"), ("giữ", "loại", 5, False, "L")),
            ((5, 0.3, 5.3), ("giữ", "xem thêm", 5, False, "LN"), ("giữ", "loại", 5, False, "L")),
            ((5, -6, -1), ("giữ", "loại", 5, False, "L"), ("giữ", "loại", 5, False, "L"))):
        for n, both, want in ((0, 0, own(*args)), (1, 0, few), (0, 1, few), (4, 0, few), (0, 4, few), (2, 2, few),
                              (5, 0, many), (0, 5, many), (3, 2, many), (99, 99, many)):
            got = own(*args, lost={"": 99, "L": 99, "N": n, "LN": both})
            need(got == want, f"{n} + {both} runs without a cell {args}: {got}")
    result, text = read(files, make(dict(L=10, N=13), pair=-37.5))
    need(result == {**dict.fromkeys(THINGS, "loại"), "N": "giữ"} and "nền mới + N. Cộng tác dụng của N: ngắn hơn L00 khoảng 13.0 mm" in text,
         f"one of two things that fight {result}")
    need("| Cả L và N | 8 | -14.50 ± 0.51 | +0.00 ± 0.00 | 0 |" in text and "**L: loại. N: giữ.**" in text, "table of groups")

    # The same from the runs themselves, with the losses in both groups and both seeds. Those of codes without N do not count.
    where = ["L07", "L02" + TAIL, "L31", "L16" + TAIL, "L06"]
    for pair, few, many in ((-37.5, "nền mới + L, nền mới + N. Cộng tác dụng của L: ngắn hơn L00 khoảng 10.0 mm", "nền mới + L. Cộng"),
                            (0.0, "nền mới + L, nền mới + LN. Cộng tác dụng của L: ngắn hơn L00 khoảng 10.0 mm", "nền mới + L. Cộng")):
        for count, n_word, last in ((0, "giữ", ""), (1, "xem thêm", few), (4, "xem thêm", few), (5, "loại", many)):
            rows = make(dict(L=10, N=13), pair=pair)
            for c in ["KT", "L00", "L04", "L05" + TAIL, "L15", "L24", *where[:count]]:
                rows[files[3], c]["stats"] = {}
            result, text = read(files, rows)
            need(result["N"] == n_word and last in text, f"{count} runs without a cell, pair {pair}: {result}")
            need(result["L"] == ("loại" if pair and not count else "giữ"), f"L with {count} runs without a cell, pair {pair}: {result}")
            need((f"Các mã có N có {count} lượt không ra khối" in text) == (count > 0), "the reason is told")

    log = dict(large_s=14.5, late_starts=2, begun="tile", via_second=True, tile_mm=330.0)
    rows = make(dict(C=5))
    for c in ("L05", "L07"):
        rows[files[0], c]["stats"]["period"][0].update(log)
        rows[files[0], c]["stats"]["attempts"] = [{"kind": k, "from": "period", "excess_mm": x, "ok": ok} for k, x, ok in (
            ("squeeze", 12, True), ("squeeze", 40, False), ("squeeze", 80, False), ("anneal", 10, True))]
    text = read(files, rows)[1]
    need("| Chỉ L | 447 | 0 | 1 | 0 | 0 | 0.0 | 14.5 |" in text and "| Chỉ N | 447 | 0 | 1 |" in text, "time of the large pieces")
    need("| Có B | 1/1 (100%) | - | 0/1 (0%) | 0/1 (0%) |" in text and "| Không B | 1/1 (100%) |" in text, "squeezes by excess")
    need("| Có A | 0% | 0% | 0% | 0% | +9.8 |" in text, "origin of the cells")

    rows = make(dict(C=5))
    rows[files[5], "L05"]["wall_ms"] = 119e3
    result, text = read(files, rows)
    need(result["C"] == "giữ" and "Vì vậy không đưa C vào bản gộp." in text and "nền mới + không thêm gì" in text, "too slow with C")

    rows = make({})
    rows[files[3], "L07" + TAIL]["stats"] = {}
    rows[files[5], "L09"].update(status="crash", n=0, wall_ms=119e3)
    text = read(files, rows)[1]
    need("không tìm được khối: 000003." in text and "Chiều dài đo trên 27 file" in text, "a run without a cell")
    need("Các lượt đó: L07s2/000003." in text and "| Chỉ N | 8 | +0.00 ± 0.27 | +0.00 ± 0.00 | 1 |" in text, "which run")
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
