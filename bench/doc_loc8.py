#!/usr/bin/env python3
"""Đọc đợt 8: mọi tổ hợp của 7 thứ A C F J K L N trên nền mới (tao_plan_loc8.py).

    python bench/doc_loc8.py [--out TEP.md] LOGS [LOGS ...]     1 đến 4 tệp logs.tar.gz, mỗi tệp một seed
    python bench/doc_loc8.py selftest

Chỉ dùng thư viện chuẩn. Không có --out thì in ra màn hình. Luật viết trước khi có kết quả, đầy đủ ở docs/luat_doc_dot8.md:

    từng thứ   lợi trung bình trên 64 cặp mã: từ 3 lần sai số chuẩn thì giữ, từ 2 thì xem thêm, còn lại loại
    từng cặp   từ +3,3 lần sai số thì hợp nhau, từ -3,3 thì giẫm chân. Bộ ba cũng vậy
    bộ         lập mô hình từ 7 thứ và các cặp, bộ ba vượt mức 3,3, lấy bộ có số đoán cao nhất, rồi bỏ dần thứ yếu nhất tới khi
               thứ nào cũng từ 2 lần sai số (BỘ CHỐT) hoặc từ 3 lần (BỘ CHẮC)

Chỉ kết luận khi đủ cả 4 seed. Thước chính là chiều dài dải m bộ trước khi nén, m = số bộ chưa nén của X0 ở seed nhỏ nhất + 1.
Số bộ chỉ để đối chiếu. Sai số chuẩn tính theo file, sau khi lấy trung bình các seed.
"""
import contextlib
import io
import json
import math
import statistics as st
import sys
import tarfile
import tempfile
import zlib
from itertools import combinations
from math import prod
from operator import mul
from pathlib import Path, PurePosixPath

sys.dont_write_bytecode = True
from doc_dot3 import bad, wa, whole  # noqa: E402
from doc_dot4 import cell, length, mean_se  # noqa: E402
from hpfn_lab import LabError, need, resolved  # noqa: E402
from tao_plan_loc7 import THINGS  # noqa: E402
from tao_plan_loc8 import FULL, NONE, SEEDS, code_of, make, sets as subsets  # noqa: E402

KEYS = "ACFJKLN"
SETS = ["".join(c) for k in range(len(KEYS) + 1) for c in combinations(KEYS, k)]  # 128 tập con, tập rỗng đứng đầu
KEEP, SURE, JOINT = 2.0, 3.0, 3.3

GRID = {code_of(k): k for k in SETS}
CODES = ["KT", "KF", *GRID]
PROTOCOL, N_FILES = "hpfn-dot8-tohop", 128
MAX_WALL_S, MAX_LOST, KT_SETS, BEATS = 118.0, 1 / 1000, (2490, 2520), 3.5
VERSUS = [("KF", "KT", "tăng tốc"), (NONE, "KF", "mảnh lớn trước"), (NONE, "KT", "tăng tốc và mảnh lớn trước"), (FULL, NONE, "đủ 7 thứ")]
WAIT = "chưa đủ seed"


def sign(part, keys):
    """+1 hoặc -1: tích của (+1 nếu có thứ đó, -1 nếu không) trên các thứ trong `part`."""
    return prod(1 if t in keys else -1 for t in part)


SIGN = {p: [sign(p, k) for k in SETS] for p in SETS}


def ratio(v):
    gain, se = mean_se(v)
    return gain / se if se else math.copysign(1e9, gain) if gain else 0.0


def contrasts(gain):
    """gain[file][keys]: số mm ngắn hơn, đã lấy trung bình các seed. Trả về c[part] = danh sách, mỗi file một số."""
    rows = [[g[k] for k in SETS] for g in gain.values()]
    # Làm tròn, nếu không thì các mã bằng nhau sẽ lệch ở chữ số cuối.
    return {p: [round(sum(map(mul, s, r)) / len(SETS), 9) + 0.0 for r in rows] for p, s in SIGN.items()}


def model(c):
    """Cả 7 thứ, thêm cặp nào và bộ ba nào có tác dụng chung từ JOINT lần sai số trở lên."""
    return [p for p in SETS if len(p) == 1 or len(p) in (2, 3) and abs(ratio(c[p])) >= JOINT]


def given(c, used, t, rest):
    """Lợi của t khi các thứ `rest` đang bật và các thứ khác tắt, mỗi file một số (mm)."""
    parts = [(c[p], 2 * sign(p.replace(t, ""), rest)) for p in used if t in p]
    return [sum(s * v[i] for v, s in parts) for i in range(len(c[""]))]


def choose(c, used, banned="", least=KEEP):
    """Bộ có số đoán cao nhất, rồi bỏ dần thứ yếu nhất tới khi thứ nào còn lại cũng đạt `least` lần sai số."""
    guess = {k: sum(st.fmean(c[p]) * sign(p, k) for p in used) for k in SETS if not set(k) & set(banned)}
    keys, dropped = max(guess, key=lambda k: (round(guess[k], 6), -len(k))), []
    while keys:
        each = {t: ratio(given(c, used, t, keys.replace(t, ""))) for t in keys}
        weak = min(keys, key=each.get)
        if each[weak] >= least:
            break
        dropped.append((weak, each[weak]))
        keys = keys.replace(weak, "")
    return keys, dropped, guess


