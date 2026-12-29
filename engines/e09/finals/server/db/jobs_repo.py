"""Jobs: one row per run, with its result (plans) and the pieces of the request that are not in the order."""

from __future__ import annotations
import time
from dataclasses import dataclass
from typing import Optional
from . import codec, orders_repo, plans_repo

TERMINAL = ("done", "error", "infeasible")


@dataclass(frozen=True)
class Provenance:
    """What produced a result: needed to read a stored number later."""

    app_version: str
    engine_version: Optional[str]
    cores: int


def insert_job(
    conn,
    workspace_id: int,
    order_id: int,
    job_id: str,
    req: dict,
    created_at: float,
    prov: Provenance,
    parent_job_id: Optional[str] = None,
):
    lim = req["limits"]
    conn.execute(
        "INSERT INTO jobs (id, workspace_id, order_id, parent_job_id, name, kind, status, mode, max_layers, max_sets, max_length, time_budget_s, cores, app_version,"
        " engine_version, created_at, request_blob) VALUES (?,?,?,?,?,?,'queued',?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
        (
            job_id,
            workspace_id,
            order_id,
            parent_job_id,
            req.get("name") or "",
            req["kind"],
            req["mode"],
            lim.get("max_layers"),
            lim.get("max_sets"),
            lim.get("max_length"),
            req["time_budget_s"],
            prov.cores,
            prov.app_version,
            prov.engine_version,
            created_at,
            codec.pack({k: v for k, v in req.items() if k != "input"}),
        ),
    )


def write_state(
    conn, job_id: str, state: dict, started_at: Optional[float], finished_at: Optional[float], with_plans: bool
):
    """Save what the job shows now. With `with_plans` (the end of the run) the algorithm plans are replaced by the final ones."""
    conn.execute(
        "UPDATE jobs SET status=?, outcome=?, phase=?, error=?, interrupted=?, elapsed_s=?, started_at=COALESCE(?, started_at), finished_at=?, trace_blob=?, log_blob=?,"
        " mixes_blob=?, preview_blob=? WHERE id=?",
        (
            state["status"],
            state.get("outcome"),
            state["phase"],
            state.get("error"),
            int(bool(state.get("interrupted"))),
            state["elapsed_s"],
            started_at,
            finished_at,
            codec.pack(state["trace"]),
            codec.pack(state["log"]),
            codec.pack(state["mixes"]) if state.get("mixes") is not None else None,
            codec.pack(state["preview"]) if state.get("preview") is not None else None,
            job_id,
        ),
    )
    if state.get("curve") is not None:
        conn.execute(
            "INSERT INTO job_curves (job_id, curve_blob, updated_at) VALUES (?,?,?) ON CONFLICT(job_id) DO UPDATE SET curve_blob=excluded.curve_blob, updated_at=excluded.updated_at",
            (job_id, codec.pack(state["curve"]), time.time()),
        )
    if with_plans:
        conn.execute("DELETE FROM plans WHERE job_id=? AND source='algorithm'", (job_id,))
        for rank, plan in enumerate(state["plans"]):
            plans_repo.insert_plan(conn, job_id, plan, rank)


def load_request(conn, job_id: str) -> Optional[dict]:
    row = conn.execute("SELECT order_id, request_blob FROM jobs WHERE id=?", (job_id,)).fetchone()
    return (
        None
        if row is None
        else {**codec.unpack(row["request_blob"]), "input": orders_repo.input_of(conn, row["order_id"])}
    )


def load_state(conn, job_id: str, workspace_id: Optional[int]) -> Optional[dict]:
    """The JobState the web app polls, rebuilt from the rows. workspace_id None = no ownership check (used by internal recovery only)."""
    sql, args = "SELECT * FROM jobs WHERE id=?", [job_id]
    if workspace_id is not None:
        sql += " AND workspace_id=?"
        args.append(workspace_id)
    r = conn.execute(sql, args).fetchone()
    if r is None:
        return None
    done = r["status"] in TERMINAL
    curve = (
        conn.execute("SELECT curve_blob FROM job_curves WHERE job_id=?", (job_id,)).fetchone()
        if r["kind"] == "table_curve"
        else None
    )
    return {
        "job_id": r["id"],
        "kind": r["kind"],
        "status": r["status"],
        "error": r["error"],
        "phase": r["phase"],
        "progress": 1.0 if done else min(0.99, r["elapsed_s"] / r["time_budget_s"]),
        "elapsed_s": r["elapsed_s"],
        "log": codec.unpack(r["log_blob"]) or [],
        "trace": codec.unpack(r["trace_blob"]) or [],
        "plans": plans_repo.algorithm_plans(conn, job_id),
        "ahead": 0,
        "preview": codec.unpack(r["preview_blob"]),
        "mixes": codec.unpack(r["mixes_blob"]),
        "outcome": r["outcome"],
        "interrupted": bool(r["interrupted"]),
        "time_budget_s": r["time_budget_s"],
        "saved": True,
        "curve": codec.unpack(curve[0]) if curve else None,
    }


