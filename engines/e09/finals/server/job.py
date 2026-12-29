"""One optimisation job: its request, its live state (what the web app polls) and the controls the queue uses."""

from __future__ import annotations
import time, uuid
from typing import Callable
from .core import MODES, Order
from .plans import MarkerSpec, build_plan

TERMINAL = ("done", "error", "infeasible")
CANCELLED_TEXT = "Đã hủy trước khi bắt đầu tính."
INTERRUPTED_TEXT = "Máy chủ đã khởi động lại khi lượt tính này đang chạy."


class Job:
    """`req` is the validated JobRequest as a plain dict. The run functions in `kinds/` fill plans, trace, log and preview."""

    def __init__(self, req: dict, client: str = "", workspace_id: int = 0, job_id: str | None = None):
        self.id = job_id or uuid.uuid4().hex[:12]
        self.req = req
        self.kind = req["kind"]
        self.client = client
        self.workspace_id = workspace_id
        self.parent_job_id = req.get("parent_job_id")
        self.saved = True
        self.discard = False  # saved: False when the disk refused a write; discard: its owner deleted their data
        self.name = req.get("name") or ""
        self.mode = req["mode"]
        self.budget = float(req["time_budget_s"])
        self.o = Order.parse(req["input"], self.name)  # kinds that nest a subset replace this with the subset
        self.lim = dict(req["limits"])
        self.piece_rot = req["piece_rot"] if self.mode == "free" else []
        self.prot = {(r["size"], r["id"]): int(r["angle"]) for r in self.piece_rot}
        self.status = "queued"
        self.phase = "Đang chờ máy tính rảnh"
        self.error = None
        self.outcome = None
        self.log: list = []
        self.trace: list = []
        self.plans: list = []
        self.preview = None
        self.mixes = None
        self.curve = None
        self.decisions = None
        self.created_at = time.time()
        self.t0 = None
        self.t1 = None
        self.last_seen = time.time()
        self.hidden_poll = False  # when the web app last asked about this job (see JobQueue.reap_orphans)
        self.stop_flag = False
        self._stoppers: list[Callable[[], None]] = []
        self._preview_at = 0.0
        self.persist = None  # set by JobQueue: writes the final state, returns whether it was saved
        self.queue = None  # set by JobQueue.submit, answers "how many ahead of me?"
        self.check_request()

    def check_request(self):
        """Things that need the parsed order; a ValueError here becomes a 400 before the job is queued."""
        if self.mode not in MODES:
            raise ValueError("Chế độ chiều hướng không hợp lệ")
        have = {(p["size"], p["id"]) for p in self.req["input"]["pieces"]}
        sizes_with_pieces = {s for s, _ in have}
        if self.kind == "marker":
            missing = [s for s, v in (self.req.get("counts") or {}).items() if v > 0 and s not in sizes_with_pieces]
            if missing:
                raise ValueError("Không có rập cho cỡ " + ", ".join(missing))
        if self.kind == "renest":
            for q in self.req["placements"]:
                if (q["size"], q["piece_id"]) not in have:
                    raise ValueError(f"Không có rập {q['piece_id']} cỡ {q['size']}")

    # ---- progress reported by the run functions
    def elapsed(self) -> float:
        return 0.0 if self.t0 is None else (self.t1 or time.time()) - self.t0

    def say(self, msg: str):
        self.log.append({"t": round(self.elapsed(), 1), "msg": msg})

    def note_efficiency(self, pct: float):
        self.trace.append({"t": round(self.elapsed(), 1), "efficiency": round(pct, 3)})

    def set_preview(self, counts: dict, length_mm: float, efficiency: float, placements: list, force: bool = False):
        """The marker improved most recently (live view). At most one update per second unless forced."""
        now = time.time()
        if not force and now - self._preview_at < 1.0:
            return
        self._preview_at = now
        self.preview = {
            "counts": {s: int(v) for s, v in counts.items() if v},
            "length_mm": length_mm,
            "efficiency": efficiency,
            "placements": placements,
        }

    def preview_due(self) -> bool:
        return time.time() - self._preview_at >= 1.0

    def make_plan(
        self,
        order: Order,
        specs: list[MarkerSpec],
        plan_id: str,
        name: str,
        description: str,
        recommended: bool,
        whole_order: bool = True,
    ) -> dict:
        return build_plan(
            order,
            self.req,
            self.lim,
            self.mode,
            self.piece_rot,
            specs,
            plan_id=plan_id,
            name=name,
            description=description,
            recommended=recommended,
            whole_order=whole_order,
            minutes=self.elapsed() / 60,
        )

    def touch(self, hidden: bool = False):
        """Somebody is watching this job. `hidden`: the poll came from a background tab, whose timers the browser slows down."""
        self.last_seen = time.time()
        self.hidden_poll = hidden

    # ---- stopping
    def add_stopper(self, stop: Callable[[], None]):
        """Register how to end a running search early (kills its engine process). Called at once if a stop was already requested."""
        self._stoppers.append(stop)
        if self.stop_flag:
            stop()

    def request_stop(self):
        self.stop_flag = True
        for stop in list(self._stoppers):
            stop()

    # ---- what the API returns
    @property
    def finished(self) -> bool:
        return self.status in TERMINAL

    def state(self) -> dict:
        out = {
            "job_id": self.id,
            "kind": self.kind,
            "status": self.status,
            "error": self.error,
            "phase": self.phase,
            "progress": 1.0 if self.finished else min(0.99, self.elapsed() / self.budget),
            "elapsed_s": round(self.elapsed(), 1),
            "log": self.log[-200:],
            "trace": self.trace,
            "plans": self.plans,
            "ahead": 0,
            "preview": self.preview,
            "mixes": self.mixes,
            "outcome": self.outcome,
            "interrupted": False,
            "time_budget_s": self.budget,
            "saved": self.saved,
            "curve": self.curve,
        }
        if self.finished and self.decisions:
            out["decisions"] = self.decisions  # only when finished: the list is long for a poll
        if self.status == "queued" and self.queue:
            out.update(self.queue.position_info(self))
        return out

    def cancel_waiting(self):
        self.status, self.error, self.phase, self.outcome = "error", CANCELLED_TEXT, "Đã hủy", "cancelled"
        self.t1 = time.time()
