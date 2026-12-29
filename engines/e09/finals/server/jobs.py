"""Job service: what the HTTP routes call. Ties together the queue (who runs when), the store (what survives a restart), workspaces and the plan builder.

Every method that reads or changes data takes the caller's workspace id; another workspace's job, order or plan simply does not exist for it.
"""

from __future__ import annotations
import hashlib, logging, os, secrets, time
from typing import Optional
from . import core
from .core import Order
from .db import Provenance, Store
from .job import Job
from .limits import RateLimiter
from .plans import build_plan
from .scheduler import JobQueue, QueueFull
from .schemas import JobRequest, PlanVersionRequest
from .sizemap import match, names_of
from .sizes import SizeError
from .settings import Settings
from .workspace import current_workspace

log = logging.getLogger("cutplan.jobs")
__all__ = ["JOBS", "JobService", "QueueFull", "StoredJob", "BudgetError", "NotSaved"]


class BudgetError(ValueError):
    pass


class NotSaved(Exception):
    """The job exists but could not be written to disk, so stored-data features (versions, sharing) are unavailable for it."""


def _engine_version() -> Optional[str]:
    try:
        with open(core.ENGINE, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:12]
    except OSError:
        return None


class StoredJob:
    """A finished job read back from the database. Same read interface as Job where the API and the assistant need it."""

    def __init__(self, state: dict, store: Store):
        self._state, self._store = state, store
        self.id = state["job_id"]
        self.finished = True

    def state(self) -> dict:
        return self._state

    @property
    def req(self) -> dict:
        return self._store.job_request(self.id) or {}


