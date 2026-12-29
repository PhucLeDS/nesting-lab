"""Gọi E04 đúng hàm mà phần web gọi: solve_plan, tell và cancel để trống. Chạy ở gốc cây mã với PYTHONPATH=."""
import json
import os
import sys

from core.jobs import Settings, ready, solve_plan

de, ra = sys.argv[1:3]
dat = Settings(mode="free")
data = ready(json.load(open(de, encoding="utf-8")), dat)
kq = solve_plan(data, dat, float(os.environ["GIAY"]), lambda **_: None, lambda: False)
with open(ra, "w") as f:
    json.dump(kq["plans"][0]["result"], f)
