"""The job queue: one optimisation at a time owns the whole machine, the others wait in arrival order.

Limits protect a public site: a total number of waiting jobs and a number of active jobs per address and per workspace.
"""

from __future__ import annotations
import collections, logging, threading, time
from typing import Optional
from . import core
from .job import Job
from .processes import kill_engine_children
from .runner import execute
from .settings import Settings
from .db import Store

log = logging.getLogger("cutplan.queue")
CHECKPOINT_EVERY_S = 5.0
SHUTDOWN_WAIT_S = 20.0
KEEP_DECISIONS = (
    30  # finished plan jobs whose log of model predictions stays in memory (not in the database; gone after a restart)
)
KEEP_UNSAVED = 20  # finished jobs the disk refused stay readable from memory (newest kept)


class QueueFull(Exception):
    """Raised on submit when the queue refuses another job; the message is shown to the user (HTTP 429)."""


class JobQueue:
    def __init__(self, settings: Settings, store: Store):
        self.settings, self.store = settings, store
        self._lock = threading.Condition()
        self._waiting: collections.deque[Job] = collections.deque()
        self._live: dict[str, Job] = {}
        self._unsaved: collections.OrderedDict[str, Job] = collections.OrderedDict()
        self._running: Optional[Job] = None
        self._closing = False
        self.decisions: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self._worker = threading.Thread(target=self._work, name="job-worker", daemon=True)
        self._worker.start()
        self._saver = threading.Thread(target=self._checkpoint_loop, name="job-checkpoint", daemon=True)
        self._saver.start()

    # ---- submitting and asking
    def submit(self, job: Job):
        with self._lock:
            if self._closing:
                raise QueueFull("Máy chủ đang tắt, hãy thử lại sau ít phút.")
            mine = sum(1 for j in self._live.values() if j.client == job.client)
            if job.client and mine >= self.settings.max_per_client:
                raise QueueFull(
                    f"Bạn đang có {mine} lượt tính chạy hoặc đang chờ (tối đa {self.settings.max_per_client}). Hãy đợi hoặc dừng bớt một lượt."
                )
            in_workspace = sum(1 for j in self._live.values() if j.workspace_id == job.workspace_id)
            if in_workspace >= self.settings.max_per_workspace:
                raise QueueFull(
                    f"Bạn đang có {in_workspace} lượt tính chạy hoặc đang chờ (tối đa {self.settings.max_per_workspace}). Hãy đợi hoặc dừng bớt một lượt."
                )
            if len(self._waiting) >= self.settings.max_queued:
                raise QueueFull(f"Hàng đợi đang đầy ({len(self._waiting)} lượt chờ). Hãy thử lại sau ít phút.")
            job.queue = self
            job.persist = self._persist_final
            self._live[job.id] = job
            self._waiting.append(job)
            job.saved = self.store.start_job(job)
            self._lock.notify_all()
        log.info("job %s queued kind=%s budget=%.0fs position=%d", job.id, job.kind, job.budget, len(self._waiting))

    def live(self, job_id: str) -> Optional[Job]:
        """A job that is waiting, running, or finished but not written to disk (so only memory has it)."""
        with self._lock:
            return self._live.get(job_id) or self._unsaved.get(job_id)

    def forget(self, job_id: str):
        """A finished job was deleted by its owner: stop serving it from memory (the worker may not have dropped it yet)."""
        with self._lock:
            self._unsaved.pop(job_id, None)
            if job_id in self._live and self._live[job_id].finished:
                self._live.pop(job_id)

    def ahead(self, job: Job) -> int:
        """Jobs that run before this one; the running job counts. 0 once this job runs."""
        with self._lock:
            if job not in self._waiting:
                return 0
            return list(self._waiting).index(job) + (1 if self._running else 0)

    def position_info(self, job: Job) -> dict:
        with self._lock:
            if job not in self._waiting:
                return {}
            before = list(self._waiting)[: list(self._waiting).index(job)]
            running_left = max(0.0, self._running.budget - self._running.elapsed()) if self._running else 0.0
            wait = running_left + sum(j.budget for j in before)
            return {
                "ahead": len(before) + (1 if self._running else 0),
                "queue_position": len(before) + 1,
                "queue_length": len(self._waiting),
                "wait_estimate_s": int(wait),
            }

    @property
    def length(self) -> int:
        with self._lock:
            return len(self._waiting)

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._running is not None

    # ---- stopping
    def stop(self, job: Job):
        """Queued: cancel at once. Running: end the search early and keep the best result found so far."""
        with self._lock:
            if job in self._waiting:
                self._waiting.remove(job)
                job.cancel_waiting()
                self._live.pop(job.id, None)
                self._save(job, final=True)
                log.info("job %s cancelled while queued", job.id)
                return
        job.request_stop()

    # ---- the worker
    def _work(self):
        while True:
            with self._lock:
                while not self._waiting and not self._closing:
                    self._lock.wait()
                if self._closing:
                    return
                job = self._running = self._waiting.popleft()
            log.info("job %s started kind=%s budget=%.0fs", job.id, job.kind, job.budget)
            execute(job)
            if not job.discard:
                self.store.run_retention()
            kill_engine_children(core.ENGINE)  # before the next job starts, or it would kill that job's engines
            with self._lock:
                self._live.pop(job.id, None)
                self._running = None
                if job.decisions and not job.discard:
                    self.decisions[job.id] = job.decisions
                    while len(self.decisions) > KEEP_DECISIONS:
                        self.decisions.popitem(last=False)
                if not job.saved and not job.discard:
                    self._unsaved[job.id] = job
                    self._unsaved.move_to_end(job.id)
                while len(self._unsaved) > KEEP_UNSAVED:
                    self._unsaved.popitem(last=False)
            self._retry_unsaved()
            log.info("job %s finished status=%s outcome=%s in %.1fs", job.id, job.status, job.outcome, job.elapsed())

    def _checkpoint_loop(self):
        """While a job runs, save its best-so-far now and then, so a crash still leaves something to show."""
        while True:
            with self._lock:
                if self._closing:
                    return
                self._lock.wait(CHECKPOINT_EVERY_S)
                job = self._running
            if job is not None and not job.finished:
                self._save(job, final=False)
            self.reap_orphans()

    def reap_orphans(self, now: float | None = None):
        """Stop jobs nobody has asked about for `orphan_s` seconds (the tab was closed): a running one ends early and keeps its best result, a waiting one is cancelled.
        A reload or a short network loss is far shorter than the limit, so the same job is simply picked up again. A poll from a background tab allows `orphan_hidden_s`."""
        limit, hidden = self.settings.orphan_s, self.settings.orphan_hidden_s
        if limit <= 0:
            return
        now = time.time() if now is None else now
        with self._lock:
            jobs = list(self._live.values())
        for job in jobs:
            if job.finished or job.stop_flag:
                continue
            if now - job.last_seen > (max(limit, hidden) if job.hidden_poll else limit):
                log.info("job %s: nobody watching for %.0fs, stopping", job.id, now - job.last_seen)
                job.say("Dừng vì không còn ai theo dõi lượt tính này (đã đóng trang). Kết quả tốt nhất được giữ lại.")
                self.stop(job)

    def _retry_unsaved(self):
        """When the disk works again, write the finished jobs that only memory had."""
        with self._lock:
            waiting = list(self._unsaved.values())
        for job in waiting:
            if job.discard or (self.store.start_job(job) and self.store.finish(job, job.status)):
                job.saved = not job.discard
                with self._lock:
                    self._unsaved.pop(job.id, None)

    def _persist_final(self, job: Job, status: str) -> bool:
        return not job.discard and self.store.finish(job, status)

    def _save(self, job: Job, final: bool):
        """Write the job's state; a refusal (disk full...) only marks the job as not saved. Nothing is written for a job whose owner deleted their data."""
        if job.discard:
            return
        job.saved = bool(self.store.finish(job, job.status) if final else self.store.checkpoint(job))

    def drop_workspace(self, workspace_id: int):
        """The owner deletes their data: cancel what waits, stop what runs, and make sure nothing of it is written afterwards."""
        with self._lock:
            mine = [j for j in self._live.values() if j.workspace_id == workspace_id]
        for job in mine:
            job.discard = True
            self.stop(job)

    # ---- shutdown
    def shutdown(self):
        """Stop the running job (its best result is saved), leave the waiting ones to be reported interrupted, kill engine processes."""
        with self._lock:
            self._closing = True
            running = self._running
            self._lock.notify_all()
        if running is not None:
            running.request_stop()
            self._wait_for(running)
        self._worker.join(timeout=2)
        kill_engine_children(core.ENGINE)

    def _wait_for(self, job: Job):
        end = time.time() + SHUTDOWN_WAIT_S
        while time.time() < end and self._running is job:
            time.sleep(0.1)
