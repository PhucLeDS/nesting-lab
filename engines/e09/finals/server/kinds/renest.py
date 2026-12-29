"""kind=renest: nest again around pieces the user locked. Deleted pieces are put back by the software."""

from __future__ import annotations
import math, threading
from concurrent.futures import ThreadPoolExecutor
from ..core import Item, MarkerRun, Order, max_overlap, rot, to_placements
from ..job import Job
from ..plans import marker_length
from ..planner import PROCS, SAFE_OVERLAP, Infeasible

ROUNDS_PER_WORKER = 6


def run(job: Job):
    job.phase = "Giác lại phần chưa khóa"
    placements = job.req["placements"]
    locked = set(job.req.get("locked") or [])
    library = {(p["size"], p["id"]): p for p in job.o.pieces}
    layout = _Layout(job, placements, locked, library)
    layout.read_placements()
    layout.add_deleted_pieces()
    if layout.added:
        job.say(f"Phần mềm sẽ đặt {layout.added} chi tiết đã bị xóa")
    if locked:
        overlap, outside = max_overlap([placements[i] for i in sorted(locked)], job.o.W)
        if overlap > 0.01 or outside > 0.01:
            raise Infeasible("Các chi tiết đang khóa chồng lên nhau hoặc nằm ngoài vải. Hãy mở khóa hoặc dời chúng.")
    counts: dict = {}
    for size in layout.set_sizes.values():
        counts[size] = counts.get(size, 0) + 1
    order = job.o = Order.parse({**job.req["input"], "order": counts}, job.o.name)
    width = max(max(x for q in placements for x, _ in q["vertices"]), layout.right_edge) + 0.1
    best_length, best_placements = _NestAround(job, order, layout, counts, width).run()
    if best_placements is None:
        raise Infeasible("Không giác lại được quanh các chi tiết đang khóa. Hãy mở khóa bớt chi tiết.")
    if job.lim["max_length"] and best_length > job.lim["max_length"]:
        raise Infeasible(f"Sơ đồ sau khi giác lại dài {best_length:.0f} mm, vượt chiều dài bàn cắt.")
    job.plans = [
        job.make_plan(
            order,
            [(counts, 1, best_placements)],
            "R1",
            "Sơ đồ giác lại",
            "Giữ nguyên các chi tiết đã khóa",
            True,
            whole_order=False,
        )
    ]


def angle_error(placed_vertices: list, piece_vertices: list, deg: int) -> float:
    """How badly the library shape turned by `deg` matches the shape on the marker (edge offsets from vertex 0)."""
    turned = rot(piece_vertices, deg)
    (x0, y0), (u0, w0) = placed_vertices[0], turned[0]
    return sum(abs((x - x0) - (u - u0)) + abs((y - y0) - (w - w0)) for (x, y), (u, w) in zip(placed_vertices, turned))


class _Layout:
    """Engine items + a warm start built from the marker the user sees. `pinned` are the engine items that must not move."""

    def __init__(self, job: Job, placements: list, locked: set, library: dict):
        self.job, self.placements, self.locked, self.library = job, placements, locked, library
        self.items: list[Item] = []
        self.warm: list = []
        self.pinned: list = []
        self.set_sizes: dict = {}
        self.set_angle: dict = {}
        self.added = 0
        self.home: dict = {}  # home: pinned engine item -> its index in placements
        self.right_edge = max(x for q in placements for x, _ in q["vertices"])
        self._item_index: dict = {}

    def _item_for(self, key, size, piece, angles) -> int:
        if key not in self._item_index:
            self._item_index[key] = len(self.items)
            self.items.append(Item(size, piece, angles, []))
        return self._item_index[key]

    def _allowed_angles(self, size: str, piece_id: str, current: int) -> list:
        fixed = self.job.prot.get((size, piece_id))
        if self.job.mode == "one_way":
            return [0.0]
        if self.job.mode == "per_set":
            return [float(current)]
        return [float(fixed)] if fixed is not None else [0.0, 180.0]

    def _error(self, q: dict, deg: int) -> float:
        piece = self.library[(q["size"], q["piece_id"])]
        if len(piece["vertices"]) != len(q["vertices"]):
            raise ValueError(f"Chi tiết {q['piece_id']} cỡ {q['size']} không khớp với rập")
        return angle_error(q["vertices"], piece["vertices"], deg)

    def _placed_angle(self, q: dict) -> int:
        """0 or 180 for one piece, from the mode: nearly symmetric pieces are ambiguous alone, so per_set uses the whole set."""
        if self.job.mode == "one_way":
            return 0
        if self.job.mode == "per_set":
            return self.set_angle[q["set_id"]]
        return min((0, 180), key=lambda deg: self._error(q, deg))

    def read_placements(self):
        for set_id in {q["set_id"] for q in self.placements}:
            members = [q for q in self.placements if q["set_id"] == set_id]
            self.set_angle[set_id] = min((0, 180), key=lambda deg: sum(self._error(q, deg) for q in members))
        for i, q in enumerate(self.placements):
            piece = self.library[(q["size"], q["piece_id"])]
            V = q["vertices"]
            deg = self._placed_angle(q)
            q["rotation"] = deg
            first = rot(piece["vertices"], deg)[0]
            tx, ty = V[0][0] - first[0], V[0][1] - first[1]
            self.set_sizes.setdefault(q["set_id"], q["size"])
            angles = self._allowed_angles(q["size"], q["piece_id"], deg)
            if i in self.locked:
                key, angles = ("pin", i), [float(deg)]
            else:
                key = (q["size"], q["piece_id"], angles[0] if len(angles) == 1 else -1)
            new = key not in self._item_index
            idx = self._item_for(key, q["size"], piece, angles)
            if new and i in self.locked:
                self.pinned.append(idx)
                self.home[idx] = i
            self.items[idx].slots.append(q["set_id"])
            self.warm.append((idx, float(deg) if float(deg) in angles else angles[0], tx, ty))

    def add_deleted_pieces(self):
        """Pieces missing from a set are appended past the right end of the marker; the engine then packs them in."""
        job = self.job
        have: dict = {}
        for q in self.placements:
            have[(q["set_id"], q["piece_id"])] = have.get((q["set_id"], q["piece_id"]), 0) + 1
        right = self.right_edge
        for set_id, size in sorted(self.set_sizes.items()):
            for piece in [p for p in job.o.pieces if p["size"] == size and int(p["quantity"]) > 0]:
                for _ in range(int(piece["quantity"]) - have.get((set_id, piece["id"]), 0)):
                    fixed = job.prot.get((size, piece["id"]))
                    deg = float(
                        self.set_angle[set_id]
                        if job.mode == "per_set"
                        else 0.0
                        if job.mode == "one_way"
                        else fixed
                        if fixed is not None
                        else 0.0
                    )
                    angles = [deg] if job.mode != "free" or fixed is not None else [0.0, 180.0]
                    idx = self._item_for(
                        (size, piece["id"], angles[0] if len(angles) == 1 else -1), size, piece, angles
                    )
                    turned = rot(piece["vertices"], deg)
                    x0 = min(x for x, _ in turned)
                    x1 = max(x for x, _ in turned)
                    y0 = min(y for _, y in turned)
                    height = max(y for _, y in turned) - y0
                    self.items[idx].slots.append(set_id)
                    self.warm.append((idx, deg, right + 1.0 - x0, max(0.0, (job.o.W - height) / 2) - y0))
                    right += (x1 - x0) + 1.0
                    self.added += 1
        self.right_edge = right


