#!/usr/bin/env python3
"""Tạo 3 plan của đợt 3 từ hai plan đã có trong bench: plan_final100_4cpu.json (định nghĩa
các mã cũ, 100 file) và plan_full1000_4cpu.json (1.000 file).

    python bench/tao_plan_dot3.py THU_MUC_BO_DE_LA

plan_dot3_4cpu.json       100 file đã dùng, để CHỌN mã
plan_dela_4cpu.json       24 đề lạ, để BẮT LỖI
plan_nghiemthu_4cpu.json  1.000 file, để KẾT LUẬN, chỉ chạy một lần
"""
import copy
import csv
import json
import sys
from pathlib import Path

here = Path(__file__).resolve().parent


def read(name):
    return json.loads((here / name).read_text(encoding="utf-8-sig"))


base = read("plan_final100_4cpu.json")
codes = {c["id"]: c for c in base["codes"]}

# id: (nhãn, khóa cấp ngoài, khóa trong "hpfn"). Nền là HE. Cần bản vá dot3.patch.
OUT = dict(threads=5, final_nudge=True)


def cells(cell_s, cap_s, keep_s):
    return dict(threads=4, cell_s=cell_s, run_s=cell_s, cap_s=cap_s, keep_s=keep_s, gap_mm=1.01)


NEW = {
    "G6": ("HE + 4 làn, viên 60 giây, góc canh theo từng mảnh", OUT, dict(cell_budget_s=60, cell_angles="aligned")),
    "P6": ("G6 + hai cỡ viên khoảng 56 mảnh, mỗi cỡ 2 hạt giống", OUT, dict(cell_budget_s=60, cell_angles="aligned", cell_pieces=56)),
    "P8": ("P6, bỏ nhân đôi, viên 80 giây", OUT, dict(cell_budget_s=80, cell_angles="aligned", double=0, cell_pieces=56)),
    "PT": ("y như HE, rồi khối tuần hoàn trong giờ thừa (PE kiểu mới)",
           dict(final_nudge=True, spare_time="period", period=cells(36, 10, 5)), {}),
    "GT": ("viên góc canh 35 giây, bỏ nhân đôi, rồi khối tuần hoàn trong giờ thừa",
           dict(OUT, spare_time="period", period=cells(50, 14, 6)), dict(cell_angles="aligned", double=0)),
    "KT": ("chỉ khối tuần hoàn, từ đầu tới cuối", dict(OUT, source="period", period=cells(82, 18, 6)), {}),
}
ASK = [("PE có hơn HE?", "HE", "PE"), ("Khối tuần hoàn thay CAD trong giờ thừa?", "PE", "PT"),
       ("Giờ thừa dùng cho khối tuần hoàn?", "HE", "PT"), ("Góc canh và viên 60 giây?", "HE", "G6"),
       ("Cỡ viên theo số mảnh?", "G6", "P6"), ("Bỏ nhân đôi, dồn 20 giây cho viên?", "P6", "P8"),
       ("Bớt giờ viên phẳng, thêm giờ cho khối tuần hoàn?", "PT", "GT"), ("Chỉ khối tuần hoàn?", "HE", "KT")]


def plan(protocol, files, ids, **more):
    p = copy.deepcopy(base)
    p.update(protocol=protocol, files=files, codes=[], **more)
    for i in ids:
        if i in codes:
            p["codes"].append(copy.deepcopy(codes[i]))
            continue
        label, outer, inner = NEW[i]
        c = copy.deepcopy(codes["HE"])
        c.update(id=i, label=label)
        # The lab merges only the top level, so the whole "hpfn" block is repeated.
        c["config"].update(outer, hpfn={**base["common_config"]["hpfn"], **inner})
        c["sparrow"] = c["config"]["source"] != "period"
        p["codes"].append(c)
    p["questions"] = [{"ask": a, "from": x, "to": y} for a, x, y in ASK if x in ids and y in ids]
    return p


def save(name, p):
    (here / name).write_text(json.dumps(p, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{name}: {len(p['codes'])} ma x {len(p['files'])} file")


def main():
    for need in ("H0", "HR", "HE", "PE"):
        if need not in codes:
            sys.exit(f"plan_final100_4cpu.json thieu ma {need}")
    every = ["H0", "HR", "HE", "PE", *NEW]
    save("plan_dot3_4cpu.json", plan("hpfn-dot3-chon", base["files"], every, debug=True))
    with open(Path(sys.argv[1]) / "mo_ta.csv", encoding="utf-8-sig") as f:
        odd = [dict(id=r["id"], set_area_mm2=float(r["dien_tich_bo_mm2"])) for r in csv.DictReader(f)]
    save("plan_dela_4cpu.json", plan("hpfn-dot3-de-la", odd, every, debug=True))
    full = read("plan_full1000_4cpu.json")
    save("plan_nghiemthu_4cpu.json", plan("hpfn-dot3-nghiem-thu", full["files"], every, files_per_job=4))


if __name__ == "__main__":
    main()
