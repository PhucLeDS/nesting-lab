"""Phần dùng chung của máy chủ và máy tăng cường (backend/worker.py): dựng tùy chọn, gói phương án, mã phiên bản."""
from __future__ import annotations

import hashlib
from pathlib import Path

from .nester import Item, vertices
from .optimizer import Options

ROOT = Path(__file__).resolve().parents[2]


def options(params: dict, seconds: float, threads: int, caps: dict) -> Options:
    """Tùy chọn của bộ lập kế hoạch từ tham số của việc. caps: trần tìm kiếm cho các ô người dùng để trống."""
    fixed = {(f["size"], f["piece_id"]): f["angle"] for f in params.get("fixed_angles") or []} or None
    return Options(mode=params["mode"], max_layers=params.get("max_layers"), max_sets=params.get("max_sets"), table=params.get("table_mm"),
                   seconds=seconds, threads=threads, fixed=fixed, **caps)


def pack(plan: dict) -> dict:
    """Phương án ở dạng gọn: phép đặt từng chi tiết thay cho tọa độ mọi đỉnh, nhỏ hơn khoảng mười lần."""
    return {"spreads": [m["spreads"] for m in plan["result"]["markers"]], "placed": plan["placed"], "note": plan.get("note")}


def unpack(inst: dict, spreads: list[list[int]], placed: list) -> dict:
    """File kết quả đúng định dạng đề, dựng lại từ dạng gọn. placed: [sơ đồ, bộ, chỉ số trong pieces, tx, ty, 0|1]."""
    pieces = inst["pieces"]
    return {"markers": [{"marker_id": k, "spreads": s} for k, s in enumerate(spreads, 1)],
            "placements": [{"marker_id": m, "set_id": n, "size": pieces[p]["size"], "piece_id": pieces[p]["id"], "vertices": vertices(inst, Item(n, pieces[p]["size"], p, at=(x, y, r)))}
                           for m, n, p, x, y, r in placed]}


def code_version() -> str:
    """Dấu vân tay của phần mã quyết định kết quả. Hai máy khác dấu thì không ghép kết quả với nhau, vì số đo sẽ không nói về một bản mã nào cả."""
    files = [*ROOT.glob("backend/core/*.py"), ROOT / "backend" / "worker.py", *(ROOT / "checker" / f"{n}.py" for n in ("checker", "metrics", "planio")),
             *(f for f in [*ROOT.glob("engine/src/*"), *ROOT.glob("engine/src2/**/*")] if f.suffix in (".cpp", ".hpp", ".h"))]
    h = hashlib.sha256()
    for f in sorted(files, key=lambda f: f.relative_to(ROOT).as_posix()):
        h.update(f.relative_to(ROOT).as_posix().encode() + b"\0" + f.read_bytes().replace(b"\r", b"") + b"\0")
    return h.hexdigest()[:12]
