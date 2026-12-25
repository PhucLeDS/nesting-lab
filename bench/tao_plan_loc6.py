#!/usr/bin/env python3
"""Tạo plan của đợt 6 từ plan_loc5a_4cpu.json (19 mã), plan_w2_4cpu.json (28 file) và plan_dot4_4cpu.json (100 file).

    python bench/tao_plan_loc6.py

plan_loc6_4cpu.json có 52 mã: 19 mã đợt 5, 7 mã mới của khóa P, S, Q, M, và bản sao của cả 26 mã với seed khác, tên
thêm "2" ở cuối. Không thêm bớt mã: KT và 7 mã mới là nửa phân số của 4 khóa, đúng các tổ hợp có số khóa chẵn.
"""
import copy
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
# What each key sets in the "period" section of KT.
KEYS = {
    "P": ("50 vòng không tiến bộ", dict(patience=50)),
    "S": ("1 lần thử lại", dict(strikes=1)),
    "Q": ("dừng sớm khi kém", dict(quit_behind=True)),
    "M": ("nửa số mẫu", dict(samples=0.5)),
}
NEW = ["KPS", "KPQ", "KPM", "KSQ", "KSM", "KQM", "KPSQM"]
SEEDS = (20042, 30042)


def read(name):
    return json.loads((HERE / name).read_text(encoding="utf-8-sig"))


def variant(kt, code):
    c = copy.deepcopy(kt)
    c.update(id=code, label="KT + " + ", ".join(KEYS[k][0] for k in code[1:]))
    del c["role"]
    for k in code[1:]:
        c["config"]["period"].update(KEYS[k][1])
    return c


def again(code):
    """The same code with the second seed. Only the first KT is the baseline."""
    c = copy.deepcopy(code)
    c["id"] += "2"
    c["config"]["seed"] = SEEDS[1]
    c.pop("role", None)
    return c


def main():
    p = read("plan_loc5a_4cpu.json")
    kt = p["codes"][0]
    codes = [*p["codes"], *(variant(kt, c) for c in NEW)]
    files = read("plan_w2_4cpu.json")["files"] + read("plan_dot4_4cpu.json")["files"]
    p.update(protocol="hpfn-dot6-loc", codes=[*codes, *map(again, codes)], files=sorted(files, key=lambda f: f["id"]))
    p["common_config"]["seed"] = SEEDS[0]
    (HERE / "plan_loc6_4cpu.json").write_text(json.dumps(p, ensure_ascii=False, indent=1) + "\n", encoding="utf-8",
                                              newline="\n")
    print(f"plan_loc6_4cpu.json: {len(p['codes'])} ma x {len(files)} file, seed {SEEDS[0]} va {SEEDS[1]}")


if __name__ == "__main__":
    main()
