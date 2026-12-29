"""What the rest of the server calls. Writes are best effort: if the disk refuses, the job keeps running and is flagged as not saved."""

from __future__ import annotations
import functools, logging, sqlite3, time
from pathlib import Path
from typing import Callable, Optional
from . import jobs_repo, orders_repo, plans_repo, retention, workspaces_repo
from .codec import digest
from .database import Database, StorageError
from .jobs_repo import Provenance

log = logging.getLogger("cutplan.db")
INTERRUPTED_TEXT = "Máy chủ đã khởi động lại khi lượt tính này đang chạy."


def best_effort(fn):
    """Storage trouble becomes `False` for the caller instead of an exception inside the solver's thread."""

    @functools.wraps(fn)
    def wrapper(self, *a, **kw):
        try:
            return fn(self, *a, **kw)
        except (StorageError, sqlite3.Error) as e:
            if not isinstance(e, StorageError):
                self.db._note_failure(e)
            return False

    return wrapper


class Store:
    def __init__(self, path: Path, provenance: Provenance, retention_args: tuple[int, int, int]):
        self.db = Database(path)
        self.prov = provenance
        self.retention_args = retention_args

    def close(self):
        self.db.close()

    @property
    def saving(self) -> bool:
        return self.db.saved_ok

    # ---- workspaces
    def open_workspace(self, token: Optional[str], create: bool) -> tuple[Optional[int], Optional[str]]:
        """(workspace id, new token or None). A known token is used as is; otherwise a workspace is created when `create`."""
        if token:
            with self.db.read() as c:
                found = workspaces_repo.find(c, token)
            if found:
                if found[1] < time.time() - workspaces_repo.TOUCH_EVERY_S:
                    self._touch(found[0])
                return found[0], None
        if not create:
            return None, None
        with self.db.write() as c:
            workspace_id, new_token = workspaces_repo.create(c)
        return workspace_id, new_token

    @best_effort
    def _touch(self, workspace_id: int):
        with self.db.write() as c:
            workspaces_repo.touch(c, workspace_id)

    def usage(self, workspace_id: int) -> dict:
        with self.db.read() as c:
            return workspaces_repo.usage(c, workspace_id)

    def delete_workspace(self, workspace_id: int):
        with self.db.write() as c:
            workspaces_repo.delete(c, workspace_id)

    # ---- jobs (written by the queue)
    @best_effort
    def start_job(self, job) -> bool:
        with self.db.write() as c:
            order_id = orders_repo.upsert(c, job.workspace_id, job.req["input"], job.name)
            jobs_repo.insert_job(
                c, job.workspace_id, order_id, job.id, job.req, job.created_at, self.prov, job.parent_job_id
            )
        return True

    @best_effort
    def checkpoint(self, job) -> bool:
        with self.db.write() as c:
            jobs_repo.write_state(c, job.id, job.state(), job.t0, None, with_plans=False)
        return True

    @best_effort
    def finish(self, job, status: str) -> bool:
        state = {**job.state(), "status": status, "progress": 1.0}
        with self.db.write() as c:
            jobs_repo.write_state(c, job.id, state, job.t0, job.t1, with_plans=True)
        return True

    @best_effort
    def run_retention(self) -> bool:
        retention.run(self.db, *self.retention_args)
        return True

    def recover_interrupted(self, plan_from_checkpoint: Callable[[dict, dict], Optional[dict]]) -> int:
        """Jobs still marked queued/running belong to a server that stopped. Mark them interrupted; keep the last best layout as a plan when there is one."""
        with self.db.read() as c:
            ids = [r[0] for r in jobs_repo.active_rows(c)]
        for job_id in ids:
            with self.db.read() as c:
                state, req = jobs_repo.load_state(c, job_id, None), jobs_repo.load_request(c, job_id)
            plan = None
            if state["preview"] and not state["plans"]:
                try:
                    plan = plan_from_checkpoint(req, state)
                except Exception:
                    plan = None  # a damaged checkpoint must not stop the server from starting
            has_curve = bool(
                (state.get("curve") or {}).get("points")
            )  # a table_curve job keeps the points it had computed
            state.update(
                plans=[plan] if plan else [],
                status="done" if plan or has_curve else "error",
                phase="Bị gián đoạn",
                progress=1.0,
                outcome="interrupted",
                interrupted=True,
                error=None if plan or has_curve else INTERRUPTED_TEXT,
            )
            with self.db.write() as c:
                jobs_repo.write_state(c, job_id, state, None, time.time(), with_plans=True)
        return len(ids)

    # ---- reads for the API
    def job_state(self, job_id: str, workspace_id: int) -> Optional[dict]:
        with self.db.read() as c:
            return jobs_repo.load_state(c, job_id, workspace_id)

    def job_request(self, job_id: str) -> Optional[dict]:
        with self.db.read() as c:
            return jobs_repo.load_request(c, job_id)

    def list_jobs(self, workspace_id: int, limit: int, offset: int, order_id=None, kind=None):
        with self.db.read() as c:
            return jobs_repo.list_jobs(c, workspace_id, limit, offset, order_id, kind)

    def job_status(self, workspace_id: int, job_id: str) -> Optional[str]:
        with self.db.read() as c:
            return jobs_repo.status_of(c, workspace_id, job_id)

    def count_jobs(self) -> int:
        with self.db.read() as c:
            return c.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]

    def list_orders(self, workspace_id: int, limit: int, offset: int):
        with self.db.read() as c:
            return orders_repo.list_orders(c, workspace_id, limit, offset)

    def get_order(self, workspace_id: int, order_id: int) -> Optional[dict]:
        with self.db.read() as c:
            order = orders_repo.get(c, workspace_id, order_id)
            if order:
                order["jobs"] = jobs_repo.jobs_of_order(c, workspace_id, order_id, 100, 0)
            return order

    def order_input(self, workspace_id: int, order_id: int) -> Optional[dict]:
        with self.db.read() as c:
            return orders_repo.input_of(c, order_id) if orders_repo.get(c, workspace_id, order_id) else None

    def compare(self, workspace_id: int, order_id: int, limit: int, everything: bool) -> Optional[dict]:
        with self.db.read() as c:
            order = orders_repo.get(c, workspace_id, order_id)
            return (
                None
                if order is None
                else {"order": order, "plans": plans_repo.compare(c, workspace_id, order_id, limit, everything)}
            )

    def plans_of_job(self, workspace_id: int, job_id: str) -> Optional[list[dict]]:
        with self.db.read() as c:
            return plans_repo.list_for_job(c, job_id) if jobs_repo.owner(c, job_id) == workspace_id else None

    def plan(self, workspace_id: int, job_id: str, code: str) -> Optional[dict]:
        with self.db.read() as c:
            row = plans_repo.plan_row(c, job_id, code) if jobs_repo.owner(c, job_id) == workspace_id else None
            return plans_repo.full(c, row) if row else None

    def shared_plan(self, token: str) -> Optional[dict]:
        with self.db.read() as c:
            row = c.execute("SELECT * FROM plans WHERE share_hash=?", (digest(token),)).fetchone()
            if row is None:
                return None
            job = c.execute(
                "SELECT order_id, kind, mode, max_layers, max_sets, max_length, created_at FROM jobs WHERE id=?",
                (row["job_id"],),
            ).fetchone()
            order = c.execute("SELECT name, cloth_width FROM orders WHERE id=?", (job["order_id"],)).fetchone()
            shown = {
                k: v for k, v in plans_repo.full(c, row).items() if k != "job_id"
            }  # a shared link reveals the plan, not where it came from
            return {
                "plan": shown,
                "order": {
                    "name": order["name"],
                    "W": order["cloth_width"],
                    "order": orders_repo.positive(orders_repo._quantities(c, [job["order_id"]])[job["order_id"]]),
                },
                "job": {
                    "kind": job["kind"],
                    "mode": job["mode"],
                    "limits": {k: job[k] for k in ("max_layers", "max_sets", "max_length")},
                    "created_at": job["created_at"],
                },
            }

    # ---- writes for the API
    def save_edited_plan(
        self, workspace_id: int, job_id: str, parent_code: str, plan: dict, note: str
    ) -> Optional[dict]:
        """`plan` was built and validated by the server from the client's placements. The code is chosen here."""
        with self.db.write() as c:
            if jobs_repo.owner(c, job_id) != workspace_id:
                return None
            parent = plans_repo.plan_row(c, job_id, parent_code)
            code, rank = plans_repo.next_edited_code(c, job_id)
            pk = plans_repo.insert_plan(
                c,
                job_id,
                {**plan, "id": code, "recommended": False},
                rank,
                "edited",
                parent["id"] if parent else None,
                note,
            )
            return plans_repo.full(c, c.execute("SELECT * FROM plans WHERE id=?", (pk,)).fetchone())

    def update_plan(
        self, workspace_id: int, job_id: str, code: str, name: Optional[str], note: Optional[str]
    ) -> Optional[dict]:
        with self.db.write() as c:
            row = plans_repo.plan_row(c, job_id, code) if jobs_repo.owner(c, job_id) == workspace_id else None
            if row is None:
                return None
            c.execute(
                "UPDATE plans SET name=?, note=? WHERE id=?",
                (name if name is not None else row["name"], note if note is not None else row["note"], row["id"]),
            )
            return plans_repo.summary(c, c.execute("SELECT * FROM plans WHERE id=?", (row["id"],)).fetchone())

    def delete_plan(self, workspace_id: int, job_id: str, code: str) -> Optional[bool]:
        """None = not found, False = an algorithm plan (cannot be deleted alone), True = deleted."""
        with self.db.write() as c:
            row = plans_repo.plan_row(c, job_id, code) if jobs_repo.owner(c, job_id) == workspace_id else None
            if row is None:
                return None
            if row["source"] != "edited":
                return False
            c.execute("DELETE FROM plans WHERE id=?", (row["id"],))
            return True

    def set_share(self, workspace_id: int, job_id: str, code: str, token: Optional[str]) -> Optional[dict]:
        with self.db.write() as c:
            row = plans_repo.plan_row(c, job_id, code) if jobs_repo.owner(c, job_id) == workspace_id else None
            if row is None:
                return None
            plans_repo.set_share(c, row["id"], digest(token) if token else None)
            return plans_repo.summary(c, c.execute("SELECT * FROM plans WHERE id=?", (row["id"],)).fetchone())

    def rename_job(self, workspace_id: int, job_id: str, name: str) -> bool:
        with self.db.write() as c:
            return jobs_repo.rename(c, workspace_id, job_id, name)

    def delete_job(self, workspace_id: int, job_id: str) -> bool:
        with self.db.write() as c:
            return jobs_repo.delete(c, workspace_id, job_id)

    def rename_order(self, workspace_id: int, order_id: int, name: str) -> bool:
        with self.db.write() as c:
            return orders_repo.rename(c, workspace_id, order_id, name)

    def delete_order(self, workspace_id: int, order_id: int) -> bool:
        with self.db.write() as c:
            return orders_repo.delete(c, workspace_id, order_id)

    def active_order_jobs(self, workspace_id: int, order_id: int) -> int:
        with self.db.read() as c:
            return c.execute(
                "SELECT COUNT(*) FROM jobs WHERE order_id=? AND workspace_id=? AND status IN ('queued','running')",
                (order_id, workspace_id),
            ).fetchone()[0]
