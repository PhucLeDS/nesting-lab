"""Keeping the file small: old jobs, too many jobs per workspace, a file over its size cap. Running and queued jobs are never touched."""

from __future__ import annotations
import logging, time

log = logging.getLogger("cutplan.db")
FINISHED = "('done','error','infeasible')"
BATCH = 20  # jobs deleted per transaction when shrinking by size, so a write never takes long


def run(db, retention_days: int, max_jobs_per_workspace: int, max_db_bytes: int, now: float | None = None) -> dict:
    now = now or time.time()
    removed = {"expired": 0, "over_quota": 0, "over_size": 0, "orders": 0, "workspaces": 0}
    cutoff = now - retention_days * 86400
    with db.write() as c:
        removed["expired"] = c.execute(
            f"DELETE FROM jobs WHERE status IN {FINISHED} AND created_at < ?", (cutoff,)
        ).rowcount
        removed["over_quota"] = c.execute(
            f"DELETE FROM jobs WHERE id IN (SELECT id FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY workspace_id ORDER BY created_at DESC) AS n FROM jobs "
            f"WHERE status IN {FINISHED}) WHERE n > ?)",
            (max_jobs_per_workspace,),
        ).rowcount
    while db.size_bytes() > max_db_bytes:
        with db.write() as c:
            n = c.execute(
                f"DELETE FROM jobs WHERE id IN (SELECT id FROM jobs WHERE status IN {FINISHED} ORDER BY created_at LIMIT ?)",
                (BATCH,),
            ).rowcount
            c.execute("PRAGMA incremental_vacuum(2000)")
        removed["over_size"] += n
        if n == 0:
            break
    with db.write() as c:
        # an order with no job left is only history of history: drop it a day later; a workspace nobody used for the whole retention period goes too
        removed["orders"] = c.execute(
            "DELETE FROM orders WHERE last_used < ? AND NOT EXISTS (SELECT 1 FROM jobs WHERE order_id = orders.id)",
            (now - 86400,),
        ).rowcount
        removed["workspaces"] = c.execute(
            "DELETE FROM workspaces WHERE last_seen < ? AND NOT EXISTS (SELECT 1 FROM orders WHERE workspace_id = workspaces.id)",
            (cutoff,),
        ).rowcount
    if any(removed.values()):
        log.info("retention removed %s", {k: v for k, v in removed.items() if v})
    return removed
