#!/usr/bin/env python3
"""Đọc vòng lọc của đợt 6: 5 khóa cũ D, T, L, N, H và 4 khóa mới P, S, Q, M của bước tìm khối.

    python bench/doc_loc6.py THU_MUC     kết quả của plan_loc6_4cpu, chứa các thư mục runs-* đã mở bằng crypt.sh open
    python bench/doc_loc6.py selftest

Chỉ dùng thư viện chuẩn. Thước đo là chiều dài dải m bộ trước khi nén, như doc_dot4.py. m = số bộ chưa nén của KT
seed 20042 + 1, cùng m cho mọi mã và cả hai seed của một file. Mã có đuôi "2" là cùng mã đó với seed 30042.

Luật viết trước khi có kết quả: "giữ" khi khóa rút ngắn trên 0 và ít nhất 2 lần sai số chuẩn, từ 1 đến 2 lần thì
"xem thêm", còn lại "loại". Sai số chuẩn tính theo file, sau khi lấy trung bình hai seed.
"""
import statistics as st
import sys

sys.dont_write_bytecode = True
from doc_dot3 import bad, opened, wa, whole  # noqa: E402
from doc_dot4 import cell, ends, length, mean_se, panics  # noqa: E402
from doc_loc5 import BASE, MORE, VERSUS, apart  # noqa: E402
from hpfn_lab import LabError, need  # noqa: E402
from tao_plan_loc5 import KEYS as FIVE, SIXTEEN, keys_of  # noqa: E402
from tao_plan_loc6 import KEYS as FOUR, NEW, SEEDS  # noqa: E402

EIGHT = [BASE, *NEW]
CODES = [*SIXTEEN, *MORE, *NEW]
TAILS = dict(zip(SEEDS, ("", "2")))
KEEP_SE, MORE_SE = 2.0, 1.0


def verdict(gain, se):
    if gain <= 0 or gain < MORE_SE * se:
        return "loại"
    return "giữ" if gain >= KEEP_SE * se else "xem thêm"


def row_of(head, v, *tail):
    gain, se = mean_se(v)
    return f"| {head} | {gain:+.2f} | {se:.2f} | {gain / se if se else 0:+.1f} | {' | '.join(map(str, tail))} |"


def effect(size, key):
    codes = SIXTEEN if key in FIVE else EIGHT
    return apart(size, [c for c in codes if key not in keys_of(c)], [c for c in codes if key in keys_of(c)])


