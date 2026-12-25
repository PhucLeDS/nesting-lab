#!/usr/bin/env python3
"""Đổi kết quả nộp sang tệp mà trang kiểm tra của BTC nạp được, để tự thử trên https://it-hackathon-2026.vercel.app/

    python bench/doi_sang_web.py set_XXXXXX.json output.json kq_web.json
    python bench/doi_sang_web.py set_XXXXXX.json output.json kq_web_xoay.json --xoay 3e-6
    python bench/doi_sang_web.py selftest

Trên trang: xóa ô "JSON đầu vào", dán nguyên nội dung set_XXXXXX.json vào, bấm "Nạp bố trí" chọn kq_web.json, xem ô "Vi phạm", bấm "Nộp".
Trang chỉ tự đọc được góc 0/90/180/270, nên tệp này ghi thêm góc xoay và ô đặt mảnh. Trang nhận tối đa 400 mảnh.
--xoay A: xoay mỗi mảnh một góc riêng trong khoảng -A..A (radian), giống final_nudge, để xem trang có hết báo nhầm không.

rotation: độ, ngược chiều kim đồng hồ, trong [0, 360).  x, y: góc dưới trái của ô vuông cạnh 2R có tâm là trọng tâm G của mảnh,
R là khoảng cách xa nhất từ G tới một đỉnh. Chỉ dùng thư viện chuẩn.
"""
import json
import math
import random
import sys


def centroid(v):
    area = cx = cy = 0.0
    x0, y0 = v[0]  # measured from one corner, so large coordinates do not cost digits
    for i in range(len(v)):
        ax, ay = v[i - 1][0] - x0, v[i - 1][1] - y0
        bx, by = v[i][0] - x0, v[i][1] - y0
        c = ax * by - bx * ay
        area += c
        cx += (ax + bx) * c
        cy += (ay + by) * c
    return x0 + cx / (3 * area), y0 + cy / (3 * area)


def angle(p, q):
    """Rotation that takes p to q in the least squares sense, in degrees."""
    n = len(p)
    pm = [sum(a[i] for a in p) / n for i in (0, 1)]
    qm = [sum(a[i] for a in q) / n for i in (0, 1)]
    re = im = 0.0
    for (a, b), (c, d) in zip(p, q):
        a, b, c, d = a - pm[0], b - pm[1], c - qm[0], d - qm[1]
        re += a * c + b * d
        im += a * d - b * c
    deg = math.degrees(math.atan2(im, re)) % 360.0
    return 0.0 if deg >= 360.0 else deg


def scatter(inst, sol, most):
    """Turn piece i about its centroid by its own angle within +-most, as `final_nudge` does.

    Pieces less than 20 mm apart differ by at least a tenth of `most`. A corner that leaves the sheet is moved back.
    """
    rng, boxes, turns, out = random.Random(1), [], [], []
    for p in sol["placements"]:
        if "vertices" not in p:
            out.append(p)
            continue
        x, y = zip(*p["vertices"])
        box = min(x), max(x), min(y), max(y)
        near = [t for t, o in zip(turns, boxes)
                if math.hypot(max(0, o[0] - box[1], box[0] - o[1]), max(0, o[2] - box[3], box[2] - o[3])) < 20]
        best = (-1, 0)
        for _ in range(40):
            t = rng.uniform(-1, 1)
            best = max(best, (min((abs(t - n) for n in near), default=2), t))
            if best[0] >= 0.1:
                break
        boxes.append(box)
        turns.append(best[1])
        a = most * best[1]
        c, s = math.cos(a), math.sin(a)
        gx, gy = centroid(p["vertices"])
        v = [[gx + (x - gx) * c - (y - gy) * s, gy + (x - gx) * s + (y - gy) * c] for x, y in p["vertices"]]
        for k, size in ((0, inst.get("L", 6000)), (1, inst.get("W", 1500))):
            lo, hi = min(q[k] for q in v), max(q[k] for q in v)
            move = max(-lo, 0) + min(size - hi, 0)
            for q in v:
                q[k] += move
        out.append({**p, "vertices": v})
    return {"placements": out}