def opened_tar(path):
    """Plan, các lượt và các lượt có luồng bị sập, đọc thẳng từ logs.tar.gz, không bung ra đĩa."""
    plans, rows, fell = {}, {}, []
    with tarfile.open(path, "r|gz") as tar:
        for m in tar:
            parts = PurePosixPath(m.name).parts
            if not m.isfile() or ".interrupted" in parts[-2]:
                continue
            if parts[-1] == "meta.json":
                meta = json.load(tar.extractfile(m))
                plans[meta["plan_sha256"]] = meta["plan"]
            elif parts[-1] == "row.json":
                r = json.load(tar.extractfile(m))
                key = r["file"], r["code"]
                need(key not in rows, f"{path}: trung luot {key}")
                rows[key] = r
            elif parts[-1] == "stderr.txt" and b"panicked at" in tar.extractfile(m).read():
                fell.append(f"{parts[-3]}/{parts[-2]}")
    need(len(plans) == 1, f"{path}: can dung mot plan, thay {len(plans)}")
    plan = next(iter(plans.values()))
    need({r["plan_sha256"] for r in rows.values()} == set(plans), f"{path}: co luot cua plan khac")
    return plan, rows, fell


def checked(name, plan, rows, n_files):
    """The seed of one run, after all checks that need no other run."""
    need(plan.get("protocol") == PROTOCOL, f"{name}: protocol la {plan.get('protocol')}, khong phai {PROTOCOL}")
    files, codes = [f["id"] for f in plan["files"]], [c["id"] for c in plan["codes"]]
    need(sorted(codes) == sorted(CODES), f"{name}: plan khong dung {len(CODES)} ma cua dot 8")
    need(len(set(files)) == len(files) == n_files, f"{name}: plan co {len(files)} file, can {n_files}")
    try:
        whole(files, CODES, rows)
    except LabError as e:
        raise LabError(f"{name}: {e}") from None
    need(len(rows) == len(files) * len(CODES), f"{name}: co luot ngoai plan")
    seed = plan["common_config"].get("seed")
    need(seed in SEEDS.values(), f"{name}: seed {seed} khong phai cua dot 8")
    return seed


def joined(logs, n_files):
    """Plan, rows and panics by seed, in the order of the seeds."""
    runs = {}
    for name, plan, rows, fell in logs:
        seed = checked(name, plan, rows, n_files)
        need(seed not in runs, f"{name}: seed {seed} da co o mot tep khac. Mot plan da chay hai lan?")
        runs[seed] = plan, rows, fell
    runs = dict(sorted(runs.items()))

    def setup(plan):
        return [f["id"] for f in plan["files"]], {c["id"]: (c["exe"], {**resolved(plan, c), "seed": 0}) for c in plan["codes"]}
    files, codes = setup(runs[min(runs)][0])
    for seed, (plan, _, _) in runs.items():
        files_, codes_ = setup(plan)
        need(files_ == files, f"seed {seed}: danh sach file khac seed {min(runs)}")
        differ = [c for c in CODES if codes_[c] != codes[c]]
        need(not differ, f"seed {seed}: cau hinh khac seed {min(runs)} o {', '.join(differ[:5])}")
    return runs


def diff(value, a, b):
    """How much more code a has than code b, per file."""
    # Rounded, or codes with equal lengths would differ by the last digit of a float.
    return [round(v[a] - v[b], 6) + 0.0 for v in value.values()]


def by_keys(value):
    return {f: {k: v[c] for c, k in GRID.items()} for f, v in value.items()}


def told_by(c, used, keys):
    """What the model says that these things gain together, per file."""
    parts = [(c[p], sign(p, keys) - sign(p, "")) for p in used]
    return [sum(s * v[i] for v, s in parts) for i in range(len(c[""]))]


def decide(gain, sets, banned):
    """Steps 1 to 5 of the rule for the best set."""
    c = contrasts(by_keys(gain))
    used = model(c)
    best, dropped, guess = choose(c, used, banned)
    sure, dropped_sure, _ = choose(c, used, banned, SURE)
    fewer = diff(sets, code_of(best), code_of(sure))
    return dict(c=c, used=used, best=best, sure=sure, dropped=dropped, dropped_sure=dropped_sure, guess=guess, fewer=fewer,
                answer=sure if ratio(fewer) <= -KEEP else best)


def thing_word(r):
    return "giữ" if r >= SURE else "xem thêm" if r >= KEEP else "loại"


def joint_word(r):
    return "hợp nhau" if r >= JOINT else "giẫm chân" if r <= -JOINT else "chưa thấy vướng"


def pm(v, times=1):
    gain, se = mean_se(v)
    return f"{times * gain:+.2f} ± {times * se:.2f}"


def places(some):
    return ", ".join(f"{c}/{f} seed {s}" for s, f, c in some) or "không có"


