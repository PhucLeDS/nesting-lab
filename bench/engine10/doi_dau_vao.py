#!/usr/bin/env python3
"""doi_dau_vao.py VAO.json RA.json

Đổi một file train vòng loại (L, W, pieces) sang đúng định dạng đề chung kết (W, order, pieces có size).
Chỉ đổi định dạng: giữ nguyên thứ tự chi tiết, id, quantity và mọi tọa độ. Gặp dữ liệu mà đề chung kết không có thì dừng.
"""
import json
import sys

SIZE, ORDER = "M", 840  # đề mẫu dev3-105-pcs.json cũng chỉ có cỡ M; 840 nằm trong khoảng đơn thật (105 đến 1.330)


def convert(old):
    if set(old) != {"L", "W", "pieces"}:
        sys.exit(f"trường lạ: {sorted(old)}")
    for p in old["pieces"]:
        if set(p) != {"id", "quantity", "vertices"}:  # hình tròn có radius thay cho vertices
            sys.exit(f"chi tiết {p.get('id')}: trường {sorted(p)}, đề chung kết không có")
        ys = [y for _, y in p["vertices"]]
        if max(ys) - min(ys) > old["W"]:
            sys.exit(f"chi tiết {p['id']}: cao hơn khổ vải, không đặt được ở góc 0 hay 180 độ")
    ids = [p["id"] for p in old["pieces"]]
    if len(ids) != len(set(ids)):
        sys.exit("trùng id")
    return {"W": old["W"], "order": {SIZE: ORDER},
            "pieces": [{"id": p["id"], "size": SIZE, "quantity": p["quantity"], "vertices": p["vertices"]} for p in old["pieces"]]}


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as f:
        new = convert(json.load(f))
    with open(sys.argv[2], "w", encoding="utf-8", newline="\n") as f:
        json.dump(new, f, ensure_ascii=False)
