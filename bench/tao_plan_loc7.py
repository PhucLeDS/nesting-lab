#!/usr/bin/env python3
"""Tạo plan của đợt 7 từ plan_loc6_4cpu.json (cấu hình KT và 128 file).

    python bench/tao_plan_loc7.py

Nền mới = KT + khóa thắng ở đợt 6 (WON), chạy bằng chương trình mới. Trên nền đó thử 16 thứ cùng lúc bằng 32 mã L00..L31: mỗi thứ bật
ở đúng 16 mã, và tác dụng riêng của từng thứ không lẫn với tác dụng của cặp nào (phân số 1/2048, độ phân giải IV). Thêm:

    KT   bản gốc của đợt 6, chạy bằng chương trình đợt 6 (exe "old") để làm mốc
    KF   cũng cấu hình KT, chương trình mới: KF so KT là riêng phần tăng tốc, L00 so KF là riêng khóa WON

Mọi mã chạy hai seed: bản sao có đuôi "s2". Muốn đổi thì sửa WON hoặc THINGS rồi chạy lại script này.
"""
import copy
import json
from itertools import combinations
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLAN = "plan_loc7_4cpu.json"
SEEDS = (50042, 60042)
TAIL = "s2"
FILES_PER_JOB = 1

# What the study before kept by its rule, key N there. All new codes have it. Its keys P, S, Q and M lost, and H came
# close, so H is one of the things below.
WON = dict(big_first=0.25)

# Seconds: when the program stops, from there to the deadline, and what is left after the ends and for the squeeze.
STOP_S, STOP_MORE_S, AFTER_STOP_S = 108.5, 114.0, 1.5
START_S, KEEP_S, CAP_S, CAP_LESS_S = 2.5, 6.0, 18.0, 13.0

# Letter: (what it is, which part of the list it belongs to, keys of "period"). C and G also move times, see `times`.
THINGS = {
    "A": ("tìm viên 4 giây, nửa số luồng bắt đầu từ viên", "mới", dict(tile_s=4.0)),
    "B": ("thêm 5 giây cho nén, nén bước dài", "4", dict(press_more_s=5.0, bold_press=True)),
    "C": ("dừng ở giây 114 thay vì 108,5, dùng hết giờ dư", "3, 5", dict(use_rest=True)),
    "D": ("chia sẻ khối tốt nhất từ 30% thay vì 40%", "7", dict(share_from=0.3)),
    "E": ("tìm rộng tới 70% thay vì 80%", "7", dict(explore=0.7)),
    "F": ("nửa số luồng thử khối thứ hai (khóa H của đợt 6)", "9", dict(second_cell=True)),
    "G": ("hai đầu 13 giây thay vì 18, khối thêm 5 giây", "7", {}),
    "H": ("mỗi lần ép ngắn 0,05% thay vì 0,1%", "9", dict(step=0.0005)),
    "I": ("quay lại các thế xa hơn (0,5 thay vì 0,25)", "9", dict(spread=0.5)),
    "J": ("tăng phạt nhẹ hơn (tối đa 1,5 thay vì 2 lần)", "9", dict(raise_=0.3)),
    "K": ("giảm phạt nhanh hơn (0,9 thay vì 0,95)", "9", dict(decay=0.9)),
    "L": ("mảnh lớn trước, giảm dần theo 5 mốc cỡ", "mới", dict(size_cuts=5)),
    "M": ("ép tinh nhanh: bỏ sớm bước không được, bước tự chỉnh", "9", dict(quick_polish=True)),
    "N": ("ép mảnh lớn tới 90% thay vì 86%", "mới", dict(dense=0.9)),
    "O": ("xếp lại 500 mm ở mỗi đầu thay vì 350", "11", dict(reach_mm=500.0)),
    "P": ("kỹ hơn: 200 vòng, 1,5 lần số vị trí thử", "mới", dict(patience=200, samples=1.5)),
}


def words(n=5):
    """The odd words of n letters: 5 + 10 + 1 columns. The product of two of them is even, so it is no column."""
    return [w for k in range(1, n + 1, 2) for w in combinations(range(n), k)]


def keys_of(i):
    """The things that code number i has."""
    return "".join(t for t, w in zip(THINGS, words()) if sum(i >> b & 1 for b in w) % 2)


def times(keys):
    stop = STOP_MORE_S if "C" in keys else STOP_S
    cap = CAP_LESS_S if "G" in keys else CAP_S
    return stop, cap, stop - START_S - KEEP_S - cap


def variant(kt, code, keys):
    c = copy.deepcopy(kt)
    c.pop("role", None)
    c.update(id=code, exe="new", keys=keys, label="nền mới" + "".join(f" + {t}" for t in keys))
    stop, cap, cell = times(keys)
    period = c["config"]["period"]
    period.update(WON, cell_s=cell, run_s=cell, cap_s=cap, keep_s=KEEP_S)
    if "C" in keys:
        c["config"].update(stop_s=stop, deadline_s=stop + AFTER_STOP_S)
    for t in keys:
        period.update({k.rstrip("_"): v for k, v in THINGS[t][2].items()})
    return c


def again(code):
    """The same code with the second seed. Only the first KT is the baseline."""
    c = copy.deepcopy(code)
    c["id"] += TAIL
    c["config"]["seed"] = SEEDS[1]
    c.pop("role", None)
    return c


def make():
    p = json.loads((HERE / "plan_loc6_4cpu.json").read_text(encoding="utf-8-sig"))
    kt = next(c for c in p["codes"] if c["id"] == "KT")
    old = dict(copy.deepcopy(kt), exe="old", label="KT của đợt 6, chương trình đợt 6")
    fast = dict(copy.deepcopy(kt), id="KF", label="KT của đợt 6, chương trình mới")
    del fast["role"]
    codes = [old, fast, *(variant(kt, f"L{i:02}", keys_of(i)) for i in range(32))]
    p.update(protocol="hpfn-dot7-loc", codes=[*codes, *map(again, codes)], files_per_job=FILES_PER_JOB, questions=[
        {"ask": "Tăng tốc?", "from": "KT", "to": "KF"}, {"ask": "Mảnh lớn trước?", "from": "KF", "to": "L00"},
        {"ask": "Cả hai?", "from": "KT", "to": "L00"}])
    p["common_config"]["seed"] = SEEDS[0]
    return p


def main():
    p = make()
    (HERE / PLAN).write_text(json.dumps(p, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"{PLAN}: {len(p['codes'])} ma x {len(p['files'])} file, seed {SEEDS[0]} va {SEEDS[1]}")


if __name__ == "__main__":
    main()