def read(files, rows):
    """Returns the verdict per key and the report."""
    whole(files, [c + t for c in CODES for t in TAILS.values()], rows)
    runs = {s: {(f, c): rows[f, c + t] for f in files for c in CODES} for s, t in TAILS.items()}
    found = {(f, c): all(cell(r[f, c]) for r in runs.values()) for f in files for c in CODES}
    used = [f for f in files if all(found[f, c] for c in [*SIXTEEN, *NEW])]
    need(len(used) > 1, "qua it file co khoi tuan hoan")
    sets = {f: cell(runs[SEEDS[0]][f, BASE])["n"] + 1 for f in used}
    each = {s: {f: {c: length(cell(r[f, c]), sets[f]) for c in CODES if found[f, c]} for f in used} for s, r in runs.items()}
    size = {f: {c: st.fmean(each[s][f][c] for s in SEEDS) for c in each[SEEDS[0]][f]} for f in used}
    # Both seeds together decide. Each seed alone is only there to look at.
    parts = {"cả hai": size, **each}

    L = ["# Đợt 6: 9 khóa của bước tìm khối", "",
         f"{len(files)} file, {len(CODES)} mã, seed {' và '.join(map(str, SEEDS))}, {len(files) * len(CODES) * len(SEEDS)} lượt. "
         "Mọi lượt của một file chạy trên cùng một máy. Số dương là ngắn hơn, tức là tốt hơn. "
         f"Sai số chuẩn tính theo {len(used)} file, sau khi lấy trung bình hai seed.", ""]
    if len(used) < len(files):
        L += [f"Bỏ khỏi phần đo chiều dài vì có mã lọc không tìm được khối: {', '.join(f for f in files if f not in used)}.", ""]

    L += ["## Tác dụng của từng khóa", "",
          f"D, T, L, N, H: trung bình 8 mã không có khóa trừ trung bình 8 mã có khóa. {', '.join(FOUR)}: 4 mã trừ 4 mã, "
          f"trong nhóm {', '.join(EIGHT)}.", "",
          f"Luật viết trước: giữ khi trên 0 và ít nhất {KEEP_SE:.0f} lần sai số chuẩn, từ {MORE_SE:.0f} đến {KEEP_SE:.0f} lần thì "
          "xem thêm, còn lại loại.", "",
          "| Khóa | Rút ngắn (mm) | Sai số chuẩn | Tỉ lệ | Kết luận |", "|---|---:|---:|---:|---|"]
    result = {}
    names = {k: f"{k}: {v[0]}" for k, v in {**FIVE, **FOUR}.items()}
    for k, name in names.items():
        v = effect(size, k)
        result[k] = verdict(*mean_se(v))
        L.append(row_of(name, v, result[k]))

    def alone(v):
        gain, se = mean_se(v)
        return f"{gain:+.2f} ± {se:.2f}"
    head = [f"| {{}} | {' | '.join(f'Seed {s}' for s in SEEDS)} |", "|---|" + "---:|" * len(SEEDS)]
    L += ["", "Từng seed, chỉ để xem, không dùng để kết luận (mm ± sai số chuẩn):", "", head[0].format("Khóa"), head[1]]
    L += [f"| {name} | {' | '.join(alone(effect(each[s], k)) for s in SEEDS)} |" for k, name in names.items()]

    def pair(part, new, old):
        return [s[old] - s[new] for s in part.values() if new in s and old in s]
    L += ["", "## So từng đôi mã", "", "| Mã | So với | Khác nhau ở | Seed | Ngắn hơn (mm) | Sai số chuẩn | Tỉ lệ | Số file |",
          "|---|---|---|---|---:|---:|---:|---:|"]
    for new, old, name in VERSUS:
        for tag, part in parts.items():
            v = pair(part, new, old)
            need(len(v) > 1, f"qua it file co khoi cua {new} va {old}")
            L.append(row_of(f"{new} | {old} | {name} | {tag}", v, len(v)))

    L += ["", "## Từng mã, gộp hai seed", "",
          "| Mã | Chiều dài (mm) | Ngắn hơn KT (mm) | Độ dày khối (%) | Hai đầu (mm) | Số bộ | WA (m²) | Lỗi | Giây dài nhất | Swaps | Quits | Số file đo dài |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for c in CODES:
        rs = [r[f, c] for r in runs.values() for f in files]
        have = [f for f in used if found[f, c]]
        cells = ["-"] * 4
        if len(have) > 1:
            both = [(f, cell(r[f, c])) for r in runs.values() for f in have]
            cells = [f"{st.fmean(size[f][c] for f in have):.1f}", "-" if c == BASE else alone(pair(size, c, BASE)),
                     f"{100 * st.fmean(e['density'] for _, e in both):.2f}", f"{st.fmean(ends(e, sets[f]) for f, e in both):.1f}"]
        seen = [e for e in map(cell, rs) if e]
        middle = [f"{st.median(e[k] for e in seen):.0f}" if seen else "-" for k in ("swaps", "quits")]
        L.append(f"| {c} | {' | '.join(cells)} | {sum(r['n'] for r in rs)} | {sum(map(wa, rs)):.3f} | {sum(map(bad, rs))} | "
                 f"{max(r['wall_ms'] for r in rs) / 1000:.1f} | {' | '.join(middle)} | {len(have)} |")
    L += ["", f"Chiều dài, độ dày và hai đầu là trung bình theo file. Số bộ, WA và lỗi cộng cả {len(files) * len(SEEDS)} lượt của mã. "
          "Swaps và quits là giá trị giữa của các lượt.", "",
          *(f"**{word.capitalize()}: {', '.join(k for k in names if result[k] == word) or 'không khóa nào'}.**  "
            for word in ("giữ", "xem thêm", "loại"))]
    return result, "\n".join(L)


def selftest():
    files = [f"{i:06}" for i in range(28)]
    need(len(CODES) == 26 and all(sum(k in keys_of(c) for c in SIXTEEN) == 8 for k in FIVE), "each old key is in 8 codes")
    need(all(sum(k in keys_of(c) for c in EIGHT) == 4 for k in FOUR) and not set(FIVE) & set(FOUR), "each new key is in 4 codes")
    need([verdict(*x) for x in ((2, 1), (1.99, 1), (1, 1), (0.99, 1), (0, 0), (-5, 1), (3, 0))]
         == ["giữ", "xem thêm", "xem thêm", "loại", "loại", "loại", "giữ"], "limits of the rule")

    def make(gain, second=None, n=(17, 17), spread=2.0, **more):
        """gain: millimetres per key, second: the same for the second seed. The gain of a file moves by up to `spread`."""
        rows = {}
        for s, (tail, gains) in enumerate(zip(TAILS.values(), (gain, gain if second is None else second))):
            for i, f in enumerate(files):
                for c in CODES:
                    keys = "" if c in MORE else keys_of(c)
                    short = sum(gains.get(k, 0) + spread * ((i % 7) - 3) / 3 for k in keys)
                    rows[f, c + tail] = dict(status="ok", n=n[s], wa_mm2=5e5, host_id="x", wall_ms=106e3, stats=dict(period=[
                        dict(period_mm=600 - short / 9, density=0.88, ends_mm=[10.0, 30.0], n=n[s], swaps=300 + s, quits=7 * ("Q" in keys))]))
                    rows[f, c + tail].update(more.get(c + tail, {}))
        return rows

    result, text = read(files, make(dict(D=5, T=0.2, L=0.3, N=-3, P=4, S=0.4, M=-1)))
    need(result == dict(D="giữ", T="loại", L="xem thêm", N="loại", H="loại", P="giữ", S="xem thêm", Q="loại", M="loại"), "verdicts")
    need("| D: cắt hai bên | +5.00 | 0.26 | +19.5 | giữ |" in text and "| M: nửa số mẫu | -1.00 | 0.26 | -3.9 | loại |" in text, "effects")
    need("**Giữ: D, P.**" in text and "**Xem thêm: L, S.**" in text and "**Loại: T, N, H, Q, M.**" in text, "last lines")
    need("| KDT | 5414.8 | +5.20 ± 0.51 | 88.00 | 20.0 | 952 | 28.000 | 0 | 106.0 | 300 | 0 | 28 |" in text, "row of an old code")
    need("| KPQ | 5416.0 | +4.00 ± 0.51 | 88.00 | 20.0 | 952 | 28.000 | 0 | 106.0 | 300 | 7 | 28 |" in text, "row of a new code")
    need("| KT | 5420.0 | - |" in text and "1456 lượt" in text, "row of the base")

    # The mean of both seeds decides, with the sets of the first seed for both.
    result, text = read(files, make(dict(D=6, P=3), dict(D=2, P=-3), n=(17, 16)))
    need("| D: cắt hai bên | +4.00 |" in text and "| D: cắt hai bên | +6.00 ± 0.26 | +2.00 ± 0.26 |" in text, "two seeds")
    need(result["P"] == "loại" and "| P: 50 vòng không tiến bộ | +3.00 ± 0.26 | -3.00 ± 0.26 |" in text, "seeds that disagree")
    need("| KT | 5420.0 |" in text and "| KT | 5140.0 |" in read(files, make({}, n=(16, 17)))[1], "sets of the first seed")

    slow = dict(stats=dict(period=[dict(period_mm=601, density=0.87, ends_mm=[10.0, 30.0], n=17, swaps=1, quits=0)]))
    text = read(files, make({}, KT0=slow, KT02=slow, GT2=slow))[1]
    need("| KT | KT0 | PGO | cả hai | +9.00 |" in text and "| GV | GT | khối đầu tiên từ viên 1 bộ | cả hai | +4.50 |" in text
         and "| GT | KT | có viên trước khối | 30042 | -9.00 |" in text, "pairs of codes")

    rows = make({})
    rows[files[3], "KSQ2"]["stats"], rows[files[4], "GT"]["stats"] = {}, dict(period=[])
    rows[files[5], "KTH2"].update(status="crash", wall_ms=119e3)
    text = read(files, rows)[1]
    need("không tìm được khối: 000003." in text and "theo 27 file" in text
         and "| khối đầu tiên từ viên 1 bộ | 20042 | +0.00 | 0.00 | +0.0 | 26 |" in text, "runs without a cell")
    need("| 952 | 28.000 | 1 | 119.0 | 300 | 0 | 27 |" in text, "faults and times")
    for change in (lambda r: r.pop((files[3], "GV2")), lambda r: r[files[3], "KPM2"].update(host_id="y")):
        rows = make({})
        change(rows)
        try:
            read(files, rows)
        except LabError:
            continue
        raise LabError("a missing run or two machines for one file were accepted")
    print("doc_loc6.py: tu kiem tra dat")


def main(a):
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if a == ["selftest"]:
            selftest()
        elif len(a) == 1:
            plan, files, _, rows = opened(a[0])
            need(plan["protocol"] == "hpfn-dot6-loc", f"{a[0]} la ket qua cua {plan['protocol']}, khong phai plan_loc6_4cpu")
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
