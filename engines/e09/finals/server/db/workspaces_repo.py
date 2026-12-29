"""Workspaces: one per browser, found by the hash of a random cookie token. No name, e-mail or address is stored."""

from __future__ import annotations
import secrets, time
from typing import Optional
from . import codec

TOUCH_EVERY_S = 600  # last_seen is refreshed at most every 10 minutes, to keep writes rare


def find(conn, token: str) -> Optional[tuple[int, float]]:
    row = conn.execute("SELECT id, last_seen FROM workspaces WHERE token_hash=?", (codec.digest(token),)).fetchone()
    return (row["id"], row["last_seen"]) if row else None


def create(conn) -> tuple[int, str]:
    token = secrets.token_urlsafe(32)
    now = time.time()
    conn.execute(
        "INSERT INTO workspaces (token_hash, created_at, last_seen) VALUES (?,?,?)", (codec.digest(token), now, now)
    )
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0], token


def touch(conn, workspace_id: int):
    conn.execute("UPDATE workspaces SET last_seen=? WHERE id=?", (time.time(), workspace_id))


def delete(conn, workspace_id: int):
    """Everything of this workspace goes with it (foreign keys cascade: orders, jobs, plans, markers)."""
    conn.execute("DELETE FROM workspaces WHERE id=?", (workspace_id,))


def usage(conn, workspace_id: int) -> dict:
    """What the workspace holds, for the "my data" view and the storage quota (blob sizes are what matters)."""
    one = lambda sql: conn.execute(sql, (workspace_id,)).fetchone()[0] or 0
    blobs = one("SELECT SUM(LENGTH(input_blob)) FROM orders WHERE workspace_id=?")
    blobs += one(
        "SELECT SUM(COALESCE(LENGTH(request_blob),0) + COALESCE(LENGTH(log_blob),0) + COALESCE(LENGTH(trace_blob),0) + COALESCE(LENGTH(preview_blob),0) + COALESCE(LENGTH(mixes_blob),0)) FROM jobs WHERE workspace_id=?"
    )
    blobs += one(
        "SELECT SUM(LENGTH(m.placements_blob)) FROM markers m JOIN plans p ON p.id=m.plan_id JOIN jobs j ON j.id=p.job_id WHERE j.workspace_id=?"
    )
    return {
        "orders": one("SELECT COUNT(*) FROM orders WHERE workspace_id=?"),
        "jobs": one("SELECT COUNT(*) FROM jobs WHERE workspace_id=?"),
        "plans": one("SELECT COUNT(*) FROM plans p JOIN jobs j ON j.id=p.job_id WHERE j.workspace_id=?"),
        "bytes": blobs,
    }
