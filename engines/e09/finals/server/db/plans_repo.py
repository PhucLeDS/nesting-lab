"""Plans, their markers, sets per size, spreads. Functions take an open connection (reads) or the writer inside a transaction (writes)."""

from __future__ import annotations
import json, time
from typing import Optional
from . import codec
from ..sizes import sort_sizes

EDITED_RANK = 100


def insert_plan(
    conn,
    job_id: str,
    plan: dict,
    rank: int,
    source: str = "algorithm",
    parent_plan_id: Optional[int] = None,
    note: str = "",
) -> int:
    """Store one plan dict (the shape the web app shows) as rows. Metrics are columns; geometry stays one blob per marker."""
    m = plan["metrics"]
    conn.execute(
        "INSERT INTO plans (job_id, code, rank, name, description, recommended, source, parent_plan_id, valid, n_markers, n_spreads, total_fabric_m, efficiency,"
        " consumption_avg_m, consumption_by_size, waste_m, time_min, meta, note, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            job_id,
            plan["id"],
            rank,
            plan["name"],
            plan.get("description", ""),
            int(bool(plan["recommended"])),
            source,
            parent_plan_id,
            int(bool(plan["validation"]["ok"])),
            m["n_markers"],
            m["n_spreads"],
            m["total_fabric_m"],
            m["efficiency"],
            m["consumption_avg_m"],
            json.dumps(m["consumption_by_size"]),
            m["waste_m"],
            m["time_min"],
            json.dumps(
                {
                    "suggested": plan["suggested"],
                    "suggested_source": plan["suggested_source"],
                    "validation": plan["validation"],
                }
            ),
            note,
            time.time(),
        ),
    )
    plan_pk = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    for marker in plan["markers"]:
        conn.execute(
            "INSERT INTO markers (plan_id, number, layers, length_mm, efficiency, placements_blob) VALUES (?,?,?,?,?,?)",
            (
                plan_pk,
                marker["marker_id"],
                marker["layers"],
                marker["length_mm"],
                marker["efficiency"],
                codec.pack(marker["placements"]),
            ),
        )
        marker_pk = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.executemany(
            "INSERT INTO marker_sets (marker_id, size, sets) VALUES (?,?,?)",
            [(marker_pk, s, int(n)) for s, n in marker["counts"].items()],
        )  # every size of the order, with 0 where the marker has none
        conn.executemany(
            "INSERT INTO spreads (marker_id, number, layers) VALUES (?,?,?)",
            [(marker_pk, i + 1, y) for i, y in enumerate(marker["spreads"])],
        )
    return plan_pk


def _metrics(row) -> dict:
    return {
        "n_markers": row["n_markers"],
        "n_spreads": row["n_spreads"],
        "total_fabric_m": row["total_fabric_m"],
        "efficiency": row["efficiency"],
        "consumption_avg_m": row["consumption_avg_m"],
        "consumption_by_size": json.loads(row["consumption_by_size"]),
        "waste_m": row["waste_m"],
        "time_min": row["time_min"],
    }


def load_markers(conn, plan_pk: int) -> list[dict]:
    markers = conn.execute(
        "SELECT id, number, layers, length_mm, efficiency, placements_blob FROM markers WHERE plan_id=? ORDER BY number",
        (plan_pk,),
    ).fetchall()
    sets: dict = {}
    spreads: dict = {}
    for r in conn.execute(
        "SELECT s.marker_id, s.size, s.sets FROM marker_sets s JOIN markers m ON m.id = s.marker_id WHERE m.plan_id=?",
        (plan_pk,),
    ):
        sets.setdefault(r[0], {})[r[1]] = r[2]
    for r in conn.execute(
        "SELECT s.marker_id, s.layers FROM spreads s JOIN markers m ON m.id = s.marker_id WHERE m.plan_id=? ORDER BY s.number",
        (plan_pk,),
    ):
        spreads.setdefault(r[0], []).append(r[1])
    return [
        {
            "marker_id": m["number"],
            "counts": {s: sets[m["id"]][s] for s in sort_sizes(sets[m["id"]])},
            "spreads": spreads[m["id"]],
            "layers": m["layers"],
            "length_mm": m["length_mm"],
            "efficiency": m["efficiency"],
            "placements": codec.unpack(m["placements_blob"]),
        }
        for m in markers
    ]


