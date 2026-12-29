"""Vòng chạy chính: từ đơn hàng ra ít nhất ba phương án cắt đã xếp thật.

Chiều dài của một tổ hợp cỡ chỉ biết chắc sau khi xếp. Vì vậy: ước lượng chiều dài mọi tổ hợp, chọn kế hoạch tốt nhất theo ước lượng,
xếp thử những tổ hợp mà kế hoạch đó cần, cập nhật ước lượng rồi chọn lại. Khi kế hoạch đã ổn định thì dồn thời gian còn lại
vào các sơ đồ của nó, chia theo số lớp × chiều dài. Mọi phương án trả về đều gồm các sơ đồ đã xếp xong.
"""
from __future__ import annotations

import itertools
import logging
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace

import numpy as np

from checker.checker import check
from checker.metrics import compute_metrics, shoelace, sort_sizes

from .nester import EngineError, Nested, OutOfTime, alike, has_second, make_items, mirrored, nest, second, shelf, solve_plans, vertices

log = logging.getLogger(__name__)
SECOND = float(os.environ.get("ENGINE_SECOND") or 0)  # phần giờ còn lại dành cho bộ giải thứ hai, 0 là tắt. Đang thử, mặc định tắt
SECOND_SILENT = 10  # giây; chạy lâu hơn mức này (và hơn một phần năm giờ của nó) mà chưa gửi sơ đồ nào thì coi là treo. Bình thường sơ đồ đầu tới trong vài giây; bàn ngắn thì nó xếp thử tới ba lần, mỗi lần 12% số giờ, và chỉ gửi sơ đồ vừa bàn
SECOND_MIN = 4  # giây; ít hơn mức này thì nó chưa kịp xong lượt đo khối đầu tiên
OBJECTIVE = {"Tiết kiệm vải nhất": "fabric", "Ít sơ đồ nhất": "markers", "Ít bàn trải nhất": "spreads", "Bàn ngắn nhất": "short_table", "Chồng vải thấp nhất": "other"}


def lack(pieces, work):
    """Phần hiệu suất còn thiếu so với mức hội tụ khi sơ đồ `pieces` chi tiết mới được xếp `work` đơn vị công (1 = một giây của một nhân nhanh).

    Khớp từ 72 đường cong đo thật (6 mã hàng, 2 tới 12 bộ). Sơ đồ nhiều bộ hội tụ chậm hơn hẳn, nên khi ít giờ thì sơ đồ 2 tới 5 bộ lợi hơn.
    """
    return 0.036 * (pieces ** 2.2 / max(work, 0.05)) ** 0.1


@dataclass
class Options:
    mode: str = "tu_do"
    max_layers: int | None = None
    max_sets: int | None = None
    table: float | None = None  # mm
    seconds: float = 180
    threads: int = field(default_factory=lambda: max(1, (os.cpu_count() or 2) - 1))  # đổi được trong lúc chạy, có hiệu lực từ đợt xếp kế tiếp
    fixed: dict | None = None  # {(cỡ, id): 0 | 180}
    seed: int = 1
    # Trần tìm kiếm nội bộ, chỉ dùng cho ô người dùng để trống.
    sets_cap: int = 12
    table_cap: float = 12000
    layers_cap: int = 80
    scale_sets: bool = os.environ.get("ENGINE_SETS", "0") != "0"  # nâng sets_cap cho đơn ít chi tiết mỗi bộ (hàm most_sets). Đang chờ chốt, mặc định tắt
    patience: float = 45  # giây không cải thiện quá 0,02% thì dừng sớm, không ngắn hơn một phần tư giờ của đơn; 0 là chạy hết giờ


class InfeasibleError(ValueError):
    """Giới hạn người dùng nhập khiến không thể có kế hoạch nào."""

    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code, self.details = code, details


