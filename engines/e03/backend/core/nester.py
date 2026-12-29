"""Gọi hai chương trình C++: nest (xếp một sơ đồ) và plan (chọn kế hoạch cắt)."""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path

import numpy as np
from shapely.errors import GEOSException
from shapely.geometry import Polygon, box

from checker.metrics import shoelace

ROOT = Path(__file__).resolve().parents[2]
EXT = ".exe" if os.name == "nt" else ""
MODES = ("1_chieu", "bo_1_chieu", "tu_do")
MANY, FEW = 128, 64  # chi tiết trên MANY đỉnh (rập quét máy) thì bộ xếp nhận hình còn khoảng FEW đỉnh; bộ giải thứ hai cần mức này mới kịp gửi sơ đồ


class EngineError(RuntimeError):
    pass


class OutOfTime(EngineError):
    """Đơn hết giờ khi sơ đồ này chưa kịp có kết quả nào: máy bận hay rập quá nhiều đỉnh, không phải chương trình lõi hỏng."""


def binary(name: str) -> str:
    """Bản tự dựng trong engine/build được ưu tiên hơn bản dựng sẵn trong engine/bin. Đặt ENGINE_BIN để chỉ thư mục khác."""
    system = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"
    places = [ROOT / "engine" / "build", ROOT / "engine" / "bin" / f"{system}-{arch}"]
    if os.environ.get("ENGINE_BIN"):
        places = [Path(os.environ["ENGINE_BIN"])]
    for d in places:
        if (p := d / (name + EXT)).exists():
            return str(p)
    raise EngineError(f"chưa có chương trình {name} cho {system}-{arch}; dựng bằng engine/build.py")


@dataclass
class Item:
    """Một chi tiết trên sơ đồ. at = (tx, ty, r): tọa độ đỉnh là T + P nếu r = 0, T - P nếu r = 1."""
    set_no: int
    size: str
    piece: int  # chỉ số trong inst["pieces"]
    rots: int = 3  # bit 0: được đặt 0°, bit 1: được đặt 180°
    locked: bool = False
    at: tuple | None = None
    lift: float = 0.0  # độ lệch khổ nới của bộ xếp, chỉ để xếp tiếp cho đúng chỗ


@dataclass
class Nested:
    """Kết quả xếp một sơ đồ. spent là công đã dùng do bộ xếp đếm: 1 là khoảng một giây của một nhân nhanh."""
    items: list[Item]
    length: float
    efficiency: float
    spent: float = 0.0
    history: list = field(default_factory=list)
    whole: bool = True  # False: chương trình lõi tắt giữa chừng, đây là bản nó kịp in ra