def plan_from_row(conn, row) -> dict:
    """The plan exactly as it was when it was saved (same keys the live job state has)."""
    meta = json.loads(row["meta"])
    return {
        "id": row["code"],
        "name": row["name"],
        "description": row["description"],
        "recommended": bool(row["recommended"]),
        "markers": load_markers(conn, row["id"]),
        "metrics": _metrics(row),
        "suggested": meta["suggested"],
        "suggested_source": meta["suggested_source"],
        "validation": meta["validation"],
    }


def algorithm_plans(conn, job_id: str) -> list[dict]:
    rows = conn.execute("SELECT * FROM plans WHERE job_id=? AND source='algorithm' ORDER BY rank", (job_id,)).fetchall()
    return [plan_from_row(conn, r) for r in rows]


def plan_row(conn, job_id: str, code: str):
    return conn.execute("SELECT * FROM plans WHERE job_id=? AND code=?", (job_id, code)).fetchone()


def summary(conn, row) -> dict:
    """A plan without geometry (lists, comparison)."""
    parent = (
        conn.execute("SELECT code FROM plans WHERE id=?", (row["parent_plan_id"],)).fetchone()
        if row["parent_plan_id"]
        else None
    )
    return {
        "job_id": row["job_id"],
        "code": row["code"],
        "name": row["name"],
        "source": row["source"],
        "recommended": bool(row["recommended"]),
        "valid": bool(row["valid"]),
        "parent_code": parent[0] if parent else None,
        "note": row["note"],
        "shared": row["share_hash"] is not None,
        "created_at": row["created_at"],
        **_metrics(row),
    }


def list_for_job(conn, job_id: str) -> list[dict]:
    return [
        summary(conn, r) for r in conn.execute("SELECT * FROM plans WHERE job_id=? ORDER BY rank", (job_id,)).fetchall()
    ]


def full(conn, row) -> dict:
    """Plan + geometry + the fields only the saved-versions API uses (source, note, parent, shared)."""
    s = summary(conn, row)
    p = plan_from_row(conn, row)
    return {
        **p,
        "job_id": s["job_id"],
        "source": s["source"],
        "valid": s["valid"],
        "parent_code": s["parent_code"],
        "note": s["note"],
        "shared": s["shared"],
        "created_at": s["created_at"],
    }


def next_edited_code(conn, job_id: str) -> tuple[str, int]:
    n = conn.execute("SELECT COUNT(*) FROM plans WHERE job_id=? AND source='edited'", (job_id,)).fetchone()[0]
    while conn.execute("SELECT 1 FROM plans WHERE job_id=? AND code=?", (job_id, f"V{n + 1}")).fetchone():
        n += 1
    return f"V{n + 1}", EDITED_RANK + n + 1


def compare(conn, workspace_id: int, order_id: int, limit: int, everything: bool) -> list[dict]:
    """Plans of one order across its jobs: per job its recommended plan, plus saved edited versions (or all plans with `everything`)."""
    where = "" if everything else "AND (p.rank = 0 OR p.source = 'edited')"
    rows = conn.execute(
        f"SELECT p.*, j.name AS job_name, j.kind, j.mode, j.max_layers, j.max_sets, j.max_length, j.time_budget_s, j.created_at AS job_created "
        f"FROM plans p JOIN jobs j ON j.id = p.job_id WHERE j.order_id = ? AND j.workspace_id = ? {where} "
        f"ORDER BY p.valid DESC, p.total_fabric_m ASC LIMIT ?",
        (order_id, workspace_id, limit),
    ).fetchall()
    return [
        {
            **summary(conn, r),
            "job_name": r["job_name"],
            "job_kind": r["kind"],
            "job_created_at": r["job_created"],
            "settings": {
                "mode": r["mode"],
                "limits": {"max_layers": r["max_layers"], "max_sets": r["max_sets"], "max_length": r["max_length"]},
                "time_budget_s": r["time_budget_s"],
            },
        }
        for r in rows
    ]


def set_share(conn, plan_pk: int, token_hash: Optional[str]):
    conn.execute("UPDATE plans SET share_hash=? WHERE id=?", (token_hash, plan_pk))
