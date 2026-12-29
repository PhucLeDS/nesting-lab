#!/usr/bin/env python3
"""kiem_ck.py DE.json BAI.json [--json]

Bộ kiểm theo đề chung kết: mục 3.2 (dạng tệp), 5 (góc xoay), 6 (hợp lệ), 7 (hiệu suất). Không đọc số nào do engine
tự báo: chiều dài và hiệu suất đều tính lại từ tọa độ. Tìm mọi lỗi, không dừng ở lỗi đầu.
"""
import json
import math
import sys
from collections import Counter, defaultdict

import numpy as np
import shapely

SAI = 0.01      # sai số chấp nhận của đề, mm
LE = 1e-9       # sai số của phép tính số thực


def so(v):
    return type(v) in (int, float) and math.isfinite(v)


def nguyen_duong(v):  # 30.0 và 30 là cùng một số trong JSON
    return so(v) and v == int(v) and v > 0


def ma_hop_le(v):
    return type(v) in (int, str)


def dinh(v):
    """Danh sách đỉnh thành mảng n × 2, hoặc None nếu không phải toàn số hữu hạn."""
    if not isinstance(v, list) or not all(isinstance(p, list) and len(p) == 2 and so(p[0]) and so(p[1]) for p in v):
        return None
    return np.array(v, dtype=float).reshape(-1, 2)


def lech(d):
    """Dời một đoạn cố định thì mọi tọa độ khớp trong 0,01 mm: khoảng rộng nhất của mỗi trục không quá hai lần số đó."""
    return bool((np.ptp(d, axis=0) <= 2 * SAI + LE).all())


def doc_de(de):
    """Đề: khổ vải, đơn, và mỗi mảnh theo (cỡ, tên): số lượng, đỉnh, diện tích."""
    manh = {}
    for p in de["pieces"]:
        khoa = (p["size"], p["id"])
        if khoa in manh:
            raise ValueError("đề có hai mảnh trùng cỡ và tên")
        v = np.array(p["vertices"], dtype=float)
        x, y = v[:, 0] - v[0, 0], v[:, 1] - v[0, 1]
        manh[khoa] = (p["quantity"], v, abs(float(x @ np.roll(y, -1) - y @ np.roll(x, -1))) / 2)
    return de["W"], {c: n for c, n in de["order"].items() if n}, manh


def dien_tich_bo(manh, co):
    return sum(q * a for (c, _), (q, _, a) in manh.items() if c == co)


def chong(hinh):
    """Các cặp mảnh chồng nhau dày hơn 0,01 mm: phần giao co vào 0,005 mm vẫn còn."""
    hinh = np.where(shapely.is_valid(hinh), hinh, shapely.make_valid(hinh))
    a, b = shapely.STRtree(hinh).query(hinh, predicate="intersects")
    a, b = a[a < b], b[a < b]
    con = ~shapely.is_empty(shapely.buffer(shapely.intersection(hinh[a], hinh[b]), -SAI / 2))
    return list(zip(a[con].tolist(), b[con].tolist()))