class JobService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.started = time.time()
        self.limiter = RateLimiter()
        prov = Provenance(settings.version, _engine_version(), settings.cores)
        self.store = Store(
            settings.data_dir / "jobs.db",
            prov,
            (settings.retention_days, settings.max_jobs_per_workspace, settings.max_db_bytes),
        )
        n = self.store.recover_interrupted(_plan_from_checkpoint)
        if n:
            log.warning("%d job(s) were running when the server stopped; marked as interrupted", n)
        self.store.run_retention()
        self.queue = JobQueue(settings, self.store)

    def close(self):
        self.queue.shutdown()
        self.store.close()

    # ---- jobs
    def submit(self, request: JobRequest, client: str, workspace_id: int) -> Job:
        """ValueError / BudgetError -> 400, QueueFull -> 429."""
        s = self.settings
        lo, hi = s.min_budget_s, s.max_budget_s
        if not lo <= request.time_budget_s <= hi:
            raise BudgetError(f"time_budget_s phải từ {lo} đến {hi} giây")
        if request.parent_job_id and self.store.job_status(workspace_id, request.parent_job_id) is None:
            raise ValueError("parent_job_id không phải lượt tính của bạn")
        if not (
            self.limiter.allow(f"ws:{workspace_id}", s.submits_per_min, 60)
            and self.limiter.allow(f"addr:{client}", s.submits_per_min * 3, 60)
        ):
            raise QueueFull("Bạn bấm tính quá nhanh. Hãy đợi một chút rồi thử lại.")
        if self.store.usage(workspace_id)["bytes"] > s.max_workspace_bytes:
            raise QueueFull(
                f"Dữ liệu đã lưu của bạn vượt {s.max_workspace_bytes // (1024 * 1024)} MB. Hãy xóa bớt lượt tính cũ (DELETE /api/jobs/{{id}}) rồi thử lại."
            )
        job = Job(request.model_dump(), client, workspace_id)
        self.queue.submit(job)
        return job

    def get(self, job_id: str, workspace_id: Optional[int]) -> Optional[Job | StoredJob]:
        """The caller's own job (running, waiting or stored); anything else, including another workspace's id, is None."""
        if workspace_id is None:
            return None
        live = self.queue.live(job_id)
        if live is not None:
            return live if live.workspace_id == workspace_id else None
        state = self.store.job_state(job_id, workspace_id)
        if state and job_id in self.queue.decisions and "decisions" not in state:
            state = {**state, "decisions": self.queue.decisions[job_id]}  # kept in memory only: no schema change
        return StoredJob(state, self.store) if state else None

    def stop(self, job: Job | StoredJob) -> dict:
        if isinstance(job, Job):
            self.queue.stop(job)
        return job.state()

    def delete_job(self, workspace_id: int, job_id: str) -> Optional[bool]:
        """None = not yours / not found, False = still queued or running (stop it first), True = deleted."""
        live = self.queue.live(job_id)
        if live is not None and live.workspace_id != workspace_id:
            return None  # in memory, but of someone else: the same answer as an unknown id
        if live is not None and not live.finished:
            return False
        if live is not None:
            self.queue.forget(job_id)
        if self.store.job_status(workspace_id, job_id) is None:
            return None if live is None else True
        return self.store.delete_job(workspace_id, job_id)

    def delete_order(self, workspace_id: int, order_id: int) -> Optional[bool]:
        if self.store.get_order(workspace_id, order_id) is None:
            return None
        if self.store.active_order_jobs(workspace_id, order_id):
            return False
        return self.store.delete_order(workspace_id, order_id)

    def delete_workspace(self, workspace_id: int) -> dict:
        """ "Delete my data": stop and drop running jobs, remove every row of the workspace."""
        self.queue.drop_workspace(workspace_id)
        usage = self.store.usage(workspace_id)
        self.store.delete_workspace(workspace_id)
        return usage

    # ---- plans: the saved versions
    def plan(self, workspace_id: int, job_id: str, code: Optional[str]) -> Optional[dict]:
        """A plan with geometry. code None = the recommended plan. Edited versions only exist in the database."""
        job = self.get(job_id, workspace_id)
        if job is None:
            return None
        plans = job.state()["plans"]
        if code is None:
            return plans[0] if plans else None
        found = next((p for p in plans if p["id"] == code), None)
        return found or self.store.plan(workspace_id, job_id, code)

    def save_version(
        self, workspace_id: int, job_id: str, parent_code: str, body: PlanVersionRequest
    ) -> Optional[dict]:
        """Validate and measure the edited layout, then save it as a new plan of the same job. ValueError -> 400, NotSaved -> 409."""
        job = self.get(job_id, workspace_id)
        if job is None:
            return None
        state = job.state()
        if state["status"] != "done":
            raise ValueError("Chỉ lưu bản chỉnh tay cho lượt tính đã xong.")
        parent = self.store.plan(workspace_id, job_id, parent_code)
        if parent is None:
            raise (
                NotSaved()
                if any(p["id"] == parent_code for p in state["plans"])
                else ValueError(f"Không có phương án {parent_code}")
            )
        req = job.req
        names = names_of(req["input"])
        try:
            edited = {
                m.marker_id: [{**q.model_dump(exclude_none=True), "size": match(q.size, names)} for q in m.placements]
                for m in body.markers
            }  # the sizes of the order, whatever spelling the page sent
        except SizeError as e:
            raise ValueError(str(e))
        unknown = sorted(set(edited) - {m["marker_id"] for m in parent["markers"]})
        if unknown:
            raise ValueError("Không có sơ đồ số " + ", ".join(map(str, unknown)) + " trong phương án này")
        specs = [(m["counts"], m["layers"], edited.get(m["marker_id"], m["placements"])) for m in parent["markers"]]
        whole = req["kind"] == "plan"
        order_input = req["input"] if whole else {**req["input"], "order": {s: n for s, n in specs[0][0].items() if n}}
        plan = build_plan(
            Order.parse(order_input, req.get("name") or ""),
            req,
            req["limits"],
            req["mode"],
            req["piece_rot"] if req["mode"] == "free" else [],
            specs,
            plan_id="V",
            name=body.name or f"Bản chỉnh tay từ {parent_code}",
            description=f"Chỉnh tay từ phương án {parent_code}",
            recommended=False,
            whole_order=whole,
            minutes=parent["metrics"]["time_min"],
        )
        if self.store.usage(workspace_id)["bytes"] > self.settings.max_workspace_bytes:
            raise QueueFull("Dữ liệu đã lưu của bạn đã đầy. Hãy xóa bớt lượt tính cũ.")
        return self.store.save_edited_plan(workspace_id, job_id, parent_code, plan, body.note)

    def share(self, workspace_id: int, job_id: str, code: str) -> Optional[dict]:
        token = secrets.token_urlsafe(24)
        plan = self.store.set_share(workspace_id, job_id, code, token)
        return None if plan is None else {"token": token, "path": f"/api/shared/{token}", "plan": plan}

    # ---- operations
    def health(self) -> dict:
        present = os.path.isfile(core.ENGINE) and os.access(core.ENGINE, os.X_OK)
        return {
            "status": "ok" if present and self.store.saving else "degraded",
            "version": self.settings.version,
            "engine_present": present,
            "cores": self.settings.cores,
            "queue_length": self.queue.length,
            "running": self.queue.busy,
            "max_queued": self.settings.max_queued,
            "stored_jobs": self.store.count_jobs(),
            "saving": self.store.saving,
            "uptime_s": int(time.time() - self.started),
        }


def _plan_from_checkpoint(req: dict, state: dict) -> Optional[dict]:
    """The best layout a marker / re-nest job had when the server stopped, as a plan (same checks as a finished job)."""
    if req["kind"] not in ("marker", "renest"):
        return None
    preview = state["preview"]
    order = Order.parse({**req["input"], "order": preview["counts"]}, req.get("name") or "")
    pieces = req["piece_rot"] if req["mode"] == "free" else []
    plan_id, name = ("M1", "Sơ đồ theo tỷ lệ cỡ") if req["kind"] == "marker" else ("R1", "Sơ đồ giác lại")
    return build_plan(
        order,
        req,
        req["limits"],
        req["mode"],
        pieces,
        [(preview["counts"], 1, preview["placements"])],
        plan_id=plan_id,
        name=name,
        description="Sơ đồ tốt nhất trước khi máy chủ dừng",
        recommended=True,
        whole_order=False,
        minutes=state["elapsed_s"] / 60,
    )


class JobRegistry(dict):
    """`JOBS.get(id)` for the assistant: the caller's job by id, live or stored. Items put in by hand win (the assistant tests rely on that)."""

    service: Optional[JobService] = None

    def get(self, job_id, default=None):
        if job_id in self:
            return self[job_id]
        found = self.service.get(job_id, current_workspace.get()) if self.service and isinstance(job_id, str) else None
        return default if found is None else found


JOBS = JobRegistry()
