"""Gọi engine E02 đúng hàm mà phần web gọi khi người dùng để trống mọi giới hạn. Chạy ở gốc cây mã với PYTHONPATH=."""
import json, os, sys
from backend.planner import run_cut_order_plan

de, ra = sys.argv[1:3]
kq = run_cut_order_plan(inp=json.load(open(de, encoding="utf-8")), direction_mode="free_180",
                        fast_time_sec=0.85, polish_time_sec=3.0, time_budget_sec=float(os.environ["GIAY"]), use_cache=False)
with open(ra, "w") as f:
    json.dump(kq["plans"][0]["official_output"], f)