def owner(conn, job_id: str) -> Optional[int]:
    r = conn.execute("SELECT workspace_id FROM jobs WHERE id=?", (job_id,)).fetchone()
    return None if r is None else r[0]


_LIST = (
    "SELECT j.id, j.name, j.kind, j.status, j.outcome, j.mode, j.max_layers, j.max_sets, j.max_length, j.time_budget_s, j.elapsed_s, j.created_at, j.finished_at, "
    "j.order_id, j.parent_job_id, o.name AS order_name, p.efficiency, p.total_fabric_m, p.n_markers "
    "FROM jobs j JOIN orders o ON o.id = j.order_id LEFT JOIN plans p ON p.job_id = j.id AND p.rank = 0 "
)


def _summary(r) -> dict:
    return {
        "job_id": r["id"],
        "name": r["name"],
        "kind": r["kind"],
        "status": r["status"],
        "outcome": r["outcome"],
        "settings": {
            "mode": r["mode"],
            "limits": {"max_layers": r["max_layers"], "max_sets": r["max_sets"], "max_length": r["max_length"]},
            "time_budget_s": r["time_budget_s"],
        },
        "efficiency": r["efficiency"],
        "total_fabric_m": r["total_fabric_m"],
        "n_markers": r["n_markers"],
        "elapsed_s": r["elapsed_s"],
        "created_at": r["created_at"],
        "finished_at": r["finished_at"],
        "order_id": r["order_id"],
        "order_name": r["order_name"],
        "parent_job_id": r["parent_job_id"],
    }


def list_jobs(
    conn, workspace_id: int, limit: int, offset: int, order_id: Optional[int] = None, kind: Optional[str] = None
) -> tuple[list[dict], int]:
    where, args = "WHERE j.workspace_id=?", [workspace_id]
    if order_id is not None:
        where += " AND j.order_id=?"
        args.append(order_id)
    if kind:
        where += " AND j.kind=?"
        args.append(kind)
    rows = conn.execute(
        _LIST + where + " ORDER BY j.created_at DESC LIMIT ? OFFSET ?", args + [limit, offset]
    ).fetchall()
    total = conn.execute("SELECT COUNT(*) FROM jobs j " + where, args).fetchone()[0]
    return [_summary(r) for r in rows], total


def jobs_of_order(conn, workspace_id: int, order_id: int, limit: int, offset: int) -> list[dict]:
    return list_jobs(conn, workspace_id, limit, offset, order_id)[0]


def status_of(conn, workspace_id: int, job_id: str) -> Optional[str]:
    r = conn.execute("SELECT status FROM jobs WHERE id=? AND workspace_id=?", (job_id, workspace_id)).fetchone()
    return None if r is None else r[0]


def delete(conn, workspace_id: int, job_id: str) -> bool:
    return conn.execute("DELETE FROM jobs WHERE id=? AND workspace_id=?", (job_id, workspace_id)).rowcount == 1


def rename(conn, workspace_id: int, job_id: str, name: str) -> bool:
    return (
        conn.execute("UPDATE jobs SET name=? WHERE id=? AND workspace_id=?", (name, job_id, workspace_id)).rowcount == 1
    )


def active_rows(conn) -> list:
    return conn.execute("SELECT id FROM jobs WHERE status IN ('queued','running')").fetchall()


def insert_finished_job(conn, workspace_id: int, req: dict, state: dict, created_at: Optional[float] = None):
    """Import a finished job from the first release (request + state JSON). Rows keep their id and numbers."""
    now = created_at or time.time()
    order_id = orders_repo.upsert(conn, workspace_id, req["input"], req.get("name") or "")
    req = {"piece_rot": [], "limits": {}, **req}
    insert_job(conn, workspace_id, order_id, state["job_id"], req, now, Provenance("1.0.0-import", None, 1))
    write_state(
        conn,
        state["job_id"],
        {**state, "log": state.get("log", []), "trace": state.get("trace", [])},
        None,
        now + state.get("elapsed_s", 0),
        True,
    )