class Optimizer:
    def __init__(self, inst: dict, opt: Options, on_event=None, stop: threading.Event | None = None):
        self.inst, self.opt = inst, opt
        self.emit = on_event or (lambda e: None)
        self.stop = stop or threading.Event()
        self.first = None  # kế hoạch ít vải nhất ở lần báo gần nhất
        self.report_s = 0.0  # lần chọn phương án lâu nhất mất bao nhiêu giây: phải chừa đủ cho lần chốt
        self.distinct = 0  # số phương án khác hẳn nhau về tập sơ đồ ở lần báo gần nhất
        self.failure: Exception | None = None  # lỗi bộ xếp gần nhất, chỉ báo ra khi vì nó mà không có kế hoạch nào
        self.t0 = time.monotonic()
        self.sizes = sort_sizes(inst["order"])
        self.order = [inst["order"][s] for s in self.sizes]
        own = {s: [p for p in inst["pieces"] if p["size"] == s] for s in self.sizes}
        self.area = np.array([sum(shoelace(p["vertices"]) * p["quantity"] for p in own[s]) for s in self.sizes])
        self.count = np.array([sum(p["quantity"] for p in own[s]) for s in self.sizes])
        self.widest = [max(max(x for x, _ in p["vertices"]) - min(x for x, _ in p["vertices"]) for p in own[s]) for s in self.sizes]
        self.K = min(opt.max_sets or self.most_sets(), sum(self.order))
        self.table = opt.table or opt.table_cap
        self.layers = min(opt.max_layers or opt.layers_cap, max(self.order))
        self.units = [tuple(int(k == q) for q in range(len(self.sizes))) for k in range(len(self.sizes))]
        rough = {c: shelf(inst, self.items(c)) for c in self.units}  # dự phòng khi bộ xếp hỏng hoặc bị dừng quá sớm
        if not opt.table:  # người dùng để trống: một bộ dài hơn trần tìm kiếm thì nới trần, vì đơn nào cũng phải có kế hoạch. Xếp xong một bộ mỗi cỡ thì tính lại (fit_table)
            self.table = float(max(self.table, *(r.length for r in rough.values())))
        else:
            w = int(np.argmax(self.widest))
            if self.widest[w] > self.table:
                p = max(own[self.sizes[w]], key=lambda p: max(x for x, _ in p["vertices"]) - min(x for x, _ in p["vertices"]))
                raise InfeasibleError("INFEASIBLE_TABLE_TOO_SHORT", f"chi tiết {p['id']} cỡ {p['size']} dài {math.ceil(self.widest[w] * 10 - 1e-6) / 10:.1f} mm, bàn cắt phải dài ít nhất bằng chừng đó",
                                      size=p["size"], piece_id=p["id"], piece_length_mm=self.widest[w], min_table_mm=self.widest[w])
        self.rough = {c: r for c, r in rough.items() if r.length <= self.table}
        self.nested: dict[tuple, Nested] = {}
        self.lock = threading.Lock()
        self.rate, self.done_work, self.done_time = 0.5, 0.0, 0.0  # công mỗi giây của một luồng, đo dần
        self.total_area = float(np.dot(self.area, self.order))
        S = len(self.sizes)
        # Mỗi sơ đồ chỉ gồm các cỡ trong một nhóm. Tới 6 cỡ thì là một nhóm; nhiều hơn thì chia nhóm 4 cỡ gần nhau, mỗi nhóm giải riêng, vì với
        # 7 hay 8 cỡ số lẻ, năm sơ đồ thường không khớp nổi đơn và bộ chọn kế hoạch không ra gì.
        self.groups = [range(S)] if S <= 6 else [range(k, min(k + 4, S)) for k in range(0, S, 4)]
        while self.K > 1 and math.comb(self.K + len(self.groups[0]), self.K) * len(self.groups) > 6000:  # người dùng cho phép nhiều bộ hơn mức này thì vẫn chỉ tìm tới đây
            self.K -= 1
        self.vectors = sorted((c for g in self.groups for c in self.combos(g)), key=sum)
        self.columns = [c for c in self.vectors if all(q <= d for q, d in zip(c, self.order))]
        self.resume, self.misses = -math.inf, 0  # bộ chọn kế hoạch vừa hỏng: tới lúc nào mới gọi lại, và đã hỏng mấy lần liền
        self.known: dict[tuple, dict] = {}  # mọi kế hoạch bộ chọn từng trả về cho mỗi nhóm cỡ, để dùng lại khi nó hỏng hay hết giờ
        self.others: dict[tuple, list[Nested]] = {}  # bố cục khác của cùng một sơ đồ, chỉ dùng khi không đủ ba phương án khác nhau
        self.dead = 0  # số đợt liền nhau mà bộ xếp hỏng hoàn toàn
        self.steps: dict[str, float] = {}  # mỗi bước mất bao nhiêu giây
        self.taken = 0  # số sơ đồ đã nhận của bộ giải thứ hai
        self.given: list[tuple] | None = None  # kế hoạch trọn đơn [(số lớp, tổ hợp)] của bộ giải thứ hai: luôn được xét, dù bộ chọn không tự ra nó
        self.joint: dict[tuple, tuple] = {}
        self.X = np.array([self.features(c) for c in self.columns])
        self.predict()

    def most_sets(self):
        """Trần số bộ khi người dùng để trống. Mức sets_cap tính cho bộ từ 14 chi tiết; bật scale_sets thì bộ ít chi tiết hơn được nhiều bộ hơn tương ứng,
        vì sơ đồ quá ít chi tiết không lấp nổi các khe hở. Số tổ hợp phải xét vẫn giữ dưới 2.000 để bộ chọn kế hoạch trả lời nhanh."""
        cap, S = self.opt.sets_cap, len(self.sizes)
        most = int(cap * max(1, 14 / float(self.count.mean()))) if self.opt.scale_sets else cap
        return next((k for k in range(most, cap, -1) if math.comb(k + S, S) <= 2000), cap)

    def combos(self, group):
        """Mọi tổ hợp từ 1 tới K bộ gồm các cỡ trong nhóm."""
        out = [((0,) * len(self.sizes), self.K)]
        for k in group:
            out = [(c[:k] + (n,) + c[k + 1:], left - n) for c, left in out for n in range(left + 1)]
        return [c for c, _ in out if any(c)]

    def items(self, c):
        return make_items(self.inst, dict(zip(self.sizes, c)), self.opt.mode, self.opt.fixed)

    # --- ước lượng chiều dài -------------------------------------------------------------------------------------------------
    def features(self, c):
        a = np.array(c) * self.area
        share = a / a.sum()
        return [1.0, 1 / sum(c), *share[1:], (share ** 2).sum()]

    def pieces(self, c):
        return int(np.dot(c, self.count))

    def work(self, seconds):
        """Công mà cả máy làm được trong chừng ấy giây, theo tốc độ đo được từ các lần xếp trước."""
        return seconds * self.opt.threads * self.rate

    def length(self, c, work):
        """Chiều dài dự kiến của sơ đồ c nếu được dùng thêm chừng ấy công."""
        k, n = self.pieces(c), self.nested.get(c)
        eff = n.efficiency / 100 + lack(k, n.spent) - lack(k, n.spent + work) if n else self.limit[c] - lack(k, work)
        return max(float(np.dot(c, self.area)) / (self.inst["W"] * max(eff, 0.2)), max(w for w, q in zip(self.widest, c) if q))

    def predict(self):
        """Hồi quy ridge mức hiệu suất M theo cấu tạo tổ hợp. Chưa xếp thì cộng nửa độ lệch chuẩn: ưu tiên thử chỗ còn chưa chắc."""
        prior = np.array([0.95, -0.03] + [0.0] * (self.X.shape[1] - 2))
        # Sơ đồ có chiều dài do một chi tiết dài quyết định thì hở nhiều vì ngắn, không phải vì khó xếp: để nó vào thì tổ hợp nhiều bộ bị
        # đoán tệ lây và không bao giờ được thử (hay gặp khi bàn cắt ngắn).
        known = [c for c in self.columns if c in self.nested and self.nested[c].length > 1.05 * max(w for w, q in zip(self.widest, c) if q)]
        beta, sd = prior, 0.01
        if known:
            X = np.array([self.features(c) for c in known])
            y = np.array([self.nested[c].efficiency / 100 + lack(self.pieces(c), self.nested[c].spent) for c in known])
            beta[0] = float(np.mean(y - X[:, 1:] @ prior[1:]))
            lam = np.diag([0.02, 1.0] + [1.0] * (X.shape[1] - 2))
            beta = prior + np.linalg.solve(X.T @ X + lam, X.T @ (y - X @ prior))
            sd = max(0.003, float(np.std(y - X @ beta)))
        self.limit = dict(zip(self.columns, np.clip(self.X @ beta, 0.3, 1.1)))
        # Công còn lại chia theo lượng vải, nên sơ đồ gánh được nhiều sản phẩm thì được xếp kỹ hơn.
        left = self.work(max(self.left(), 0) if self.left() < 0.6 * self.opt.seconds else 0.6 * self.opt.seconds)
        self.guess = {}
        if known:
            self.joins()
        for c in self.columns:
            work = left * min(1.0, min(d // q for d, q in zip(self.order, c) if q) * float(np.dot(c, self.area)) / self.total_area)
            if c in self.nested:
                length = min(self.length(c, work), self.nested[c].length)
            else:
                length = self.length(c, work) * (1 - 0.5 * sd / self.limit[c])
                if j := self.joined(c):
                    length = min(length, j[0])
            if length <= self.table or (c in self.nested and self.nested[c].length <= self.table):
                self.guess[c] = float(length)
        for c, n in self.rough.items():
            self.guess.setdefault(c, n.length)
        for _, c in self.given or ():  # sơ đồ trộn cỡ của hai nhóm không nằm trong danh sách tổ hợp nên chưa có dự báo
            if c not in self.guess and c in self.nested and self.nested[c].length <= self.table:
                self.guess[c] = self.nested[c].length

    def rank(self, plans):
        """Xếp lại các kế hoạch theo tổng vải dự kiến khi công còn lại được chia theo lượng vải của từng sơ đồ."""
        left = self.work(max(self.left(), 0))

        def fabric(p):
            use = {c: n * self.guess[c] for n, c in p["markers"]}
            return sum(n * self.length(c, left * use[c] / sum(use.values())) for n, c in p["markers"])
        return sorted(plans, key=fabric)

    # --- chọn kế hoạch -------------------------------------------------------------------------------------------------------
    def joins(self):
        """Cách ghép ngắn nhất cho mọi tổ hợp tới K bộ, tính một lượt từ ít bộ lên nhiều bộ: {tổ hợp: (tổng chiều dài, khối, phần còn lại)}."""
        S = len(self.sizes)
        blocks = [[(b, n.length) for b, n in list(self.nested.items()) if b[k]] for k in range(S)]
        table = {(0,) * S: (0.0, None, None)}
        for c in self.vectors:
            best = (math.inf, None, None)
            for b, length in blocks[next(k for k, v in enumerate(c) if v)]:  # mỗi bước phải lấy khối chứa cỡ đầu tiên còn thiếu: tránh xét hoán vị
                rest = tuple(y - x for x, y in zip(b, c))
                if b != c and min(rest) >= 0 and (total := table[rest][0] + length) < best[0]:
                    best = (total, b, rest)
            own = self.nested.get(c)
            self.joint[c] = best
            table[c] = min(best, (own.length, c, (0,) * S), key=lambda v: v[0]) if own else best
        self.table_of = table

    def joined(self, c):
        """Cách ghép ngắn nhất các sơ đồ đã xếp thành tổ hợp c: (tổng chiều dài, [tổ hợp con]), None nếu chưa ghép được.

        Khối nhỏ hội tụ nhanh hơn hẳn sơ đồ lớn, nên nối các khối nhỏ đã kín rồi ép tiếp thường hơn xếp thẳng từ đầu.
        """
        length, b, rest = self.joint.get(c, (math.inf, None, None))
        if b is None:
            return None
        parts = [b]
        while any(rest):
            _, b, rest = self.table_of[rest]
            parts.append(b)
        return length, parts

    def join_items(self, parts):
        """Nối các khối theo chiều dài. Chế độ mỗi bộ một chiều: khối một bộ nào cũng nằm 0°, nên quay cả khối 180° khi cần để mỗi cỡ (rồi
        cả sơ đồ) có số bộ xuôi và ngược gần bằng nhau; nếu không, mọi bộ cùng một chiều và mất phần vải tiết kiệm nhờ lồng ngược."""
        items, x0, base, lean = [], 0.0, 0, {}
        for b in parts:
            n = self.nested[b]
            block = n.items
            if self.opt.mode == "bo_1_chieu":
                way = {(i.size, i.set_no): 1 if i.rots == 1 else -1 for i in block}
                add = {s: sum(v for (size, _), v in way.items() if size == s) for s, _ in way}
                if (sum(lean.get(s, 0) * v for s, v in add.items()), sum(lean.values()) * sum(add.values())) > (0, 0):
                    W = self.inst["W"]
                    block = [replace(i, rots=3 - i.rots, at=(n.length - i.at[0], W - i.at[1], 1 - i.at[2]), lift=0.0) for i in block]
                    add = {s: -v for s, v in add.items()}
                for s, v in add.items():
                    lean[s] = lean.get(s, 0) + v
            items += [replace(i, set_no=base + i.set_no, at=(i.at[0] + x0, i.at[1], i.at[2])) for i in block]
            x0, base = x0 + n.length + 0.01, base + sum(b)
        return items

    def plans(self, cost, marker_share=0.0005, max_markers=3, top=20, table=None, spread_share=1e-5):
        """marker_share, spread_share: mỗi sơ đồ (bàn trải) thêm phải tiết kiệm được ít nhất tỉ lệ vải này, vì nó chia nhỏ thời gian xếp và
        tốn công trải. Đặt thật lớn thì thành so số sơ đồ (số bàn) trước, tổng vải sau."""
        if table:
            cost = {c: v for c, v in cost.items() if v <= table}
        if not cost:
            return []
        found = [self.group_plans(g, cost, marker_share, max_markers, top, spread_share, extra=table is not None) for g in self.groups]
        rows = [[f[min(k, len(f) - 1)] for f in found] for k in range(max(map(len, found)))] if all(found) else []
        out = found[0] if len(found) == 1 else [{"cost": sum(p["cost"] for p in r), "markers": [m for p in r for m in p["markers"]]} for r in rows]
        given = self.given  # đọc một lần: hàm này còn chạy ở luồng báo phương án
        if given and all(c in cost for _, c in given) and {c for _, c in given} not in [{c for _, c in p["markers"]} for p in out]:
            fabric = self.total_area / (self.inst["W"] * 0.87)
            price = sum(n * cost[c] + fabric * (marker_share + spread_share * math.ceil(n / self.layers)) for n, c in given)
            out = sorted([*out, {"cost": price, "markers": list(given)}], key=lambda p: p["cost"])
        return out

    def group_plans(self, group, cost, marker_share, max_markers, top, spread_share, extra=False):
        """`extra`: phương án phụ, trả rỗng cũng được nên không đáng chờ bộ chọn quá giờ của đơn."""
        order, fabric = [self.order[k] for k in group], self.total_area / (self.inst["W"] * 0.87)
        own = {tuple(c[k] for k in group): (c, v) for c, v in cost.items() if sum(c) == sum(c[k] for k in group)}  # sơ đồ trộn cỡ của hai nhóm thì không nhóm nào được dùng
        old = [m for m in list(self.known.get(tuple(group), ())) if all(c in cost for _, c in m)]
        units = [(self.order[k], self.units[k]) for k in group]
        if any(not any(c[k] for c in own) for k in range(len(group))):  # có cỡ không sơ đồ nào chứa: chắc chắn không có kế hoạch, khỏi hỏi
            return []
        spare = extra or old or all(c in cost for _, c in units)  # đã có thứ để lùi về thì không chờ bộ chọn quá giờ của đơn
        try:
            for k in range(4 if len(own) <= 130 else max_markers, 6):  # kho nhỏ thì xét 4 sơ đồ vẫn dưới một giây
                if spare and time.monotonic() < self.resume:  # vừa hết giờ chờ: máy đang nghẽn, hỏi tiếp chỉ lố giờ của đơn
                    break
                asked, left = time.monotonic(), self.left()
                seconds = 0.3 if self.stop.is_set() else min(2, max(0.2, 0.25 * left)) if spare else 2  # bấm dừng thì chốt ngay với những gì đã có; sát giờ thì mỗi lần hỏi chỉ được một phần tư chỗ còn lại
                p = solve_plans(order, self.K, {c: v for c, (_, v) in own.items()}, max_markers=k, marker_cost=marker_share * fabric, spread_cost=spread_share * fabric,
                                max_layers=self.layers, top=top, threads=min(4, self.opt.threads),
                                seconds=seconds, wait=20 if not spare else 1.5 if self.stop.is_set() else min(20, max(1, 0.05 * self.opt.seconds), max(0.5, left - seconds)))
                self.misses = 0
                if (took := time.monotonic() - asked) > max(0.75, 0.01 * self.opt.seconds):  # trả lời được nhưng chậm: máy nghẽn, giãn lần hỏi kế
                    self.resume = time.monotonic() + 3 * took
                if p:
                    out = [{"cost": q["cost"], "markers": [(n, own[c][0]) for n, c in q["markers"]]} for q in p]
                    self.known.setdefault(tuple(group), {}).update((tuple(q["markers"]), None) for q in out)
                    return out
        except EngineError as e:
            log.warning("%s", e)
            self.failure, self.resume, self.misses = e, time.monotonic() + 3 * 2 ** min(self.misses, 6), self.misses + 1  # hỏng liền nhau thì giãn dần
        if not spare:
            return []
        price = {m: sum(n * cost[c] + fabric * (marker_share + spread_share * math.ceil(n / self.layers)) for n, c in m) for m in {*old, *self.greedy_plans(units, own)}}
        return [{"cost": price[m], "markers": list(m)} for m in sorted(price, key=price.get)[:top]]

    def greedy_plans(self, units, own):
        """Kế hoạch tự ghép khi bộ chọn không trả lời hoặc không ra gì: lần lượt lấy sơ đồ bớt được nhiều vải nhất so với cắt từng bộ một, phần còn
        lại mỗi cỡ một sơ đồ một bộ nên luôn khớp đơn. Thử nhiều sơ đồ mở đầu. Nhờ vậy một lần hỏng không làm cả đơn kẹt ở sơ đồ một bộ."""
        cols, one = list(own), [tuple(int(k == q) for q in range(len(units))) for k in range(len(units))]
        if any(c not in own for c in one):
            return set()
        A = np.array(cols)
        save = A @ np.array([own[c][1] for c in one]) - np.array([own[c][1] for c in cols])  # vải bớt được ở mỗi lớp
        out, order = {tuple(units)}, np.array([n for n, _ in units])

        def layers(rest):  # mỗi sơ đồ cắt được nhiều nhất mấy lớp mà không thừa cỡ nào
            return np.where(A > 0, rest // np.maximum(A, 1), 10 ** 9).min(axis=1)
        for first in np.argsort(-save * layers(order))[:40]:
            rest, plan, k = order.copy(), {}, int(first)
            while (n := int(layers(rest)[k])) > 0 and save[k] > 0:
                plan[k], rest = plan.get(k, 0) + n, rest - n * A[k]
                k = int(np.argmax(save * layers(rest)))
            out.add(tuple(sorted([(n, own[cols[k]][0]) for k, n in plan.items()] + [(int(r), c) for r, (_, c) in zip(rest, units) if r], reverse=True)))
        return out

    def candidates(self):
        """Kế hoạch theo chiều dài dự kiến: mọi sơ đồ với tối đa 3 sơ đồ mỗi kế hoạch, và riêng sơ đồ ít bộ với tối đa 4."""
        small = sorted((c for c in self.guess if sum(c) <= 5), key=sum)[:130]
        return self.rank(self.plans(self.guess, top=20) + self.plans({c: self.guess[c] for c in small}, top=40))

    def step(self, name):
        """Ghi số giây từ lần gọi trước tới lúc này là của bước `name`."""
        self.steps[name] = round(self.steps.get(name, 0) + time.monotonic() - self.t0 - sum(self.steps.values()), 2)

    def left(self):
        return self.opt.seconds - (time.monotonic() - self.t0)

    def latest(self):
        """Mốc muộn nhất một lần gọi bộ xếp phải trả lời, để còn kịp chốt đúng giờ của đơn. Sớm hơn mức này thì nó đã tự xong, trừ khi máy nghẽn hay đơn quá nhiều đỉnh."""
        return self.t0 + self.opt.seconds - 0.2 - 0.6 * self.report_s

    def run_batch(self, jobs, seconds, stoppable=True):
        """jobs: [(tổ hợp, số luồng)]. Tổ hợp đã xếp thì xếp tiếp từ kết quả cũ."""
        guess = dict(getattr(self, "guess", {}))  # chiều dài dự báo trước khi xếp, để so với chiều dài đo được

        def one(job):
            c, threads = job
            old = self.nested.get(c)
            if old:
                items = old.items
            elif sum(c) > 1 and (j := self.joined(c)) and j[0] < self.length(c, seconds * threads * self.rate):
                items = self.join_items(j[1])
            else:
                items = self.items(c)
            try:
                n = nest(self.inst, items, seconds, threads, self.opt.seed + int(old.spent if old else 0), stop=self.stop if stoppable else None, table=self.table, until=self.latest() if stoppable else None,
                         on_best=lambda length, eff, at: self.emit({"type": "marker", "ratio": dict(zip(self.sizes, c)), "length_mm": length, "efficiency": eff, "at": at, "items": items}))
            except EngineError as e:  # một sơ đồ hỏng thì bỏ sơ đồ đó, các sơ đồ đã có vẫn dùng được
                log.warning("bỏ sơ đồ %s: %s", c, e)
                if not isinstance(e, OutOfTime):
                    self.failure = e
                return False
            with self.lock:
                self.done_work, self.done_time = self.done_work + n.spent, self.done_time + seconds * threads
                self.rate = self.done_work / self.done_time
                n.spent += old.spent if old else 0
                if old and old.length <= n.length:
                    old.spent = n.spent
                else:
                    self.nested[c] = n
                tried = len(self.nested)
            if not old:
                self.emit({"type": "trial", "ratio": dict(zip(self.sizes, c)), "predicted_mm": guess.get(c), "length_mm": n.length, "efficiency": n.efficiency, "tried": tried})
            return True
        with ThreadPoolExecutor(max(1, len(jobs))) as ex:
            self.dead = 0 if any(list(ex.map(one, jobs))) else self.dead + 1

    def base_sets(self):
        """Số bộ của các sơ đồ mà bộ giải thứ hai xếp trước khi nối dài: ít nhất 6, và đủ để có chừng 60 chi tiết nếu bàn cho phép."""
        long = self.total_area / sum(self.order) / self.inst["W"] / 0.88
        return min(self.K, max(6, min(24, int(60 / float(self.count.mean())), int(self.table / long))))

    def sound(self, c, n):
        """Bộ chấm ở mức nghiêm có nhận sơ đồ này không."""
        alone = {**self.inst, "order": dict(zip(self.sizes, c))}
        return not check(alone, self.plan_result({"markers": [(1, c)]}, {c: n}, 1)["result"], self.opt.mode, strict=True)["errors"]

    def second_source(self):
        """Để bộ giải thứ hai giải cả đơn trong phần giờ SECOND, nhận dần các khối và sơ đồ của nó vào kho chung; phần giờ còn lại chạy tiếp như thường.
        Kế hoạch trọn đơn của nó cũng được giữ lại làm một ứng viên. Thiếu chương trình đó, nó hỏng, hoặc đơn có chi tiết khóa góc thì đơn chạy như khi tắt."""
        if self.opt.fixed:
            return
        found, when, given, slow, last = {}, {}, [], 0.5, (1 - SECOND) * self.left()

        def spare():
            """Còn chừng này giây thì nó phải dừng: đủ để nhận kế hoạch cuối, hai lần chọn phương án và lần chốt, dù SECOND đặt bằng 1."""
            return max(last, 2 + 2.5 * self.report_s)

        def keep(c, n):
            if sum(c) > self.K or n.length > self.table or c in found and found[c].length <= n.length:
                return
            found[c], when[c] = n, time.monotonic()
            if c not in self.nested or n.length < self.nested[c].length:  # cho người dùng xem trước
                self.emit({"type": "marker", "ratio": dict(zip(self.sizes, c)), "length_mm": n.length, "efficiency": n.efficiency, "at": [i.at for i in n.items], "items": n.items})

        def plan(markers):
            if all(n > 0 and c in found for n, c in markers) and [sum(n * c[k] for n, c in markers) for k in range(len(self.sizes))] == self.order:
                given[:] = [[(sum(n for n, d in markers if d == c), c) for c in dict.fromkeys(c for _, c in markers)]]  # chỉ nhận kế hoạch khớp đúng đơn và có đủ sơ đồ

        def settle(c, until):
            """Cho sơ đồ qua bộ xếp chính một nhịp ngắn để có đúng khe hở an toàn của nó. Bộ xếp không giữ được chiều dài đó thì hỏi thẳng bộ chấm."""
            nonlocal slow
            if self.left() < until:
                return
            raw, t = found[c], time.monotonic()
            try:
                n = nest(self.inst, raw.items, 0.4, 1, self.opt.seed, table=self.table, until=self.latest())
            except EngineError as e:
                log.warning("sơ đồ %s của bộ giải thứ hai: %s", c, e)
                n = None
            if not n or n.length > min(self.table, raw.length * 1.002):
                if not self.sound(c, raw):
                    log.warning("bỏ sơ đồ %s của bộ giải thứ hai", c)
                    return
                n = replace(raw, spent=0.0)
            slow = max(slow, time.monotonic() - t)
            with self.lock:
                old = self.nested.get(c)
                if old and old.length <= n.length:
                    return
                n.spent += raw.spent * self.rate + (old.spent if old else 0)
                self.nested[c] = n
                self.taken += 1
                tried = len(self.nested)
            self.emit({"type": "trial", "ratio": dict(zip(self.sizes, c)), "predicted_mm": None, "length_mm": n.length, "efficiency": n.efficiency, "tried": tried})

        def settle_all(ex, ratios, until):
            """Nhận một loạt sơ đồ, nhưng không chờ quá `until`: một lần gọi bộ xếp kẹt lại cũng không được giữ chân cả đơn.
            Lần gọi trễ vẫn ghi vào kho sau đó, nên chỗ nào duyệt self.nested thì phải duyệt trên một bản chụp."""
            jobs = [ex.submit(settle, c, until) for c in ratios]
            wait(jobs, max(0.5, self.left() - until + 0.5))
            for e in [j.exception() for j in jobs if j.done()]:
                if e:
                    log.error("nhận một sơ đồ của bộ giải thứ hai thì hỏng", exc_info=e)

        def take(beat=None):
            """Nhận sơ đồ của kế hoạch tốt nhất trước, rồi tới các sơ đồ khít nhất cho tới hết giờ. beat: nó còn đang chạy, chỉ dùng một luồng và chừng ba phần mười nhịp."""
            mine, now = given[0] if given else [], time.monotonic()
            new = {c: n for c, n in list(found.items()) if not (c in self.nested and self.nested[c].length <= n.length + 0.05)}
            first = {c for _, c in mine}
            if beat or self.stop.is_set():
                cost = {c: n.length for c, n in list(self.nested.items()) if n.length <= self.table}
                cost.update({c: min(n.length, cost.get(c, math.inf)) for c, n in new.items()})
                first.update(c for q in self.plans(cost, marker_share=0.0, top=1)[:1] for _, c in q["markers"])
            rest = sorted((c for c in new if c not in first and (not beat or now - when[c] > beat)), key=lambda c: new[c].length / np.dot(c, self.area))
            ex = ThreadPoolExecutor(1 if beat else max(1, self.opt.threads))
            settle_all(ex, [c for c in new if c in first], spare() if beat else 1 + 1.2 * self.report_s)
            if not self.stop.is_set():
                settle_all(ex, rest, max(spare(), self.left() - 0.3 * beat) if beat else 1 + 2.5 * self.report_s + slow)
            ex.shutdown(wait=False, cancel_futures=True)
            if mine and all(c in self.nested for _, c in mine):
                self.given = mine
            if new:
                self.predict()
                if beat:
                    self.report_soon()
        self.emit({"type": "phase", "name": "thu_to_hop", "count": len(self.sizes)})
        least, runs, ex, silent, cut = SECOND_MIN, 0, ThreadPoolExecutor(1), threading.Event(), threading.Event()
        while not self.stop.is_set() and (seconds := self.left() - spare()) >= least:
            T, least = self.opt.threads, max(least, 0.2 * seconds)
            cut.clear()

            def leave(T=T, seconds=seconds, begun=time.monotonic()):
                """Nó có phải dừng ngay không. Nó không đổi được số luồng khi đang chạy: bị bớt nhiều luồng thì phải nhường máy, được thêm nhiều thì đáng làm lại từ đầu."""
                rest, now = self.left() - spare(), self.opt.threads
                if now < 0.75 * T or rest * now > 1.5 * seconds * T:
                    cut.set()  # nhớ lại lý do: tới lúc nó dừng hẳn thì số luồng có thể đã trở về như cũ
                if not found and time.monotonic() - begun > max(SECOND_SILENT, 0.2 * seconds):
                    silent.set()
                return rest < 0 or self.stop.is_set() or cut.is_set() or silent.is_set()
            job = ex.submit(second, self.inst, dict(zip(self.sizes, self.order)), seconds, mode=self.opt.mode, threads=T, seed=self.opt.seed + 7 * runs, base=self.base_sets(),
                            max_layers=self.layers, max_sets=self.K, table=self.table, on_marker=keep, on_plan=plan, quit=leave)
            runs += 1
            beat, took = min(10, max(2, 0.15 * seconds)), 0.0
            while (late := self.left() - spare() + min(3, 0.5 * spare())) > 0 and wait([job], min(beat, late)).not_done:
                if self.left() - spare() > max(1, 1.5 * took):  # sát giờ thì để dành cho lần nhận cuối
                    t = time.monotonic()
                    try:
                        take(beat)
                    except Exception:  # lần này hỏng thì sơ đồ vẫn còn trong found, lần sau nhận lại
                        log.exception("một lần nhận sơ đồ của bộ giải thứ hai bị hỏng")
                    took = time.monotonic() - t
            if not job.done():
                log.warning("bộ giải thứ hai quá hạn mà chưa dừng, chốt với những gì đã nhận")
                break
            try:
                job.result()
            except EngineError as e:
                log.warning("bộ giải thứ hai không chạy trọn: %s", e)
                break
            except Exception:
                log.exception("bộ giải thứ hai hỏng vì lỗi lạ, đơn chạy tiếp bằng phần giờ còn lại")
                break
            if silent.is_set():
                log.warning("bộ giải thứ hai không gửi sơ đồ nào, bỏ nó và chạy tiếp bằng bộ chính")
            if silent.is_set() or not cut.is_set():
                break
        ex.shutdown(wait=False)
        self.step("bo_giai_thu_hai")
        take()

    def share_threads(self, plan):
        """Chia luồng cho các sơ đồ của kế hoạch theo lượng vải mỗi sơ đồ dùng. Ít luồng hơn sơ đồ thì đợt này tới lượt sơ đồ còn thiếu công nhất."""
        T = self.opt.threads
        w = {c: n * self.guess[c] for n, c in plan["markers"]}
        jobs = sorted(w, key=lambda c: w[c] / (0.1 + (self.nested[c].spent if c in self.nested else 0)), reverse=True)[:T]
        out = {c: 1 for c in jobs}
        for _ in range(T - len(jobs)):
            c = max(jobs, key=lambda c: w[c] / out[c])
            out[c] += 1
        return list(out.items())

    def run(self) -> list[dict]:
        self.reporter = ThreadPoolExecutor(1)
        self.pending = None
        try:
            return self.search()
        except (InfeasibleError, EngineError):
            raise
        except Exception:  # lỗi không lường trước: các sơ đồ đã xếp vẫn thành kế hoạch hợp lệ được
            log.exception("vòng tối ưu hỏng giữa chừng, chốt với những gì đã có")
            self.settle_report()
            if not (out := self.report(final=True)):
                raise
            return out
        finally:
            self.reporter.shutdown()

    def settle_report(self):
        """Chờ lần báo đang chạy dở. Nó chỉ để người dùng xem trước, nên hỏng cũng không được làm hỏng cả đơn."""
        try:
            if self.pending:
                self.pending.result()
        except Exception:
            log.exception("lần báo giữa chừng bị hỏng")

    def report_soon(self):
        """Báo phương án hiện có trong lúc đợt xếp kế tiếp đang chạy; lần báo trước chưa xong thì bỏ qua lần này."""
        if self.pending is None or self.pending.done():
            self.pending = self.reporter.submit(self.report)

    def search(self):
        total = self.opt.seconds
        # Đầu tiên là các khối một bộ: vài giây là có kế hoạch hợp lệ cho mọi giới hạn, và là vật liệu để ghép sơ đồ lớn.
        # Lượt đầu chạy trọn dù người dùng đã bấm dừng, để lúc nào dừng cũng có một kế hoạch hợp lệ.
        units = self.units
        self.report()  # phương án dự phòng: có ngay, không phụ thuộc bộ xếp
        slot = float(np.clip(1.0 * self.count.mean() / max(1, self.opt.threads // len(units)), 1, 0.12 * total))

        def nest_units(todo, seconds, stoppable=True):
            T = self.opt.threads
            seconds = min(seconds, max(0.2, 0.4 * total / -(-len(todo) // T)))  # nhiều cỡ mà ít luồng: các đợt nối đuôi nhau không được quá 40% số giờ
            for k in range(0, len(todo), T):
                self.run_batch([(c, max(1, T // len(todo))) for c in todo[k:k + T]], seconds, stoppable)
            self.predict()
            self.report()
        self.emit({"type": "phase", "name": "hieu_chinh", "count": len(units)})
        nest_units(units, min(1.5, slot), stoppable=len(self.rough) == len(units))  # chưa có bản dự phòng thì phải xếp xong lượt đầu mới dừng được
        two = bool(SECOND) and not self.opt.fixed and has_second()  # nó tự xếp lấy sơ đồ một bộ, nên bước mở đầu chỉ cần đủ để có kế hoạch dự phòng
        if self.left() > 0.6 * total and not two:  # ít luồng và ít giờ thì lượt đầu đã dùng gần hết phần dành cho sơ đồ một bộ
            nest_units(units, slot)
        self.fit_table()

        def too_long():
            return [c for c in units if c not in self.rough and (c not in self.nested or self.nested[c].length > self.table)]
        while self.dead < 3 and (rest := too_long()) and not self.stop.is_set() and total - self.left() < 0.5 * total:
            nest_units(rest, max(slot, 0.1 * total))  # sát chiều dài bàn: cho thêm giờ
        if rest := too_long():
            if any(c not in self.nested for c in rest):
                raise self.failure or OutOfTime("chưa kịp xếp đủ sơ đồ một bộ của mỗi cỡ")
            c = max(rest, key=lambda c: self.nested[c].length)
            raise InfeasibleError("INFEASIBLE_SET_TOO_LONG", f"chưa tìm được cách xếp một bộ cỡ {self.sizes[c.index(1)]} trong bàn dài {self.table:g} mm; "
                                  f"cách ngắn nhất đã tìm được dài {self.nested[c].length:.1f} mm",
                                  size=self.sizes[c.index(1)], best_length_mm=self.nested[c].length, table_mm=self.table)
        self.step("mo_dau")
        if two:
            self.second_source()
            self.step("nhan_so_do")
        if not two or not self.stop.is_set() and self.left() > 1 + 2.5 * self.report_s:  # không kịp thì lần chốt vẫn tự lấy đủ ba phương án từ những gì đã có
            self.ensure_three()
        self.step("du_ba_phuong_an")
        # Giai đoạn 1: thử nhiều tổ hợp, mỗi tổ hợp một luồng. Bộ giải thứ hai đã chạy thì vẫn thử thêm một ít, vì có đơn nó chọn sai số bộ.
        slot = float(np.clip(total * 0.07, 2, 15))
        left = self.left()
        if left > 0.6 * total:  # mở đầu chậm, hoặc bộ giải thứ hai bị bỏ giữa chừng: vẫn dành ít nhất một phần tư giờ còn lại để thử
            until = max(0.4 * total, total - 0.75 * left)
        else:
            until = total - (0.8 if self.taken else 0.6) * left
        self.dead = 0  # mỗi giai đoạn được hỏng ba đợt riêng: đơn rất nhiều đỉnh thì đợt ngắn hỏng cả, đợt dài sau đó vẫn xếp được
        while self.dead < 3 and total - self.left() < until - slot / 2 and not self.stop.is_set():
            want: dict[tuple, None] = {}
            groups = [self.candidates()]
            groups.append(self.plans(self.guess, marker_share=0.02, top=5))  # cho phương án ít sơ đồ và ít bàn
            top = max((self.guess[c] for _, c in groups[0][0]["markers"]), default=0) if groups[0] else 0
            groups.append(self.plans(self.guess, table=0.6 * top, top=5))  # cho phương án bàn ngắn
            for p in itertools.chain.from_iterable(itertools.zip_longest(*groups)):
                for _, c in p["markers"] if p else ():
                    if c not in self.nested:
                        want.setdefault(c)
            jobs = [(c, 1) for c in list(want)[:self.opt.threads]]
            if not jobs and self.misses:  # bộ chọn đang hỏng: thử các tổ hợp dự kiến khít nhất trong lúc chờ gọi lại, đừng bỏ giai đoạn này
                jobs = [(c, 1) for c in sorted((c for c in self.guess if c not in self.nested), key=lambda c: self.guess[c] / np.dot(c, self.area))[:self.opt.threads]]
            if not jobs:
                break
            self.emit({"type": "phase", "name": "thu_to_hop", "count": len(jobs)})
            self.run_batch(jobs, slot)
            self.predict()
            self.report_soon()
        self.step("thu_to_hop")
        # Giai đoạn 2: dồn luồng cho kế hoạch tốt nhất, giải lại sau mỗi đợt.
        self.dead = 0
        mark, mark_t = self.best_fabric(), time.monotonic()  # mỗi đợt dài 12% giờ: đơn 600 giây mà chờ có 45 giây thì một đợt không khá hơn là bỏ phí phần còn lại
        while self.dead < 3 and self.left() > 1.5 and not self.stop.is_set():
            now = self.best_fabric()
            if now < mark * (1 - 2e-4):
                mark, mark_t = now, time.monotonic()
            elif self.opt.patience and time.monotonic() - mark_t > max(self.opt.patience, 0.25 * total) and self.left() < 0.7 * total:
                break
            real = {c: v for c, v in self.guess.items() if c in self.nested}
            if not (ranked := self.rank(self.plans(real, marker_share=0.0) or self.plans(self.guess))):
                break
            best = ranked[0]
            end = 1 + 1.2 * self.report_s if self.taken else min(max(0.5, 1.2 * self.report_s), 0.15 * total)  # bộ giải thứ hai đã cho đủ sơ đồ thì đúng giờ quan trọng hơn một nhịp xếp kỹ
            slot = min(max(total * 0.12, 4), self.left() - end)
            if self.left() - slot < 0.06 * total + end:
                slot = self.left() - end
            if slot < 0.5:
                break
            self.emit({"type": "phase", "name": "xep_ky", "count": len(best["markers"])})
            self.run_batch(self.share_threads(best), slot)
            self.predict()
            if self.left() > end + 0.5:  # đợt cuối thì khỏi: bản chốt ngay sau đây dùng đúng những sơ đồ này
                self.report_soon()
        self.settle_report()
        self.step("xep_ky")
        self.emit({"type": "phase", "name": "chot", "count": 3})
        out = self.report(final=True)
        self.step("chot")
        log.info("số giây từng bước: %s", self.steps)
        return out

    def fit_table(self):
        """Bàn để trống và một bộ dài hơn trần: trần chỉ nới tới chiều dài vừa xếp được, không theo cách xếp hộp bao dự phòng vốn dài hơn nhiều."""
        if self.opt.table or self.table <= self.opt.table_cap or not all(c in self.nested for c in self.units):
            return
        self.table = float(max(self.opt.table_cap, *(self.nested[c].length for c in self.units)))
        self.rough = {c: r for c, r in self.rough.items() if r.length <= self.table}
        self.predict()

    def ensure_three(self):
        """Đề đòi ít nhất ba phương án: thiếu thì nối các khối đã có thành sơ đồ của những kế hoạch kế tiếp, mỗi sơ đồ chỉ tốn chừng một giây."""
        for _ in range(3):
            out = self.report()
            if self.distinct >= 3 or self.stop.is_set() or self.dead >= 3 or self.taken and self.left() < 1 + 2.5 * self.report_s:
                return
            want: dict[tuple, None] = {}
            for p in self.plans(self.guess, top=40) + self.plans(self.guess, marker_share=0.02, top=10):
                fresh = [c for _, c in p["markers"] if c not in self.nested]
                if fresh and (not want or len(want) + len(fresh) <= self.opt.threads):
                    want.update(dict.fromkeys(fresh))
            if not want:
                if self.first and not self.others and sum(not p.get("boxes") for p in out) < 3:  # đơn quá ít để có ba tập sơ đồ hay ba độ cao chồng vải: xếp thêm bố cục khác cho cùng tập sơ đồ
                    each = float(np.clip(0.2 * self.left() / len(self.first["markers"]), 0.3, 1))
                    long = sorted(self.first["markers"], key=lambda m: -m[0] * self.length(m[1], 0))  # ít giờ thì chỉ làm cho các sơ đồ tốn vải nhất
                    for k in (1, 2):
                        for _, c in long[:max(1, int(0.15 * self.left() / each))]:
                            try:
                                self.others.setdefault(c, []).append(nest(self.inst, self.items(c), each, max(1, self.opt.threads), self.opt.seed + 100 * k, stop=self.stop, table=self.table, until=self.latest()))
                            except OutOfTime:
                                return
                            except EngineError as e:
                                self.failure = e
                return
            jobs, T = [(c, 1) for c in want], self.opt.threads
            each = float(np.clip(0.25 * self.left() * T / len(jobs), 0.3, 0.8))
            for k in range(0, len(jobs), T):
                self.run_batch(jobs[k:k + T], each)
            self.predict()

    def best_fabric(self):
        p = self.plans({c: n.length for c, n in list(self.nested.items()) if n.length <= self.table}, marker_share=0.0, top=1)
        return p[0]["cost"] if p else math.inf

    # --- kết quả -------------------------------------------------------------------------------------------------------------
    def report(self, final=False):
        t = time.monotonic()
        try:
            return self._report(final)
        finally:
            self.report_s = max(self.report_s, time.monotonic() - t)

    def _report(self, final):
        with self.lock:
            nested = dict(self.nested)
        if not all(c in nested and nested[c].length <= self.table for c in self.units):  # bộ xếp chưa lo xong từng cỡ: tạm dùng bản dự phòng
            nested.update({c: n for c, n in self.rough.items() if c not in nested or nested[c].length > self.table})
        cost = {c: n.length for c, n in nested.items() if n.length <= self.table}
        saving = self.plans(cost, marker_share=0.0, spread_share=1e-9, top=30)
        if not saving:
            return []
        few = self.plans(cost, marker_share=10, top=5)
        flat = self.plans(cost, marker_share=0.0, spread_share=10, top=8)
        short = self.plans(cost, marker_share=0.0, top=5, table=0.6 * max(cost[c] for _, c in saving[0]["markers"]))
        chosen, seen = [], set()
        for pool in (saving, few, flat, short, saving):
            p = next((p for p in pool if self.key(p) not in seen), None)
            if p and len(chosen) < 3:
                seen.add(self.key(p))
                chosen.append(p)
        chosen.sort(key=lambda p: sum(n * cost[c] for n, c in p["markers"]))  # bộ chọn hỏng ở một lượt thì kho cũ có thể cho kế hoạch ít vải hơn ở lượt sau
        self.distinct, self.first = len(chosen), chosen[0]
        out = [self.plan_result(p, nested, self.layers) for p in chosen]
        # Giới hạn chỉ cho một hoặc hai tập sơ đồ: thêm phương án cùng phối cỡ. Trước hết là chồng vải thấp hơn (cắt chính xác hơn, tốn thêm bàn), sau đó là bố cục khác.
        tallest = max((n for n, _ in chosen[0]["markers"]), default=1)
        for part in (2, 3, 4):
            layers = -(-min(self.layers, tallest) // part)
            if len(out) < 3 and layers not in (0, self.layers) and all(max(max(m["spreads"]) for m in p["metrics"]["markers"]) > layers for p in out):
                out.append({**self.plan_result(chosen[0], nested, layers), "note": f"cùng phối cỡ với phương án 1, mỗi bàn trải nhiều nhất {layers} lớp"})
        used = [nested]
        for k in range(12):
            if len(out) >= 3:
                break
            other = self.another(chosen[0], nested, k)
            if all(any(not alike(self.inst, other[c], u[c]) for _, c in chosen[0]["markers"]) for u in used):
                used.append(other)
                out.append({**self.plan_result(chosen[0], other, self.layers), "boxes": k >= 2, "note": "cùng phối cỡ với phương án 1, khác bố cục"})
        self.name(out)
        self.emit({"type": "plans", "final": final, "plans": out})
        return out

    def another(self, plan, nested, k):
        """Bố cục khác cho các sơ đồ của kế hoạch: hai lần xếp độc lập, hai cách xếp hộp bao, các cách đó với thứ tự đảo lại, rồi với
        chi tiết trên cùng mỗi cột đẩy lên mép trên.
        Sơ đồ nào không có bản khác vừa bàn thì giữ bản đang có."""
        new = dict(nested)
        for _, c in plan["markers"]:
            if k < 2:
                n = next(iter(self.others.get(c, [])[k:k + 1]), None)
            else:
                n = shelf(self.inst, self.items(c), widest_first=k % 2 == 0, high=k >= 10)
                for axis in ((), (0,), (1,), (0, 1), ())[k // 2 - 1]:
                    n = mirrored(self.inst, n, axis)
            if n and n.length <= self.table:
                new[c] = n
        return new

    @staticmethod
    def name(plans):
        """Nhãn theo số thật: phương án nào đạt giá trị nhỏ nhất của chỉ tiêu thì mang nhãn đó; cả ba bằng nhau thì nhãn không nói lên điều gì."""
        for k, p in enumerate(plans, 1):
            m = p["metrics"]
            labels = []
            for label, value in (("Tiết kiệm vải nhất", lambda m: round(m["fabric_m"], 6)), ("Ít sơ đồ nhất", lambda m: m["num_markers"]),
                                 ("Ít bàn trải nhất", lambda m: m["num_spreads"]), ("Bàn ngắn nhất", lambda m: round(max(r["length_m"] for r in m["markers"]), 4)),
                                 ("Chồng vải thấp nhất", lambda m: max(max(r["spreads"]) for r in m["markers"]))):
                every = [value(q["metrics"]) for q in plans]
                if value(m) == min(every) and (min(every) < max(every) or len(plans) == 1):
                    labels.append(label)
            main = [q for q in labels if q not in ("Bàn ngắn nhất", "Chồng vải thấp nhất")]
            labels = main or labels[:1]  # hai nhãn phụ chỉ dùng khi phương án không có điểm mạnh nào khác
            p["labels"], p["name"] = labels, "Phương án dự phòng" if p["fallback"] else " · ".join(labels) or f"Phương án {k}"
            p["label"], p["objective"] = "ABC"[k - 1] if k <= 3 else None, OBJECTIVE[labels[0]] if labels else "other"

    @staticmethod
    def key(plan):
        """Hai phương án khác nhau khi tập sơ đồ khác nhau, đổi mỗi số lớp thì chưa tính là khác."""
        return frozenset(c for _, c in plan["markers"])

    @staticmethod
    def spreads(layers, most):
        """Chia đều cho ít bàn trải nhất, các bàn chênh nhau không quá một lớp."""
        k = -(-layers // most)
        return [layers // k + (i < layers % k) for i in range(k)]

    def plan_result(self, plan, nested, layers):
        markers, placements, placed = [], [], []
        for k, (n, c) in enumerate(sorted(plan["markers"], key=lambda m: -m[0] * nested[m[1]].length), 1):
            markers.append({"marker_id": k, "spreads": self.spreads(n, layers)})
            for i in nested[c].items:
                placements.append({"marker_id": k, "set_id": i.set_no, "size": i.size, "piece_id": self.inst["pieces"][i.piece]["id"], "vertices": vertices(self.inst, i)})
                placed.append([k, i.set_no, i.piece, *i.at])
        result = {"markers": markers, "placements": placements}
        metrics = compute_metrics(self.inst, result, (time.monotonic() - self.t0) / 60)
        o = self.opt
        return {"result": result, "placed": placed, "metrics": metrics, "fallback": any(nested[c] is self.rough.get(c) for _, c in plan["markers"]), "limits": limits(metrics, o.max_layers, o.max_sets, o.table)}


def limits(metrics, max_layers, max_sets, table):
    """Ba giới hạn đang áp dụng; ô người dùng để trống thì là giá trị phần mềm đề xuất từ chính phương án này."""
    m = metrics["markers"]

    def show(value, proposed):
        return {"value": value or proposed, "source": "user" if value else "proposed"}
    return {"max_layers": show(max_layers, max(max(r["spreads"]) for r in m)), "max_sets": show(max_sets, max(r["sets"] for r in m)),
            "table_mm": show(table, math.ceil(max(r["length_m"] for r in m) * 100 - 1e-9) * 10)}