def cham(de, bai):
    """Trả về dat, loi (mã lỗi và chỗ), so_do, vai_mm, hieu_suat."""
    W, don, manh = doc_de(de)
    loi, so_lop, so_ban = [], {}, {}
    ket = dict(dat=False, loi=loi, so_do=[], vai_mm=None, hieu_suat=None)
    bao = lambda ma, **o: loi.append(dict(ma=ma, **o))
    if not isinstance(bai, dict) or not all(isinstance(bai.get(k), list) for k in ("markers", "placements")):
        bao("dang_tep")
        return ket

    for m in bai["markers"]:
        k = m.get("marker_id") if isinstance(m, dict) else None
        if not ma_hop_le(k):
            bao("marker_id")
            continue
        if k in so_lop:
            bao("marker_trung", so_do=k)
            continue
        lop = m.get("spreads")
        if not isinstance(lop, list) or not lop or not all(map(nguyen_duong, lop)):
            bao("spreads", so_do=k)
            lop = []
        so_lop[k], so_ban[k] = int(sum(lop)), len(lop)

    hinh, chu, bo, co_bo = defaultdict(list), defaultdict(list), defaultdict(Counter), defaultdict(set)
    dai = {}
    for i, p in enumerate(bai["placements"]):
        k = p.get("marker_id") if isinstance(p, dict) else None
        if not ma_hop_le(k) or k not in so_lop:
            bao("manh_ngoai_so_do", manh=i)
            continue
        b, co, ten = p.get("set_id"), p.get("size"), p.get("piece_id")
        if not ma_hop_le(b):
            bao("set_id", so_do=k, manh=i)
            continue
        if not isinstance(co, str) or not isinstance(ten, str) or (co, ten) not in manh:
            bao("manh_la", so_do=k, bo=b, manh=i)
            continue
        co_bo[k, b].add(co)
        bo[k, b][co, ten] += 1
        v, goc = dinh(p.get("vertices")), manh[co, ten][1]
        if v is None:
            bao("dinh", so_do=k, bo=b, manh=i)
            continue
        if v.shape != goc.shape or not (lech(v - goc) or lech(v + goc)):
            bao("hinh_dang", so_do=k, bo=b, manh=i)
        if len(v) < 3:
            continue
        if v[:, 1].min() < -SAI - LE or v[:, 1].max() > W + SAI + LE or v[:, 0].min() < -SAI - LE:
            bao("ngoai_vai", so_do=k, bo=b, manh=i)
        dai[k] = max(dai.get(k, 0.0), float(v[:, 0].max()))
        hinh[k].append(shapely.Polygon(v))
        chu[k].append(i)

    for k, h in hinh.items():
        for a, b in chong(np.array(h, dtype=object)):
            bao("chong", so_do=k, manh=chu[k][a], voi=chu[k][b])

    ra, dem = Counter(), defaultdict(Counter)
    for (k, b), co in co_bo.items():
        if len(co) > 1:
            bao("bo_nhieu_co", so_do=k, bo=b)
            continue
        co = next(iter(co))
        if bo[k, b] != {khoa: q for khoa, (q, _, _) in manh.items() if khoa[0] == co}:
            bao("thieu_thua_manh", so_do=k, bo=b)
        dem[k][co] += 1
        ra[co] += so_lop[k]
    for k in so_lop:
        if k not in dem and not any(kk == k for kk, _ in co_bo):
            bao("so_do_trong", so_do=k)
    if ra != Counter(don):
        bao("sai_don", co=sorted(c for c in ra.keys() | don.keys() if ra[c] != don.get(c, 0)))

    ket["so_do"] = [dict(id=k, bo=sum(dem[k].values()), co=dict(dem[k]), lop=so_lop[k], ban=so_ban[k], dai=dai.get(k)) for k in so_lop]
    ket["dat"] = not loi
    if ket["dat"]:
        A = sum(n * dien_tich_bo(manh, c) for c, n in don.items())
        ket["vai_mm"] = sum(s["dai"] * s["lop"] for s in ket["so_do"])
        ket["hieu_suat"] = 100 * A / (ket["vai_mm"] * W)
    return ket


def cham_tep(de, duong_dan):
    """Như trên, từ tệp của engine. Tệp hỏng tới đâu cũng chỉ là một bài không hợp lệ."""
    try:
        with open(duong_dan, encoding="utf-8-sig") as f:
            bai = json.load(f)
        return cham(de, bai)
    except (ValueError, RecursionError, OverflowError, shapely.errors.ShapelyError) as e:
        return dict(dat=False, loi=[dict(ma="khong_doc_duoc", kieu=type(e).__name__)], so_do=[], vai_mm=None, hieu_suat=None)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    with open(sys.argv[1], encoding="utf-8") as f:
        kq = cham_tep(json.load(f), sys.argv[2])
    if "--json" in sys.argv:  # cho khung chạy: đủ mọi số, không in ra log
        print(json.dumps(kq, ensure_ascii=False))
        sys.exit(0)
    # Chỉ in loại lỗi và số lần, không in chỗ hay kích thước.
    print("DAT %.4f %%" % kq["hieu_suat"] if kq["dat"] else "KHONG HOP LE", dict(Counter(e["ma"] for e in kq["loi"])) or "")
    sys.exit(not kq["dat"])
