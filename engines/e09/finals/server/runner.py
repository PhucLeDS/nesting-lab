"""Runs one job on the calling thread, start to finish, and leaves it in a terminal state (never raises)."""

from __future__ import annotations
import logging, time, traceback
from .job import Job
from .kinds import RUNNERS
from .planner import Infeasible

log = logging.getLogger("cutplan.runner")


EARLY_STOP = "Lượt tính bị dừng trước khi có kế hoạch đầu tiên. Bấm tính lại và chờ thêm vài giây rồi hãy dừng."


def execute(job: Job):
    job.t0 = time.time()
    job.status = "running"
    job.phase = "Đang tính"
    try:
        RUNNERS[job.kind](job)
        _keep_valid_plans(job)
        _finish(job, "done", "Hoàn tất")
    except Infeasible as e:
        early = job.stop_flag and str(e).startswith(
            ("Không tìm được sơ đồ hợp lệ", "Không ghép được các sơ đồ")
        )  # the user stopped before the first plan: nothing is wrong with the order
        _finish(
            job, "infeasible", "Đã dừng" if early else "Không có phương án khả thi", EARLY_STOP if early else str(e)
        )
    except Exception as e:
        log.error("job %s (%s) failed:\n%s", job.id, job.kind, traceback.format_exc())
        _finish(job, "error", "Lỗi", str(e) or type(e).__name__)


def _keep_valid_plans(job: Job):
    """Plans the independent validator rejects are dropped (unless none passes, then the user sees why)."""
    bad = [p for p in job.plans if not p["validation"]["ok"]]
    if bad:
        job.say(f"Loại {len(bad)} phương án không qua kiểm tra độc lập")
    job.plans = [p for p in job.plans if p["validation"]["ok"]] or job.plans


def _finish(job: Job, status: str, phase: str, error: str | None = None):
    """The status is set last: a poll that sees a terminal status sees the complete job."""
    job.t1 = time.time()
    for plan in job.plans:
        plan["metrics"]["time_min"] = job.elapsed() / 60
    job.error, job.phase = error, phase
    job.outcome = "stopped" if job.stop_flag else "completed"
    if job.persist:
        job.saved = job.persist(
            job, status
        )  # saved before the web app can see the end, so `saved` is already right when it does
    job.status = status


def run_job(request: dict) -> Job:
    """Validate a JobRequest-shaped dict, run it to the end on this thread and return the finished Job (for scripts and benchmarks)."""
    from .schemas import JobRequest

    job = Job(JobRequest(**request).model_dump())
    execute(job)
    return job
