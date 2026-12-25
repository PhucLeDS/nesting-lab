#!/usr/bin/env python3
"""Tạo 2 plan của đợt 4 từ plan_dot3_4cpu.json và plan_dela_4cpu.json. KT là mốc.

    python bench/tao_plan_dot4.py

plan_dot4_4cpu.json   100 file đã dùng, 8 mã KT, KA, KB, KC, KAB, KAC, KBC, KABC
plan_dela4_4cpu.json  24 đề lạ, 4 mã PE, KT, KE, KABC
"""
import copy
import itertools
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
# What each change sets in the "period" section of KT.
CHANGES = {
    "A": ("khởi đầu 8 lần, giữ 4", dict(starts=2)),
    "B": ("dùng chung từ 20%", dict(share_from=0.2)),
    "C": ("chia giờ 90 + 10", dict(cell_s=90, run_s=90, cap_s=10)),
}


def read(name):
    return json.loads((HERE / name).read_text(encoding="utf-8-sig"))


def variant(kt, letters):
    c = copy.deepcopy(kt)
    c.update(id="K" + letters, label="KT + " + ", ".join(CHANGES[x][0] for x in letters))
    del c["role"]
    for x in letters:
        c["config"]["period"].update(CHANGES[x][1])
    return c


def plan(old, protocol, codes, questions):
    p = copy.deepcopy(old)
    p.update(protocol=protocol, baseline="KT", repeat="KT", codes=codes,
             questions=[{"ask": a, "from": x, "to": y} for a, x, y in questions])
    return p


def save(name, p):
    (HERE / name).write_text(json.dumps(p, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{name}: {len(p['codes'])} ma x {len(p['files'])} file")


def main():
    used, odd = read("plan_dot3_4cpu.json"), read("plan_dela_4cpu.json")
    old = {c["id"]: c for c in used["codes"]}
    kt = dict(old["KT"], role="baseline")
    letters = ["".join(x) for k in (1, 2, 3) for x in itertools.combinations(CHANGES, k)]
    codes = [kt, *(variant(kt, x) for x in letters)]
    save("plan_dot4_4cpu.json", plan(used, "hpfn-dot4-chon", codes, [
        ("Khởi đầu nhiều lần?", "KT", "KA"), ("Dùng chung sớm?", "KT", "KB"), ("Chia giờ?", "KT", "KC"),
        ("Cả ba?", "KT", "KABC")]))

    ke = copy.deepcopy(old["KT"])
    ke.update(id="KE", label="KT, hoặc PE từ đầu nếu mảnh không hợp khối tuần hoàn", sparrow=True)
    # The solver gets one whole config, so the second one repeats the common part.
    ke["config"]["unsuited"] = {**odd["common_config"], **old["PE"]["config"], "final_nudge": True, "code": "KE"}
    save("plan_dela4_4cpu.json", plan(odd, "hpfn-dot4-de-la", [old["PE"], kt, ke, codes[-1]], [
        ("KE có bằng PE khi mảnh không hợp khối?", "PE", "KE"), ("KE có hơn KT trên đề lạ?", "KT", "KE"),
        ("Cả ba thay đổi trên đề lạ?", "KT", "KABC")]))


if __name__ == "__main__":
    main()