class _NestAround:
    """PROCS engine runs in parallel; each keeps improving the best layout found so far, locked pieces pinned."""

    def __init__(self, job: Job, order: Order, layout: _Layout, counts: dict, width: float):
        self.job, self.order, self.layout, self.counts = job, order, layout, counts
        self.width = width
        self.best_length = math.inf
        self.best_placements = None
        self.lock = threading.Lock()
        self._start_from_valid_layout()

    def _start_from_valid_layout(self):
        """Never return something longer than the layout the user already has, when that one is valid and complete."""
        placements = self.job.req["placements"]
        if self.layout.added:
            return
        overlap, outside = max_overlap(placements, self.order.W)
        if overlap <= SAFE_OVERLAP and outside <= SAFE_OVERLAP:
            self.best_length, self.best_placements = marker_length(placements), placements

    def run(self):
        with ThreadPoolExecutor(PROCS) as pool:
            list(pool.map(self._worker, range(PROCS)))
        return self.best_length, self.best_placements

    def _worker(self, index: int):
        job = self.job
        start = {"strip_width": self.width, "items": self.layout.warm}
        round_ = 0
        while job.elapsed() < job.budget - 1.5 and not job.stop_flag and round_ < ROUNDS_PER_WORKER:
            left = job.budget - job.elapsed()
            run = MarkerRun(
                self.order,
                self.layout.items,
                max(1.0, left * 0.5 if left > 10 else left - 0.5),
                77 * index + round_,
                1,
                0.5,
                start,
                self.layout.pinned,
            )
            job.add_stopper(run.stop)
            killer = threading.Timer(max(0.5, left), run.stop)
            killer.start()
            try:
                result = run.run()
            finally:
                killer.cancel()
            round_ += 1
            if result and (improved := self._offer(result[1])):
                start = {"strip_width": improved + 0.1, "items": [(int(a), b, c, d) for a, b, c, d in result[1]]}

    def _offer(self, placed: list) -> float | None:
        """Keep the layout if it is shorter and has no overlap beyond tolerance; returns its length when kept."""
        job = self.job
        layout = to_placements(self.layout.items, placed, shift=False)
        for out, (item, *_) in zip(
            layout, placed
        ):  # locked pieces keep their exact input coordinates (the engine works in f32)
            if int(item) in self.layout.home:
                out["vertices"] = self.job.req["placements"][self.layout.home[int(item)]]["vertices"]
        length = max(x for q in layout for x, _ in q["vertices"])
        overlap, outside = max_overlap(layout, self.order.W)
        with self.lock:
            if not (length < self.best_length - 1e-6 and overlap <= SAFE_OVERLAP and outside <= SAFE_OVERLAP):
                return None
            self.best_length, self.best_placements = length, layout
            efficiency = 100 * sum(self.order.kit_area[s] * c for s, c in self.counts.items()) / (length * self.order.W)
            job.set_preview(self.counts, length, efficiency, layout)
            job.note_efficiency(efficiency)
            job.say(f"Dài {length / 1000:.3f} m, hiệu suất {efficiency:.2f}%")
        return length
