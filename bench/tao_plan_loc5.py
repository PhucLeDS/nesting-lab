#!/usr/bin/env python3
"""Tạo 2 plan lọc của đợt 5 từ plan_dot3_4cpu.json (cấu hình KT, GT) và plan_w2_4cpu.json (28 file).

    python bench/tao_plan_loc5.py

plan_loc5a_4cpu.json  seed 42, plan_loc5b_4cpu.json  seed 7042. Hai plan chỉ khác seed.
Luồng t dùng seed + t, nên hai seed phải cách xa nhau.
16 mã lọc là nửa phân số của 5 khóa D, T, L, N, H: đúng các tổ hợp có số khóa chẵn, nên tác dụng của mỗi khóa
và của mỗi cặp khóa đều tách ra được. Không thêm bớt mã trong danh sách này.
"""
import copy
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
# What each key sets in the "period" section of KT.
KEYS = {
    "D": ("cắt hai bên", dict(cut_both=True)),
    "T": ("cắt ở cột trống", dict(cut_sparse=0.7)),
    "L": ("xếp lại quanh lỗ", dict(rebuild=0.7)),
    "N": ("mảnh lớn trước", dict(big_first=0.25)),
    "H": ("khối thứ hai", dict(second_cell=True)),
}
SIXTEEN = ["KT", "KNH", "KLH", "KLN", "KTH", "KTN", "KTL", "KTLNH",
           "KDH", "KDN", "KDL", "KDLNH", "KDT", "KDTNH", "KDTLH", "KDTLN"]
SEEDS = {"plan_loc5a_4cpu.json": 42, "plan_loc5b_4cpu.json": 7042}


def read(name):
    return json.loads((HERE / name).read_text(encoding="utf-8-sig"))


def keys_of(code):
    """KT is the base itself: its T is no key."""
    return "" if code == "KT" else code[1:]


def variant(kt, code):
    c = copy.deepcopy(kt)
    c.update(id=code, label="KT + " + ", ".join(KEYS[k][0] for k in keys_of(code)))
    del c["role"]
    for k in keys_of(code):
        c["config"]["period"].update(KEYS[k][1])
    return c


def main():
    used = read("plan_dot3_4cpu.json")
    old = {c["id"]: c for c in used["codes"]}
    kt, gt = dict(old["KT"], role="baseline"), old["GT"]
    codes = [kt, *(variant(kt, c) for c in SIXTEEN[1:])]
    kt0 = dict(copy.deepcopy(old["KT"]), id="KT0", label="KT, bản biên dịch không PGO", exe="plain")
    gv = dict(copy.deepcopy(gt), id="GV", label=gt["label"] + ", khối đầu tiên từ viên 1 bộ")
    gv["config"]["period"]["from_tile"] = True
    asks = [("PGO?", "KT0", "KT"), ("Khối đầu tiên từ viên?", "GT", "GV"), ("Có viên trước khối?", "KT", "GT")]
    for name, seed in SEEDS.items():
        p = copy.deepcopy(used)
        p.update(protocol="hpfn-dot5-loc", baseline="KT", repeat="KT", codes=[*codes, kt0, gt, gv],
                 files=read("plan_w2_4cpu.json")["files"],
                 questions=[{"ask": a, "from": x, "to": y} for a, x, y in asks])
        p["common_config"]["seed"] = seed
        (HERE / name).write_text(json.dumps(p, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"{name}: {len(p['codes'])} ma x {len(p['files'])} file, seed {seed}")


if __name__ == "__main__":
    main()
