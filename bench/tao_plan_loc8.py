#!/usr/bin/env python3
"""Tạo bốn plan của đợt 8 từ plan_loc7_4cpu.json: mọi tổ hợp của 7 thứ mà đợt 7 giữ lại.

    python bench/tao_plan_loc8.py

Nền là nền mới của đợt 7 (L00). 128 mã X..., tên mã là các thứ được bật, X0 là không thứ nào. Thêm hai mốc KT và KF
của đợt 7. Mỗi plan một seed, để cả 130 mã của một file chạy trọn trong một job dưới 6 giờ. Thứ tự mã được xáo bằng
seed của plan, để bốn plan không chạy theo cùng một thứ tự.
"""
import json
import random
from itertools import combinations
from pathlib import Path

from tao_plan_loc7 import variant

HERE = Path(__file__).resolve().parent
KEYS = "ACFJKLN"
SEEDS = {"a": 70042, "b": 80042, "c": 90042, "d": 100042}
NONE, FULL = "X0", "X" + KEYS


def sets():
    """The 128 subsets, by size and then in the order of KEYS. The empty one is first."""
    return ["".join(c) for k in range(len(KEYS) + 1) for c in combinations(KEYS, k)]


def code_of(keys):
    return "X" + (keys or "0")


def make(part):
    p = json.loads((HERE / "plan_loc7_4cpu.json").read_text(encoding="utf-8-sig"))
    by = {c["id"]: c for c in p["codes"]}
    codes = [by["KT"], by["KF"], *(variant(by["KT"], code_of(k), k) for k in sets())]
    random.Random(SEEDS[part]).shuffle(codes)
    p.update(protocol="hpfn-dot8-tohop", codes=codes, files_per_job=1, questions=[
        {"ask": "Tăng tốc?", "from": "KT", "to": "KF"}, {"ask": "Mảnh lớn trước?", "from": "KF", "to": NONE},
        *({"ask": f"Chạy lẻ {t}?", "from": NONE, "to": code_of(t)} for t in KEYS),
        {"ask": "Đủ 7 thứ?", "from": NONE, "to": FULL}, {"ask": "Tất cả?", "from": "KT", "to": FULL}])
    p["common_config"]["seed"] = SEEDS[part]
    return p


def main():
    for part, seed in SEEDS.items():
        p, name = make(part), f"plan_loc8{part}_4cpu.json"
        (HERE / name).write_text(json.dumps(p, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
        print(f"{name}: {len(p['codes'])} ma x {len(p['files'])} file, seed {seed}")


if __name__ == "__main__":
    main()