def convert(inst, sol):
    shape = {p["id"]: p for p in inst["pieces"]}
    out = []
    for p in sol["placements"]:
        t = shape[p["piece_id"]]
        if "radius" in t:
            x, y = p["center"]
            out.append({**p, "rotation": 0, "x": x - t["radius"], "y": y - t["radius"]})
            continue
        v, q = t["vertices"], p["vertices"]
        g = centroid(v)
        r = max(math.hypot(a - g[0], b - g[1]) for a, b in v)
        gx, gy = centroid(q)
        out.append({**p, "rotation": angle(v, q), "x": gx - r, "y": gy - r})
    return {"placements": out}


def rebuild(t, p):
    """Vertices as the page computes them from rotation, x and y."""
    v = t["vertices"]
    g = centroid(v)
    r = max(math.hypot(a - g[0], b - g[1]) for a, b in v)
    c, s = math.cos(math.radians(p["rotation"])), math.sin(math.radians(p["rotation"]))
    return [[p["x"] + r + (a - g[0]) * c - (b - g[1]) * s, p["y"] + r + (a - g[0]) * s + (b - g[1]) * c] for a, b in v]


def worst(inst, web):
    shape = {p["id"]: p for p in inst["pieces"]}
    return max((math.dist(a, b) for p in web["placements"] if "vertices" in p
                for a, b in zip(rebuild(shape[p["piece_id"]], p), p["vertices"])), default=0.0)


def selftest():
    piece = {"id": "a", "quantity": 1, "vertices": [[0, 0], [300, 10], [280, 90], [120, 60], [15, 100]]}
    inst = {"L": 6000, "W": 1500, "pieces": [piece, {"id": "o", "quantity": 1, "radius": 40}]}
    pl = [{"set_id": 1, "piece_id": "o", "center": [500, 60]}]
    for k, (deg, x, y) in enumerate([(0, 1, 2), (90, 900, 40), (187.25, 5000, 700), (359.999, 3000, 1300)], 1):
        c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        pl.append({"set_id": k, "piece_id": "a", "vertices": [[x + a * c - b * s, y + a * s + b * c] for a, b in piece["vertices"]]})
    web = convert(inst, {"placements": pl})
    assert worst(inst, web) < 1e-9
    assert [round(p["rotation"], 3) for p in web["placements"]] == [0, 0, 90, 187.25, 359.999]
    assert (web["placements"][0]["x"], web["placements"][0]["y"]) == (460, 20)
    turned = scatter(inst, {"placements": pl}, 1e-6)
    moved = max(math.dist(a, b) for p, q in zip(pl[1:], turned["placements"][1:]) for a, b in zip(p["vertices"], q["vertices"]))
    assert 0 < moved < 0.001 and worst(inst, convert(inst, turned)) < 1e-9
    print("doi_sang_web.py: tu kiem tra dat")


def main():
    if sys.argv[1:] == ["selftest"]:
        return selftest()
    if len(sys.argv) not in (4, 6) or (len(sys.argv) == 6 and sys.argv[4] != "--xoay"):
        sys.exit(__doc__)
    inst, sol = (json.loads(open(p, encoding="utf-8-sig").read()) for p in sys.argv[1:3])
    if len(sys.argv) == 6:
        sol = scatter(inst, sol, float(sys.argv[5]))
    web = convert(inst, sol)
    with open(sys.argv[3], "w", encoding="utf-8") as f:
        json.dump(web, f)
    n = len(web["placements"])
    print(f"{sys.argv[3]}: {n} manh, sai so dung lai {worst(inst, web):.1e} mm" + (" -- QUA 400 MANH, trang khong nhan" if n > 400 else ""))


if __name__ == "__main__":
    main()
