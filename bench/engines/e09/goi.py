"""Gọi engine E09 đúng hàm mà phần web gọi khi người dùng để trống mọi giới hạn. Chạy trong finals/ với PYTHONPATH=."""
import json, os, sys
from server.runner import run_job

de, ra = sys.argv[1:3]
job = run_job({"kind": "plan", "input": json.load(open(de, encoding="utf-8")), "mode": "free", "time_budget_s": float(os.environ["GIAY"])})
if not job.plans:
    sys.exit(f"{job.status}: {job.error}")
p = job.plans[0]
with open(ra, "w") as f:  # đúng năm trường mà nút tải bài của web xuất ra (server/routes.py, export_plan)
    json.dump({"markers": [{"marker_id": m["marker_id"], "spreads": m["spreads"]} for m in p["markers"]],
               "placements": [{k: q[k] for k in ("marker_id", "set_id", "size", "piece_id", "vertices")} for m in p["markers"] for q in m["placements"]]}, f)
print(json.dumps({"vai_m": [q["metrics"]["total_fabric_m"] for q in job.plans]}))