def launch(name: str, *args, low=True) -> subprocess.Popen:
    """Chạy chương trình lõi. low: ưu tiên thấp hơn máy chủ web, để API và luồng sự kiện không giật khi mọi nhân đều đang tính.
    Trên Windows, low=False thì đặt hẳn mức trên thường: không đặt thì chương trình con theo mức của tiến trình mẹ, và khi mẹ ở mức thấp trên máy
    đang đầy việc, bộ chọn kế hoạch mất hơn 10 giây thay vì dưới một giây."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | (0 if low else getattr(subprocess, "ABOVE_NORMAL_PRIORITY_CLASS", 0))
    try:
        p = subprocess.Popen([binary(name), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
    except OSError as e:
        raise EngineError(f"không chạy được {name}: {e}") from None
    if low and hasattr(os, "setpriority"):
        with suppress(OSError):
            os.setpriority(os.PRIO_PROCESS, p.pid, 10)  # chương trình còn đang chờ đọc đề, nên các luồng mở sau đều theo mức này
    return p


def make_items(inst: dict, ratio: dict[str, int], mode: str, fixed: dict | None = None) -> list[Item]:
    """Đủ chi tiết cho ratio[cỡ] bộ mỗi cỡ. Chế độ mỗi bộ 1 chiều: các bộ lần lượt 0°, 180°, 0°..."""
    items, no = [], 0
    for size, n in ratio.items():
        pieces = [(k, p) for k, p in enumerate(inst["pieces"]) if p["size"] == size]
        for _ in range(n):
            no += 1
            base = {"1_chieu": 1, "bo_1_chieu": 1 + (no - 1) % 2, "tu_do": 3}[mode]
            for k, p in pieces:
                want = (fixed or {}).get((size, p["id"])) if mode == "tu_do" else None
                rots = base if want is None else 2 if want == 180 else 1
                items += [Item(no, size, k, rots) for _ in range(p["quantity"])]
    return items


@lru_cache(1024)
def _fewer(v: tuple) -> list:
    goc, best = Polygon(v), [list(p) for p in v]
    with suppress(GEOSException):  # đường viền tự chạm có thể làm phép tính hình hỏng: khi đó dùng hình tốt nhất đã có
        for e in (0.02, 0.05, 0.1, 0.2, 0.3, 0.45, 0.7, 1.0):
            q = goc.buffer(1.02 * e, join_style="mitre", mitre_limit=2).simplify(e).intersection(box(*goc.bounds))  # cắt theo hộp bao để không vượt khổ vải
            if q.geom_type == "Polygon" and q.is_valid and len(q.exterior.coords) - 1 < len(best) and (q := Polygon(q.exterior)).covers(goc):
                c = [list(p) for p in q.exterior.coords[:-1]]
                best = c if q.exterior.is_ccw else c[::-1]
                if len(best) <= FEW:
                    break
    return best


def light(v: list) -> list:
    """Hình gửi cho bộ xếp. Bước chuẩn bị của bộ xếp chậm theo bình phương số đỉnh, nên hình trên MANY đỉnh được thay bằng hình ít đỉnh chứa trọn nó, cùng hộp bao,
    phình ra không quá khoảng 2 mm. Xếp không chồng với hình thay thì hình gốc cũng không chồng. Kết quả luôn ghi bằng hình gốc."""
    return v if len(v) <= MANY else _fewer(tuple(map(tuple, v)))


def nest(inst: dict, items: list[Item], seconds: float, threads: int = 1, seed: int = 1, on_best=None,
         stop: threading.Event | None = None, table: float | None = None, until: float | None = None) -> Nested:
    """Xếp cho sơ đồ ngắn nhất có thể trong thời gian cho phép. Mọi chi tiết đã có `at` thì xếp tiếp từ đó.

    on_best(length, efficiency, [at]) được gọi mỗi khi có sơ đồ ngắn hơn. Đặt `stop` thì dừng và trả về kết quả ngắn nhất đã có
    (dừng ngay từ đầu thì vẫn có một cách xếp nhanh, hợp lệ). `table`: chiều dài bàn; sơ đồ chỉ dài hơn vài phần nghìn mm thì được ép sát cho vừa.
    `until`: mốc time.monotonic() mà tới đó phải trả lời bằng bản tốt nhất đã có. Chương trình lõi dựng hình xong mới nhìn đồng hồ, nên đơn rất nhiều đỉnh có thể chạy quá `seconds`.
    """
    if until and time.monotonic() >= until:
        raise OutOfTime("đơn đã hết giờ")
    used = sorted({i.piece for i in items})
    where = {k: n for n, k in enumerate(used)}
    shape = {k: inst["pieces"][k]["vertices"] for k in used}
    if not any(i.locked for i in items):  # chi tiết khóa có thể đang chạm sát nhau: phình ra là thành chồng, nên khi đó gửi hình gốc
        shape = {k: light(v) for k, v in shape.items()}
    real, sent = (sum(shoelace(s[i.piece]) for i in items) for s in ({k: inst["pieces"][k]["vertices"] for k in used}, shape))
    true = real / sent  # bộ xếp tính hiệu suất theo hình đã phình
    req = {"W": inst["W"], "seconds": seconds, "threads": threads, "seed": seed, "fit": table or 0,
           "types": [{"vertices": shape[k]} for k in used],
           "items": [{"type": where[i.piece], "rots": i.rots, "locked": int(i.locked), **({"at": [*i.at, i.lift]} if i.at else {})} for i in items]}
    p = launch("nest", "--theo")

    def feed():  # giữ stdin mở: bộ xếp dừng khi stdin đóng, kể cả khi tiến trình này bị tắt đột ngột
        with suppress(OSError):
            p.stdin.write(json.dumps(req).encode() + b"\n")
            p.stdin.flush()
    feeder = threading.Thread(target=feed, daemon=True)
    feeder.start()
    done = threading.Event()

    limit = min(time.monotonic() + seconds + max(10, 0.3 * seconds), until or float("inf"))

    def watch():
        while not done.wait(0.1):
            if time.monotonic() > limit:  # chương trình lõi đứng: tắt để mất một đợt xếp chứ không treo cả đơn; bản tốt nhất đã in ra vẫn dùng được
                p.kill()
                return
            if stop is not None and stop.is_set():
                feeder.join(5)
                if feeder.is_alive():  # chương trình lõi không đọc đầu vào: đóng ống lúc này sẽ kẹt cùng khóa ghi
                    p.kill()
                    return
                with suppress(OSError):
                    p.stdin.close()
                if not done.wait(5):
                    p.kill()
                return
    threading.Thread(target=watch, daemon=True).start()
    best, error, history = None, None, []
    try:
        for line in p.stdout:
            try:
                e = json.loads(line)
            except ValueError:
                continue  # dòng bị cắt giữa chừng khi dừng sớm
            if e["event"] == "error":
                error = e["message"]
            elif "at" in e:
                best = e
                e["efficiency"] *= true
                history.append((e["t"], e["efficiency"]))
                if on_best and e["event"] == "best":
                    on_best(e["length"], e["efficiency"], e["at"])
    finally:
        done.set()
        p.stdout.close()
        feeder.join()
        with suppress(OSError):
            p.stdin.close()
        p.wait()
    if best is None:
        if until and not error and time.monotonic() >= until:
            raise OutOfTime("đơn hết giờ khi chưa có sơ đồ nào")
        raise EngineError(error or p.stderr.read().decode(errors="replace")[-300:] or f"bộ xếp dừng đột ngột, mã {p.returncode}")
    out = [i if i.locked else Item(i.set_no, i.size, i.piece, i.rots, False, tuple(at[:3]), *at[3:]) for i, at in zip(items, best["at"])]
    return Nested(out, best["length"], best["efficiency"], best.get("work", 0.0), history, best["event"] == "done")


def has_second() -> bool:
    """Máy này có chương trình nest2 không."""
    try:
        return bool(binary("nest2"))
    except EngineError:
        return False


def second(inst: dict, order: dict[str, int], seconds: float, *, mode: str, threads: int, seed: int, base: int, max_layers: int, max_sets: int, table: float, on_marker, on_plan, quit) -> None:
    """Chạy bộ giải thứ hai (chương trình nest2) cho cả đơn: nó tự chọn kế hoạch, xếp các khối ít bộ rồi các sơ đồ của kế hoạch đó.

    on_marker(phối cỡ, Nested) được gọi mỗi khi có một khối hay sơ đồ ngắn hơn; spent lúc này là giây CPU. on_plan([(số lớp, phối cỡ)]) được gọi mỗi khi nó
    có kế hoạch cho cả đơn ít vải hơn, sau khi đã gửi đủ sơ đồ của kế hoạch đó. quit() trả về True thì dừng: đóng stdin
    để chương trình ghi nốt, một giây sau chưa thoát thì tắt hẳn. Thiếu chương trình hay nó hỏng thì ném EngineError; các sơ đồ đã nhận vẫn dùng được.
    ENGINE_SECOND_OPTS là tham số thêm cho nó, ví dụ "t1=0.4 K=3"; để trống thì theo mặc định trong mã của nó.
    """
    sizes = list(order)
    index = [k for k, p in enumerate(inst["pieces"]) if p["size"] in order]
    req = {"W": inst["W"], "order": [order[s] for s in sizes], "mode": mode, "max_layers": max_layers, "max_sets": max_sets, "table": table, "seconds": seconds,
           "threads": threads, "seed": seed, "opts": f"bo={base} {os.environ.get('ENGINE_SECOND_OPTS', '')}".strip(), "pieces": [{"size": sizes.index(p["size"]), "quantity": p["quantity"], "vertices": light(p["vertices"])} for p in map(inst["pieces"].__getitem__, index)]}
    p, done, error = launch("nest2", "--dong"), threading.Event(), None

    def feed():
        with suppress(OSError):
            p.stdin.write(json.dumps(req).encode() + b"\n")
            p.stdin.flush()

    def drain():  # ống lỗi đầy thì chương trình kẹt lại, nên phải đọc bỏ dần và chỉ giữ đoạn cuối
        for line in p.stderr:
            tail[:] = [*tail[-4:], line]

    def watch():
        while not done.wait(0.1):
            if quit():
                feeder.join(1)
                if not feeder.is_alive():  # chương trình chưa đọc hết đề thì lệnh đóng cũng kẹt theo, khi đó chỉ còn cách tắt
                    with suppress(OSError):
                        p.stdin.close()
                    done.wait(1)
                p.kill()
                return
    tail: list[bytes] = []
    feeder, reader = threading.Thread(target=feed, daemon=True), threading.Thread(target=drain, daemon=True)
    for t in (feeder, reader, threading.Thread(target=watch, daemon=True)):
        t.start()
    try:
        for line in p.stdout:
            try:
                e = json.loads(line)
            except ValueError:
                continue  # dòng bị cắt giữa chừng khi dừng sớm
            if e.get("event") == "error":
                error = e.get("message") or "không rõ lý do"
            elif e.get("event") == "marker" and (got := placed_sets(inst, sizes, mode, [[index[k], *rest] for k, *rest in e["at"]])):
                got[1].spent = float(e.get("work") or 0)
                on_marker(*got)
            elif e.get("event") == "plan":
                on_plan([(int(n), tuple(map(int, c))) for n, c in e["markers"]])
    finally:
        if p.poll() is None and not quit():
            with suppress(subprocess.TimeoutExpired):
                p.wait(2)
        done.set()
        p.kill()
        p.wait()
        feeder.join(1)
        reader.join(1)
        for f in (p.stdin, p.stdout, p.stderr):
            with suppress(OSError):
                f.close()
    if error or (p.returncode and not quit()):
        raise EngineError(f"bộ giải thứ hai dừng, mã {p.returncode}: {error or b''.join(tail).decode(errors='replace')[-200:]}")


def placed_sets(inst: dict, sizes: list[str], mode: str, at: list) -> tuple[tuple, Nested] | None:
    """Sơ đồ do chương trình khác xếp, mỗi chi tiết ghi [chi tiết, số thứ tự bộ, tx, ty, r]: trả về (phối cỡ, sơ đồ), hoặc None nếu có bộ thiếu hay thừa
    chi tiết, sai chiều sợi, hoặc ló ra ngoài khổ vải. Chồng lấn thì chưa xét ở đây."""
    sets, items = {}, []
    for k, no, x, y, r in at:
        sets.setdefault(no, []).append((k, int(r)))
        items.append(Item(no, inst["pieces"][k]["size"], k, 3 if mode == "tu_do" else 1 + int(r), at=(float(x), float(y), int(r))))
    ratio = dict.fromkeys(sizes, 0)
    for got in sets.values():
        size = inst["pieces"][got[0][0]]["size"]
        if sorted(k for k, _ in got) != [k for k, p in enumerate(inst["pieces"]) if p["size"] == size for _ in range(p["quantity"])]:
            return None
        if mode != "tu_do" and len({r for _, r in got}) > 1 or mode == "1_chieu" and got[0][1]:
            return None
        ratio[size] += 1
    if not items:
        return None
    xy = np.concatenate([vertices(inst, i) for i in items])
    (x0, y0), (x1, y1) = xy.min(0), xy.max(0)
    if y0 < -1e-3 or y1 > inst["W"] + 1e-3:
        return None
    number = {no: n for n, no in enumerate(sorted(sets, key=lambda no: (sizes.index(inst["pieces"][sets[no][0][0]]["size"]), no)), 1)}
    items = [replace(i, set_no=number[i.set_no], at=(i.at[0] - x0, *i.at[1:])) for i in items]
    area = sum(shoelace(inst["pieces"][i.piece]["vertices"]) for i in items)
    return tuple(ratio.values()), Nested(items, float(x1 - x0), 100 * area / (float(x1 - x0) * inst["W"]))


def vertices(inst: dict, item: Item) -> list[list[float]]:
    x, y, r = item.at
    s = -1.0 if r else 1.0
    return [[x + s * a, y + s * b] for a, b in inst["pieces"][item.piece]["vertices"]]


def solve_plans(order: list[int], max_sets: int, cost: dict[tuple, float], *, max_markers=4, marker_cost=0.0, spread_cost=0.0,
                max_layers=0, top=20, seconds=2.0, threads=4, wait=20.0) -> list[dict]:
    """Các kế hoạch khớp đúng đơn, tốn ít nhất đứng đầu: [{"cost": mm, "markers": [(số lớp, tổ hợp)]}].
    wait: số giây chờ thêm ngoài `seconds` trước khi coi là hỏng, cho lúc máy quá bận."""
    req = {"order": order, "max_sets": max_sets, "cost": [[*c, v] for c, v in cost.items()], "max_markers": max_markers, "marker_cost": marker_cost,
           "spread_cost": spread_cost, "max_layers": max_layers or 0, "top": top, "seconds": seconds, "threads": threads}
    p = launch("plan", low=False)  # chạy dưới một giây; để thấp thì khi máy bận nó bị các bộ xếp chiếm hết nhân và hết giờ chờ
    try:
        out, err = p.communicate(json.dumps(req).encode(), timeout=seconds + wait)
    except (OSError, subprocess.SubprocessError) as e:  # ghi rõ hỏng kiểu gì, để đọc nhật ký là biết do máy nghẽn hay do chương trình
        state = "còn đang chạy" if p.poll() is None else f"đã thoát với mã {p.returncode}"
        p.kill()
        with suppress(OSError, ValueError, subprocess.SubprocessError):  # máy nghẽn thì tắt xong cũng chưa thoát ngay: đừng để cả đơn đứng chờ
            p.communicate(timeout=1)
        late = isinstance(e, subprocess.TimeoutExpired)
        raise EngineError(f"bộ chọn kế hoạch không trả lời sau {seconds + wait:.1f} giây, chương trình {state}" if late else f"bộ chọn kế hoạch đứt đường truyền ({e}), chương trình {state}") from None
    try:
        r = json.loads(out)
    except ValueError:
        raise EngineError(f"bộ chọn kế hoạch trả về {len(out)} byte không đọc được, mã thoát {p.returncode}: {err.decode(errors='replace')[-200:]}") from None
    if "error" in r:
        raise EngineError(r["error"])
    return [{"cost": p["cost"], "markers": [(n, tuple(a)) for n, a in p["markers"]]} for p in r["plans"]]


def shelf(inst: dict, items: list[Item], widest_first=True, high=False) -> Nested:
    """Xếp hộp bao thành từng cột từ trái sang, không gọi bộ xếp: tốn vải nhưng tức thì và luôn hợp lệ. Dùng làm phương án dự phòng.
    high: chi tiết trên cùng của mỗi cột đẩy sát mép trên của khổ vải."""
    boxes = []
    for i in items:
        xs, ys = zip(*inst["pieces"][i.piece]["vertices"])
        boxes.append((max(xs) - min(xs), max(ys) - min(ys), xs, ys))
    out, cols, far = [None] * len(items), [], 0.0  # cột: [x, bề rộng, chiều cao đã dùng, chi tiết trên cùng]
    for k in sorted(range(len(items)), key=lambda k: -boxes[k][0]) if widest_first else range(len(items)):
        w, h, xs, ys = boxes[k]
        col = next((c for c in cols if c[1] >= w and c[2] + h <= inst["W"]), None)
        if col is None:
            cols.append(col := [far, w, 0.0, k])
            far += w
        x, y, r = col[0], col[2], 0 if items[k].rots & 1 else 1
        col[2:] = y + h, k
        out[k] = replace(items[k], at=(x + max(xs), y + max(ys), 1) if r else (x - min(xs), y - min(ys), 0), lift=0.0)
    for _, _, used, k in cols if high else ():
        x, y, r = out[k].at
        out[k] = replace(out[k], at=(x, y + max(0.0, inst["W"] - used), r))
    area = sum(shoelace(inst["pieces"][i.piece]["vertices"]) for i in items)
    return Nested(out, far, 100 * area / (far * inst["W"]))


def mirrored(inst: dict, n: Nested, axis: int) -> Nested:
    """Đảo thứ tự các cột (axis 0) hoặc thứ tự trong từng cột (axis 1) của một cách xếp hộp bao. Chi tiết giữ nguyên góc, không bị lật."""
    out, far = [], (n.length, inst["W"])[axis]
    for i in n.items:
        v = [p[axis] for p in vertices(inst, i)]
        at = list(i.at)
        at[axis] += far - max(v) - min(v)
        out.append(replace(i, at=tuple(at)))
    return replace(n, items=out)


def alike(inst: dict, a: Nested, b: Nested, tol=1.0) -> bool:
    """Hai cách xếp của cùng một sơ đồ có như nhau không: không kể dời cả sơ đồ, quay cả sơ đồ 180° và đổi chỗ các bản của một chi tiết. tol: mm."""
    box = {}
    for k in {i.piece for i in a.items}:
        v = np.array(inst["pieces"][k]["vertices"], float)
        mid, n = (v.min(0) + v.max(0)) / 2, len(v)
        symmetric = n % 2 == 0 and np.abs(v[:n // 2] + v[n // 2:] - 2 * mid).max() <= tol  # quay 180° ra chính nó, ví dụ hình chữ nhật
        box[k] = mid, (v.max(0) - v.min(0)) / 2, symmetric

    def places(n, sign):
        """[(chi tiết, góc, tâm)], gốc tọa độ dời về góc dưới bên trái của sơ đồ."""
        out = [(i.piece, not box[i.piece][2] and (i.at[2] != 0) == (sign > 0), sign * (np.array(i.at[:2]) + (-1 if i.at[2] else 1) * box[i.piece][0])) for i in n.items]
        low = np.min([c - box[k][1] for k, _, c in out], axis=0)
        return [(k, r, c - low) for k, r, c in out]
    one = places(a, 1)
    for sign in (1, -1):
        rest = places(b, sign)
        for k, r, c in one:
            j = next((j for j, (m, s, d) in enumerate(rest) if m == k and s == r and np.abs(c - d).max() <= tol), None)
            if j is None:
                break
            rest.pop(j)
        if not rest:
            return True
    return False
