"""Orders: the exam input a person worked on. The same input in the same workspace is one order (content hash); every run is still a new job."""

from __future__ import annotations
import time
from typing import Optional
from . import codec
from ..sizes import sort_sizes


def upsert(conn, workspace_id: int, inp: dict, name: str) -> int:
    """Find or create the order for this input; returns its id. The first name given sticks (jobs carry their own names)."""
    digest = codec.content_hash(inp)
    now = time.time()
    row = conn.execute(
        "SELECT id FROM orders WHERE workspace_id=? AND content_hash=?", (workspace_id, digest)
    ).fetchone()
    if row:
        conn.execute("UPDATE orders SET last_used=? WHERE id=?", (now, row["id"]))
        return row["id"]
    conn.execute(
        "INSERT INTO orders (workspace_id, name, cloth_width, input_blob, content_hash, created_at, last_used) VALUES (?,?,?,?,?,?,?)",
        (workspace_id, name, inp["W"], codec.pack(inp), digest, now, now),
    )
    order_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.executemany(
        "INSERT INTO order_quantities (order_id, size, quantity) VALUES (?,?,?)",
        [(order_id, s, int(q)) for s, q in inp["order"].items()],
    )
    return order_id


def _quantities(conn, ids: list[int]) -> dict:
    out: dict = {i: {} for i in ids}
    for r in (
        conn.execute(
            f"SELECT order_id, size, quantity FROM order_quantities WHERE order_id IN ({','.join('?' * len(ids))})", ids
        )
        if ids
        else []
    ):
        out[r[0]][r[1]] = r[2]
    return out


def positive(quantities: dict) -> dict:
    """The sizes that are ordered, small to large (the rows come back in the order of the key, which is not the order of the sizes)."""
    return {s: quantities[s] for s in sort_sizes(quantities) if quantities[s] > 0}


def _view(row, quantities: dict) -> dict:
    return {
        "order_id": row["id"],
        "name": row["name"],
        "W": row["cloth_width"],
        "order": positive(quantities),
        "created_at": row["created_at"],
        "last_used": row["last_used"],
        "n_jobs": row["n_jobs"],
        "best_efficiency": row["best_efficiency"],
    }


# "tốt nhất" counts whole-plan runs only: a single marker (or a re-nest from the editor) is one part of a plan and always looks better than a whole order.
# Re-nest runs started from the hand editor are scratch work and are not counted as runs of the order.
_SELECT = (
    "SELECT o.*, (SELECT COUNT(*) FROM jobs j WHERE j.order_id = o.id AND j.kind <> 'renest') AS n_jobs, "
    "(SELECT MAX(p.efficiency) FROM plans p JOIN jobs j ON j.id = p.job_id WHERE j.order_id = o.id AND j.kind = 'plan' AND p.valid = 1) AS best_efficiency FROM orders o "
)


def list_orders(conn, workspace_id: int, limit: int, offset: int) -> tuple[list[dict], int]:
    rows = conn.execute(
        _SELECT + "WHERE o.workspace_id=? ORDER BY o.last_used DESC LIMIT ? OFFSET ?", (workspace_id, limit, offset)
    ).fetchall()
    q = _quantities(conn, [r["id"] for r in rows])
    total = conn.execute("SELECT COUNT(*) FROM orders WHERE workspace_id=?", (workspace_id,)).fetchone()[0]
    return [_view(r, q[r["id"]]) for r in rows], total


def get(conn, workspace_id: int, order_id: int) -> Optional[dict]:
    row = conn.execute(_SELECT + "WHERE o.workspace_id=? AND o.id=?", (workspace_id, order_id)).fetchone()
    return _view(row, _quantities(conn, [order_id])[order_id]) if row else None


def input_of(conn, order_id: int) -> dict:
    return codec.unpack(conn.execute("SELECT input_blob FROM orders WHERE id=?", (order_id,)).fetchone()[0])


def rename(conn, workspace_id: int, order_id: int, name: str) -> bool:
    return (
        conn.execute("UPDATE orders SET name=? WHERE id=? AND workspace_id=?", (name, order_id, workspace_id)).rowcount
        == 1
    )


def delete(conn, workspace_id: int, order_id: int) -> bool:
    return conn.execute("DELETE FROM orders WHERE id=? AND workspace_id=?", (order_id, workspace_id)).rowcount == 1
