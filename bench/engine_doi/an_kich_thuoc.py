#!/usr/bin/env python3
"""an_kich_thuoc.py THU_MUC

Bỏ số đo từng loại mảnh của đề (log.pieces) khỏi mọi row.json và stats.json trong thư mục, để bản log đưa ra
artifact công khai không có dữ liệu đề. Các số khác giữ nguyên. Còn sót thì báo lỗi, và bản log công khai không được tạo.
"""
import json
import sys
from pathlib import Path


def logs(root):
    """Mỗi tệp có số đo: đường dẫn, toàn bộ nội dung, phần log."""
    for path in sorted(Path(root).rglob("*.json")):
        if path.name not in ("row.json", "stats.json"):
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        stats = data.get("stats") if path.name == "row.json" else data
        log = stats.get("log") if isinstance(stats, dict) else None
        if isinstance(log, dict):
            yield path, data, log


def main():
    root, count = sys.argv[1], 0
    for path, data, log in logs(root):
        if log.get("pieces"):
            log["pieces"] = []
            path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
            count += 1
    left = [str(path) for path, _, log in logs(root) if log.get("pieces")]
    if left:
        sys.exit(f"SAI. Còn số đo mảnh trong: {left}")
    print(f"OK: đã bỏ số đo mảnh khỏi {count} tệp, không còn tệp nào sót")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