def read(logs, n_files=N_FILES, kt_sets=KT_SETS):
    """logs: name, plan, rows and panics of one to four runs, one seed each. Returns what was decided and the report."""
    runs = joined(logs, n_files)
    files = [f["id"] for f in next(iter(runs.values()))[0]["files"]]
    rows = {s: r for s, (_, r, _) in runs.items()}
    done = len(rows) == len(SEEDS)
    everything = [(s, f, c) for s in rows for f in files for c in CODES]
    lost = [(s, f, c) for s, f, c in everything if not cell(rows[s][f, c])]
    out = {f for _, f, _ in lost}
    used = [f for f in files if f not in out]
    need(len(used) > 1, "qua it file co khoi tuan hoan")
    m = {f: cell(rows[min(rows)][f, NONE])["n"] + 1 for f in used}
    # Two measures, per file and code. More is better in both: millimetres shorter, and sets for 1000 files.
    each = {s: {f: {c: -length(cell(r[f, c]), m[f]) for c in CODES} for f in used} for s, r in rows.items()}
    each_sets = {s: {f: {c: 1000 * r[f, c]["n"] for c in CODES} for f in files} for s, r in rows.items()}
    gain = {f: {c: st.fmean(each[s][f][c] for s in rows) for c in CODES} for f in used}
    sets = {f: {c: st.fmean(each_sets[s][f][c] for s in rows) for c in CODES} for f in files}

    # What stops a thing or a conclusion comes before the choice.
    slow = [(s, f, c) for s, f, c in everything if rows[s][f, c]["wall_ms"] > 1000 * MAX_WALL_S]
    slow_c = [x for x in slow if "C" in GRID.get(x[2], "")]
    lost_n = [x for x in lost if "N" in GRID.get(x[2], "")]
    n_runs = sum("N" in k for k in SETS) * len(files) * len(rows)
    banned = "C" * bool(slow_c) + "N" * (len(lost_n) / n_runs > MAX_LOST)
    d = decide(gain, sets, banned)
    c, answer = d["c"], code_of(d["answer"])
    best, sure = code_of(d["best"]), code_of(d["sure"])
    faults = [x for x in everything if x[2] in (best, sure) and bad(rows[x[0]][x[1], x[2]])]
    guess = {k: told_by(c, d["used"], k) for k in SETS}
    gap = [round(a - b, 6) + 0.0 for a, b in zip(diff(gain, answer, NONE), guess[d["answer"]])]
    off = abs(ratio(gap)) >= JOINT
    ahead = [(k, r) for k in GRID if (r := ratio(diff(gain, k, answer))) >= BEATS]
    kt = {s: sum(r[f, "KT"]["n"] for f in files) for s, r in rows.items()}
    kt_off = [s for s, n in kt.items() if not kt_sets[0] <= n <= kt_sets[1]]
    result = dict(d, banned=banned, faults=faults, off=off, ahead=ahead, kt_off=kt_off, files=len(used),
                  final=answer if done and not faults and not off else None)

    seeds = ", ".join(map(str, rows))
    L = [] if done else [f"**Mới có {len(rows)}/{len(SEEDS)} seed: chỉ để xem, chưa kết luận.**", ""]
    L += ["# Đợt 8: mọi tổ hợp của 7 thứ", "",
          f"{len(files)} file, {len(CODES)} mã, seed {seeds}, {f'{len(everything):,}'.replace(',', '.')} lượt. Mọi lượt của một file và "
          "một seed chạy trên cùng một máy. Số dương là tốt hơn: ngắn hơn, hoặc nhiều bộ hơn. "
          f"Chiều dài đo trên {len(used)} file, số bộ trên cả {len(files)} file. Sau dấu ± là sai số chuẩn theo file.", "",
          "Luật ở docs/luat_doc_dot8.md, viết trước khi có kết quả.", ""]
    if out:
        L += [f"Bỏ khỏi phần đo chiều dài vì có lượt không ra khối: {', '.join(f for f in files if f in out)}. Các lượt đó ở mục 8.", ""]

    L += ["## 1. Kết luận", ""]
    if not done:
        L.append(f"BỘ CHỐT: {WAIT}. BỘ CHẮC: {WAIT}.")
    else:
        if faults:
            L += [f"**Có lượt lỗi, chưa kết luận:** {places(faults)}.", ""]
        if off:
            L += [f"**Mô hình lệch số đo, chưa kết luận.** Lệch {pm(gap)} mm, {ratio(gap):+.1f} lần sai số. Xem mục 5.", ""]
        if result["final"]:
            why = "BỘ CHỐT" if answer == best else f"BỘ CHẮC, vì số bộ của BỘ CHỐT kém nó {-ratio(d['fewer']):.1f} lần sai số"
            L += [f"**Chọn: {answer}** ({why}).", ""]
        if not off:
            L += ["| Bộ | Mã | Ngắn hơn X0 (mm) | Ngắn hơn KT (mm) | Số bộ thêm so X0 / 1.000 file | Số bộ thêm so KT / 1.000 file |",
                  "|---|---|---:|---:|---:|---:|"]
            L += [f"| {name} | {k} | " + " | ".join(pm(diff(v, k, old)) for v in (gain, sets) for old in (NONE, "KT")) + " |"
                  for name, k in (("BỘ CHỐT", best), ("BỘ CHẮC", sure))]
            L += ["", "Đây là số đo thẳng. Số của bộ được chọn thường cao hơn thực lực một chút, vì đã chọn thứ đo ra tốt."]
    L += ["", f"- Số seed đã đọc: {len(rows)}/{len(SEEDS)} ({seeds}).",
          "- C: " + (f"**cấm C**, vì mã chứa C có lượt quá {MAX_WALL_S:.0f} giây: {places(slow_c)}." if slow_c else
                     f"không cấm. Không lượt nào của mã chứa C quá {MAX_WALL_S:.0f} giây."),
          f"- N: {'**cấm N**' if 'N' in banned else 'không cấm'}. {len(lost_n)}/{n_runs} lượt của mã chứa N không ra khối, mức cấm là trên 1 phần 1.000.",
          f"- Tổng số bộ của KT theo từng seed: {', '.join(map(str, kt.values()))}, cho phép {kt_sets[0]} đến {kt_sets[1]}."
          + (f" **Mốc lệch ở seed {', '.join(map(str, kt_off))}, cần xem lại máy hoặc bản dựng.**" if kt_off else "")]
    if done:
        L.append(f"- Lượt lỗi ở BỘ CHỐT và BỘ CHẮC: {len(faults) or 'không có'}.")

    L += ["", "## 2. Từng thứ", "",
          "Lợi trung bình là 64 mã có trừ 64 mã không có. Kết luận theo tỉ lệ của nó: từ 3 lần sai số thì giữ, từ 2 đến dưới 3 thì xem "
          "thêm, còn lại loại.", "",
          "| Thứ | Lợi trung bình (mm) | Tỉ lệ | Số bộ thêm / 1.000 file | Chạy lẻ (mm) | Khi đã đủ 6 thứ kia (mm) | Kết luận |",
          "|---|---:|---:|---:|---:|---:|---|"]
    c_sets = contrasts(by_keys(sets))
    L += [f"| {t}: {THINGS[t][0]} | {pm(c[t], 2)} | {ratio(c[t]):+.1f} | {pm(c_sets[t], 2)} | {pm(diff(gain, code_of(t), NONE))} | "
          f"{pm(diff(gain, FULL, code_of(KEYS.replace(t, ''))))} | {thing_word(ratio(c[t])) if done else WAIT} |" for t in KEYS]
    L += ["", "Hai cột chạy lẻ và khi đã đủ 6 thứ kia chỉ so một mã với một mã, nên sai số khoảng 2 mm trở lên. Không dùng để kết luận."]

    L += ["", "## 3. Từng cặp", "",
          "Bốn cột lợi (mm) là trung bình trên 32 cặp mã. T = lợi của thứ đầu khi có thứ sau trừ lợi của nó khi không có thứ sau. T bằng "
          "hai lần số trong bảng cặp của đợt 7.", "",
          "| Cặp ab | a khi không b | a khi có b | b khi không a | b khi có a | T (mm) | Tỉ lệ | Kết luận |", "|---|---:|---:|---:|---:|---:|---:|---|"]
    for p in sorted((p for p in SETS if len(p) == 2), key=lambda p: -abs(ratio(c[p]))):
        four = [f"{2 * (st.fmean(c[t]) + s * st.fmean(c[p])):+.2f}" for t in p for s in (-1, 1)]
        L.append(f"| {p} | {' | '.join(four)} | {pm(c[p], 4)} | {ratio(c[p]):+.1f} | {joint_word(ratio(c[p])) if done else WAIT} |")

    L += ["", "## 4. Bộ ba", "", f"Các bộ ba có tác dụng chung từ {JOINT} lần sai số trở lên, trong 35 bộ:", ""]
    three = [p for p in SETS if len(p) == 3 and abs(ratio(c[p])) >= JOINT]
    L += ["| Bộ ba | Tác dụng chung (mm) | Tỉ lệ | Kết luận |", "|---|---:|---:|---|"] if three else ["Không có."]
    L += [f"| {p} | {pm(c[p], 8)} | {ratio(c[p]):+.1f} | {joint_word(ratio(c[p])) if done else WAIT} |" for p in three]

    L += ["", "## 5. Cách ra bộ chốt", ""]
    if done:
        top = max(d["guess"], key=lambda k: (round(d["guess"][k], 6), -len(k)))

        def gone(dropped):
            return ", ".join(f"{t} ({r:+.2f} lần sai số)" for t, r in dropped) or "không thứ nào"
        L += [f"1. Vào mô hình, ngoài 7 thứ: {', '.join(p for p in d['used'] if len(p) > 1) or 'không cặp nào, không bộ ba nào'}.",
              f"2. Bộ có số đoán cao nhất{f' khi cấm {banned}' if banned else ''}: {code_of(top)}, đoán ngắn hơn X0 {st.fmean(guess[top]):.2f} mm.",
              f"3. Bỏ dần ở mức {KEEP:.0f} lần: {gone(d['dropped'])}. BỘ CHỐT: {best}.",
              f"4. Bỏ dần ở mức {SURE:.0f} lần: {gone(d['dropped_sure'])}. BỘ CHẮC: {sure}.",
              f"5. Số bộ đo thẳng của BỘ CHỐT so BỘ CHẮC: {pm(d['fewer'])} / 1.000 file, {ratio(d['fewer']):+.1f} lần sai số. Dùng "
              f"{'BỘ CHẮC' if answer != best else 'BỘ CHỐT'}.", ""]
        if d["best"]:
            L += ["Lợi của từng thứ trong BỘ CHỐT khi đặt cạnh các thứ còn lại, theo mô hình:", "", "| Thứ | Lợi (mm) | Tỉ lệ |", "|---|---:|---:|"]
            for t in d["best"]:
                v = given(c, d["used"], t, d["best"].replace(t, ""))
                L.append(f"| {t} | {pm(v)} | {ratio(v):+.1f} |")
            L.append("")
        L += [f"Đối chiếu {answer} với số đo thẳng, so X0: đo {pm(diff(gain, answer, NONE))} mm, mô hình đoán {st.fmean(guess[d['answer']]):+.2f} mm, "
              f"lệch {pm(gap)} mm, {ratio(gap):+.1f} lần sai số. {'**Mô hình lệch số đo, chưa kết luận.**' if off else f'Dưới {JOINT} lần nên coi là khớp.'}", "",
              f"Mã có lợi đo thẳng hơn {answer} từ {BEATS} lần sai số: "
              + (", ".join(f"{k} ({r:+.1f})" for k, r in ahead) + ". **Cần xem lại**, không tự đổi bộ." if ahead else "không có.")]
    else:
        L.append(f"{WAIT.capitalize()}.")

    L += ["", "## 6. 128 mã", "", "**Không chọn mã theo thứ hạng này.** Mã đứng đầu 128 mã luôn được may mắn đẩy lên. "
          f"Tổng số bộ, WA và lỗi cộng cả {len(files) * len(rows)} lượt của mã.", "",
          "| Mã | Thứ bật | Đo thẳng so X0 (mm) | Mô hình đoán (mm) | Số bộ so X0 / 1.000 file | Tổng số bộ | WA (m²) | Lỗi | Giây dài nhất |",
          "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for k in sorted(GRID, key=lambda k: -st.fmean(diff(gain, k, NONE))):
        rs = [r[f, k] for r in rows.values() for f in files]
        L.append(f"| {k} | {' '.join(GRID[k]) or '-'} | {pm(diff(gain, k, NONE))} | {st.fmean(guess[GRID[k]]):+.2f} | {pm(diff(sets, k, NONE))} | "
                 f"{sum(r['n'] for r in rs)} | {sum(map(wa, rs)):.3f} | {sum(map(bad, rs))} | {max(r['wall_ms'] for r in rs) / 1000:.1f} |")

    L += ["", "## 7. Mốc", "", "| Mã | So với | Khác nhau ở | Rút ngắn (mm) | Tỉ lệ | Số bộ thêm / 1.000 file |", "|---|---|---|---:|---:|---:|"]
    L += [f"| {new} | {old} | {name} | {pm(diff(gain, new, old))} | {ratio(diff(gain, new, old)):+.1f} | {pm(diff(sets, new, old))} |"
          for new, old, name in VERSUS + [(best, "KT", "BỘ CHỐT")] * (done and not off)]
    if not done:
        L += ["", f"BỘ CHỐT so KT: {WAIT}."]

    L += ["", "## 8. Chỉ để xem", "", "Không số nào dưới đây dùng để kết luận.", "", "Lợi trung bình của từng thứ (mm), bộ mà luật chọn ra nếu chỉ "
          "đọc riêng seed đó, và tổng số bộ của ba mốc:", "",
          f"| Seed | {' | '.join(KEYS)} | Bộ | KT | KF | X0 |", "|---|" + "---:|" * len(KEYS) + "---|---:|---:|---:|"]
    for s, r in rows.items():
        one = decide(each[s], each_sets[s], banned)
        L.append(f"| {s} | {' | '.join(pm(one['c'][t], 2) for t in KEYS)} | {code_of(one['answer']) if done else WAIT} | "
                 f"{' | '.join(str(sum(r[f, k]['n'] for f in files)) for k in ('KT', 'KF', NONE))} |")
    fell = [f"{x} seed {s}" for s, (_, _, some) in runs.items() for x in some]
    L += ["", f"- Lượt có luồng bị sập: {', '.join(fell) or 'không có'}.", f"- Lượt không ra khối: {places(lost)}.",
          f"- Lượt lỗi ở mọi mã: {places([x for x in everything if bad(rows[x[0]][x[1], x[2]])])}.",
          f"- Lượt quá {MAX_WALL_S:.0f} giây ở mọi mã: {places(slow)}."]
    return result, "\n".join(L) + "\n"


def selftest():
    need(SETS == subsets() and len(GRID) == 128, "the same 128 codes as in the plans")
    names = [f"{i:06}" for i in range(28)]
    one = dict(A=3, C=2.5, F=1.5, J=21, K=13, L=0.5, N=3)
    pairs = dict(JK=-14, CL=5)
    plain = dict(A=3, F=0.65, J=5)

    def shorter(i, keys, one, more):
        """Millimetres that these things gain in file number i: `one` per thing, `more` where all things of a group are on."""
        wave = 2 * ((i % 7) - 3) / 3
        return sum(one.get(t, 0) + wave for t in keys) + sum(v for p, v in more.items() if set(p) <= set(keys))

    # The core, on numbers that need no runs.
    for number, one_, more, limits, *want in (
            (1, one, pairs, {}, "ACFJLN", [], ["CL", "JK"]),
            (2, dict.fromkeys(KEYS, -1), {}, {}, "", [], []),
            (3, dict(A=3, C=9, J=5), {}, dict(banned="C"), "AJ", [], []),
            (4, dict(A=3, C=9, J=5), {}, {}, "ACJ", [], []),
            (5, dict(A=3, J=5), dict(AJN=8), {}, "AJN", [], ["AJ", "AN", "JN", "AJN"]),
            (6, plain, {}, {}, "AFJ", [], []),
            (7, plain, {}, dict(least=SURE), "AJ", [("F", 2.53)], []),
            (8, dict(A=3, F=0.4, J=5), {}, {}, "AJ", [("F", 1.56)], [])):
        c = contrasts({f: {k: -5400 + shorter(i, k, one_, more) for k in SETS} for i, f in enumerate(names)})
        used = model(c)
        keys, dropped, guess = choose(c, used, **limits)
        got = [keys, [(t, round(r, 2)) for t, r in dropped], [p for p in used if len(p) > 1]]
        need(got == want, f"case {number}: {got}")
        if number == 1:
            need([pm(c[t], 2) for t in KEYS] == [f"{x:+.2f} ± 0.26" for x in (3, 5, 1.5, 14, 6, 3, 3)], "mean gains")
            need(pm(c["JK"], 4) == "-14.00 ± 0.00" and pm(c["CL"], 4) == "+5.00 ± 0.00", "pairs")
            need([round(st.fmean(given(c, used, "K", x)), 6) for x in ("ACFJLN", "ACFLN")] == [-1, 13], "K next to J and without it")
            need(round(guess["ACFJLN"] - guess[""], 6) == 36.5, "what the model says of the best set")
        if number == 5:
            need(pm(c["AJN"], 8) == "+8.00 ± 0.00", "three things")

    def logs(one=one, more=pairs, ids=names, n=lambda i, c: 17):
        """Four runs with the plans of the study. The gain of A differs by seed, and its mean is the given one."""
        out = []
        for j, part in enumerate(SEEDS):
            plan = make(part)
            plan["files"] = [dict(id=f) for f in ids]
            rows = {}
            for i, f in enumerate(ids):
                for c in CODES:
                    keys = GRID.get(c, "")
                    short = shorter(i, keys, one, more) + (j - 1.5) * ("A" in keys) - dict(KT=20, KF=8).get(c, 0)
                    # Only X0 of the first seed sets the number of sets for the length.
                    rows[f, c] = dict(file=f, code=c, status="ok", n=n(i, c), wa_mm2=5e5, host_id=f, wall_ms=106e3, stats=dict(period=[
                        dict(period_mm=600 - short / 9, density=0.88, ends_mm=[10.0, 30.0], n=20 if j and c == NONE else 17)]))
            out.append((f"tep {part}", plan, rows, []))
        return out

    def small(some, **more):
        return read(some, **{"n_files": len(names), "kt_sets": (476, 476), **more})

    # All four seeds, in any order.
    some = logs()
    some[1][3].append("000004/XAC")
    d, text = small(some[::-1])
    need(d["final"] == "XACFJLN" and not d["banned"] and not d["ahead"] and text.startswith("# Đợt 8"), f"the best set {d['final']}")
    need([x[:5] for x in text.split("\n") if x.startswith("## ")] == [f"## {i}." for i in range(1, 9)], "eight parts")
    for line in ("14.560 lượt", "**Chọn: XACFJLN** (BỘ CHỐT).", "Số seed đã đọc: 4/4 (70042, 80042, 90042, 100042)",
                 "| BỘ CHỐT | XACFJLN | +36.50 ± 1.54 | +56.50 ± 1.54 | +0.00 ± 0.00 | +0.00 ± 0.00 |",
                 "| K: giảm phạt nhanh hơn (0,9 thay vì 0,95) | +6.00 ± 0.26 | +23.4 | +0.00 ± 0.00 | +13.00 ± 0.26 | -1.00 ± 0.26 | giữ |",
                 "| JK | +21.00 | +7.00 | +13.00 | -1.00 | -14.00 ± 0.00 |", "| CL | +2.50 | +7.50 | +0.50 | +5.50 | +5.00 ± 0.00 |",
                 "ngoài 7 thứ: CL, JK.", "| X0 | KT | tăng tốc và mảnh lớn trước | +20.00 ± 0.00 |", "| XACFJKLN | X0 | đủ 7 thứ | +35.50 ±",
                 "| XACFJLN | KT | BỘ CHỐT | +56.50 ±", "| XACFJLN | A C F J L N | +36.50 ± 1.54 | +36.50 | +0.00 ± 0.00 | 1904 | 56.000 | 0 | 106.0 |",
                 "| 70042 | +1.50 ± 0.26 |", "| 100042 | +4.50 ± 0.26 |", "Lượt có luồng bị sập: 000004/XAC seed 80042."):
        need(line in text, f"the report lacks: {line}")
    need(sum(x.startswith("| X") and " A " not in x[:4] for x in text.split("## 6.")[1].split("## 7.")[0].split("\n")) == 128, "128 codes")
    need(text.split("## 3.")[1].split("## 4.")[0].count("chưa thấy vướng |") == 19, "21 pairs")

    # Fewer seeds conclude nothing and name no set.
    for k in (1, 3):
        d, text = small(some[:k])
        need(text.startswith(f"**Mới có {k}/4 seed: chỉ để xem, chưa kết luận.**") and d["final"] is None, f"{k} of 4 seeds")
        need("BỘ CHỐT: chưa đủ seed" in text and not any("X" in x.replace("X0", "") for x in text.split("\n") if "BỘ" in x), "no name of a set")
        need(all(x not in text for x in ("| giữ |", "| hợp nhau |", "| giẫm chân |", "Chọn:")), "no verdicts")

    # Wrong data stops the reading.
    def refused(change, word):
        some = logs()
        some = change(some) or some
        try:
            small(some)
        except LabError as e:
            need(word in str(e), f"{word}: {e}")
            return
        raise LabError(f"accepted: {word}")

    def other(c, **new):
        c["config"] = {**c["config"], **new}
    refused(lambda x: [x[0], x[1], x[0]], "hai lan")
    refused(lambda x: x[2][2].pop(("000003", "XCF")) and None, "tep c: thieu 1 luot")
    refused(lambda x: x[2][2]["000003", "XCF"].update(host_id="y"), "nhieu may: 000003")
    refused(lambda x: x[1][1].update(protocol="hpfn-dot7-loc"), "protocol la hpfn-dot7-loc")
    refused(lambda x: other(next(c for c in x[3][1]["codes"] if c["id"] == "XCF"), stop_s=113.0), "seed 100042: cau hinh khac seed 70042 o XCF")
    refused(lambda x: x[1][1]["common_config"].update(seed=50042), "seed 50042 khong phai")
    refused(lambda x: x[1][2].update({("000003", "L00"): {}}), "luot ngoai plan")
    refused(lambda x: x[1][1]["codes"].pop() and None, "130 ma")
    refused(lambda x: x[1][1]["files"].pop() and None, "27 file")

    # A thing that must not be chosen.
    some = logs()
    some[2][2]["000005", "XAC"]["wall_ms"] = 119e3
    d, text = small(some)
    # Without C there is only 0.5 mm in L, 1.9 times its error.
    need(d["banned"] == "C" and d["final"] == "XAFJN" and "**cấm C**" in text and "XAC/000005 seed 90042" in text, f"too slow with C {d['final']}")
    need("XACFJLN" in dict(d["ahead"]) and "**Cần xem lại**" in text, "codes that beat the chosen one")
    some = logs()
    for c in ("XAF", "KF", "KT"):
        some[2][2]["000005", c]["wall_ms"] = 119e3
    d, text = small(some)
    need(not d["banned"] and d["final"] == "XACFJLN" and "XAF/000005 seed 90042" in text, "too slow without C")

    some = logs()
    where = [(j, c) for c in ("XN", "XAN") for j in range(4)]
    for j, c in where[:7]:
        some[j][2]["000003", c]["stats"] = None
    for c in ("X0", "KF"):
        some[0][2]["000003", c]["stats"] = {}
    d, text = small(some)
    need(not d["banned"] and d["final"] == "XACFJLN" and d["files"] == 27, "7 of 7,168 runs without a cell")
    need("không cấm. 7/7168 lượt" in text and "không ra khối: 000003." in text and "đo trên 27 file, số bộ trên cả 28 file" in text
         and "| 1904 | 56.000 |" in text, "a file without a length still counts by sets")
    some[where[7][0]][2]["000003", where[7][1]]["stats"] = {}
    d, text = small(some)
    need(d["banned"] == "N" and d["final"] == "XACFJL" and "**cấm N**. 8/7168 lượt" in text, f"8 of 7,168 {d['final']}")

    # No conclusion, or another one.
    some = logs()
    some[1][2]["000009", "XACFJLN"].update(status="crash")
    d, text = small(some)
    need(d["final"] is None and "**Có lượt lỗi, chưa kết luận:** XACFJLN/000009 seed 80042." in text and "Chọn:" not in text, "a fault")
    some = logs()
    some[1][2]["000009", "XK"].update(status="crash")
    need(small(some)[0]["final"] == "XACFJLN", "a fault of another code does not count")
    d, text = small(logs(more={**pairs, "ACFJL": 12}))
    need(d["final"] is None and d["off"] and "**Mô hình lệch số đo, chưa kết luận.**" in text and "| BỘ CHỐT |" not in text, "five things together")

    d, text = small(logs(plain, {}))
    need((d["best"], d["sure"], d["final"]) == ("AFJ", "AJ", "XAFJ"), f"two levels {d['best']} {d['sure']}")
    few = logs(plain, {}, n=lambda i, c: 17 - (c == "XAFJ" and i % 2))
    d, text = small(few)
    need(d["final"] == "XAJ" and "**Chọn: XAJ** (BỘ CHẮC, vì số bộ của BỘ CHỐT kém nó 5.2 lần sai số)." in text, f"fewer sets {d['final']}")
    need(small(logs(plain, {}, n=lambda i, c: 17 - (c == "XAFJ" and i == 5)))[0]["final"] == "XAFJ", "one file is not enough")

    d, text = small(logs(), kt_sets=(477, 480))
    need(len(d["kt_off"]) == 4 and "Mốc lệch ở seed 70042, 80042, 90042, 100042" in text and d["final"], "KT is off")

    # Files on the disk: a small one, then a full study through the command line.
    def pack(path, parts):
        with tarfile.open(path, "w:gz", compresslevel=1) as tar:
            for name, data in parts:
                info = tarfile.TarInfo(f"runs/{name}")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))

    def written(plan, rows):
        for f in plan["files"]:
            home = f"runs-{f['id']}"
            yield f"{home}/meta.json", json.dumps(dict(plan_sha256=plan["common_config"]["seed"], plan=plan)).encode()
            yield f"{home}/job.json", b"{}"
            for c in plan["codes"]:
                if r := rows.get((f["id"], c["id"])):
                    r = dict(r, plan_sha256=plan["common_config"]["seed"])
                    if "fell" in r:
                        yield f"{home}/runs/{f['id']}/{c['id']}/stderr.txt", b"thread 'main' panicked at x"
                    yield f"{home}/runs/{f['id']}/{c['id']}/row.json", json.dumps(r).encode()

    def run(*args):
        with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO())), contextlib.redirect_stderr(io.StringIO()) as err:
            return main(list(args)), err.getvalue()

    with tempfile.TemporaryDirectory() as home:
        home = Path(home)
        plan = dict(common_config=dict(seed=1), files=[dict(id="000001")], codes=[dict(id="X0"), dict(id="XA")])
        rows = {("000001", "X0"): dict(file="000001", code="X0", n=3), ("000001", "XA"): dict(file="000001", code="XA", n=4, fell=1)}
        left = [("runs-000001/runs/000001/XA.interrupted1/row.json", b"{"), ("runs-000001/runs/000001/XA.interrupted1/stderr.txt", b"panicked at")]
        pack(home / "a", [*written(plan, rows), *left])
        got, rows_, fell = opened_tar(home / "a")
        need(got == plan and {k: r["n"] for k, r in rows_.items()} == {("000001", "X0"): 3, ("000001", "XA"): 4} and fell == ["000001/XA"], "a small file")
        two = dict(plan, common_config=dict(seed=2))
        for parts, word in (([*written(plan, rows), *written(two, {})], "can dung mot plan"),
                            ([*written(plan, rows), *list(written(plan, rows))[2:]], "trung luot"),
                            (list(written(plan, rows))[1:], "can dung mot plan, thay 0"),
                            ([*written(plan, {}), *list(written(two, rows))[2:]], "plan khac")):
            pack(home / "b", parts)
            try:
                opened_tar(home / "b")
            except LabError as e:
                need(word in str(e), f"{word}: {e}")
            else:
                raise LabError(f"accepted: {word}")
        ids = [f["id"] for f in make("a")["files"]]
        for name, plan, rows, _ in logs(ids=ids, n=lambda i, c: 19 + (i < 75)):
            pack(home / name, written(plan, rows))
        paths = [str(home / f"tep {x}") for x in "cadb"]
        need(run("--out", str(home / "doc.md"), *paths) == (0, ""), "the command line")
        blob = (home / "doc.md").read_bytes()
        text = blob.decode("utf-8")
        need(b"\r" not in blob and "128 file, 130 mã, seed 70042, 80042, 90042, 100042, 66.560 lượt" in text and "**Chọn: XACFJLN**" in text
             and "seed: 2507, 2507, 2507, 2507, cho phép 2490 đến 2520.\n" in text and "N: không cấm. 0/32768 lượt" in text, "a full study")
        (home / "half").write_bytes((home / "tep a").read_bytes()[:200000])
        (home / "text").write_bytes(b"abc")
        for name, word in (("a", "protocol"), ("half", ""), ("text", ""), ("none", "")):
            code, err = run("--out", str(home / "no.md"), str(home / name))
            need(code == 2 and err.startswith("ERROR: ") and word in err and not (home / "no.md").exists(), f"{word}: {code} {err}")
        need(run() == run(*"12345") == run("--out", "x") == (2, ""), "wrong use")
    print("doc_loc8.py: tu kiem tra dat")


def main(a):
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if a == ["selftest"]:
            selftest()
            return 0
        out, a = (a[1:2], a[2:]) if a[:1] == ["--out"] else ([], a)
        if not 1 <= len(a) <= len(SEEDS):
            print(__doc__)
            return 2
        text = read([(x, *opened_tar(x)) for x in a])[1]
        if out:
            Path(out[0]).write_text(text, encoding="utf-8", newline="\n")
            print(f"Da ghi {out[0]}")
        else:
            print(text, end="")
        return 0
    except (LabError, OSError, EOFError, ValueError, tarfile.TarError, zlib.error) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
