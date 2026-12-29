#!/usr/bin/env python3
"""kiem_dau_vao.py THU_MUC_TRAIN THU_MUC_RA PLAN.json [FILE,FILE]

Đổi mọi file train của plan sang dạng đề chung kết rồi kiểm từng file. Chỉ in số đếm và số file, không in kích thước.
"""
import json
import sys
from pathlib import Path

from doi_dau_vao import ORDER, SIZE, convert


def kiem(cu, moi):
    """Bỏ size, order rồi thêm lại L thì phải ra đúng file train, từng giá trị, kể cả kiểu số."""
    lai = {"L": cu["L"], "W": moi["W"], "pieces": [{k: v for k, v in p.items() if k != "size"} for p in moi["pieces"]]}
    chu = lambda o: json.dumps(o, sort_keys=True)
    if chu(lai) != chu(cu):
        return "đổi xong không trở lại được bản cũ"
    if moi["order"] != {SIZE: ORDER} or {p["size"] for p in moi["pieces"]} != {SIZE}:
        return "sai cỡ hay số lượng đặt"
    return None


def main(train, ra, plan, chi=None):
    ids = [f["id"] for f in json.loads(Path(plan).read_text(encoding="utf-8"))["file"] if f.get("bang", "A") == "A"]
    ids = [i for i in ids if chi is None or i in chi.split(",")]
    Path(ra).mkdir(parents=True, exist_ok=True)
    hong = {}
    for i in ids:
        cu = json.loads((Path(train) / f"set_{i}.json").read_text(encoding="utf-8"))
        try:
            moi = convert(cu)
        except SystemExit:  # lời báo của convert có tên chi tiết, nên chỉ ghi loại lỗi
            hong[i] = "không đổi được: hình tròn, trùng id, mảnh cao hơn khổ vải, hay trường lạ"
            continue
        tep = Path(ra) / f"{i}.json"
        tep.write_text(json.dumps(moi, ensure_ascii=False), encoding="utf-8", newline="\n")
        ly_do = kiem(cu, json.loads(tep.read_text(encoding="utf-8")))
        if ly_do:
            hong[i] = ly_do
    print(f"đổi được và đạt: {len(ids) - len(hong)}/{len(ids)}")
    if hong:
        sys.exit("SAI. " + "; ".join(f"{i}: {v}" for i, v in sorted(hong.items())))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main(*sys.argv[1:])
