"""Đổi giữa dạng đề và dạng web của E07. Cả hai việc làm ngoài giờ đo; không đụng tới tọa độ nào."""
import json
import os
import sys


def yeu_cau(d):
    giay = float(os.environ["GIAY"])
    return {"data": d, "options": {"direction": "free", "threads": 10, "timeLimitSec": int(giay) if giay.is_integer() else giay}}


def ket_qua(tho):
    # Engine xếp phương án ít vải nhất lên đầu. Thiếu tên này nghĩa là chỉ kế hoạch nhanh chạy xong.
    pa = tho["plans"]
    p = next((p for p in pa if p["name"] == "Ít vải nhất"), pa[0])
    print("phương án:", p["name"])
    return {"markers": [{k: m[k] for k in ("marker_id", "spreads")} for m in p["markers"]],
            "placements": [{"marker_id": m["marker_id"]} | {k: v for k, v in q.items() if k != "angle"} for m in p["markers"] for q in m["placements"]]}


viec, vao, ra = sys.argv[1:]
with open(vao, encoding="utf-8") as f:
    x = {"yeu_cau": yeu_cau, "ket_qua": ket_qua}[viec](json.load(f))
with open(ra, "w", encoding="utf-8") as f:
    json.dump(x, f)
