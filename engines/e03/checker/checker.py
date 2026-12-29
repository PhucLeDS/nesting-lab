"""Bộ kiểm tra độc lập cho kết quả Cutting Plan (đề Chung kết IT Hackathon 2026, mục 3.2, 4, 5, 6).

Không dùng chung mã với lõi xếp: mọi điều kiện được tính lại từ dữ liệu đầu vào và file kết quả.

Dùng:  python checker.py input.json ket_qua.json [--che-do 1_chieu|bo_1_chieu|tu_do]
                         [--max-lop N] [--max-bo N] [--ban-cat MM] [--goc goc.json] [--nghiem] [--json]
Mã thoát 0 nếu hợp lệ, 1 nếu có vi phạm, 2 nếu không đọc được file, dữ liệu đầu vào sai hoặc góc đặt riêng sai.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from reprlib import repr as brief  # xem planio.py

import numpy as np
import shapely
from shapely import STRtree
from shapely.geometry import Polygon

if __package__:
    from .metrics import compute_metrics, is_int, is_num, is_points
    from .planio import TOL, InputError, parse_json, read_input, show
else:
    from metrics import compute_metrics, is_int, is_num, is_points
    from planio import TOL, InputError, parse_json, read_input, show

STRICT_TOL = 1e-6  # mm và mm²: chỉ chừa nhiễu của phép tính số thực
# Lưới làm tròn khi tính phần giao. Bỏ đi thì GEOS đôi khi trả về nguyên diện tích một mảnh cho hai mảnh
# chỉ chung cạnh (đo trên rập thật: 10 trong 7518 cặp), tức là báo chồng oan đúng thế xếp hay gặp nhất.
GRID = 1e-10  # mm
MODES = ("1_chieu", "bo_1_chieu", "tu_do")
RULES = {"cau-truc": "Danh sách sơ đồ và bàn trải đọc được", "hinh-dang": "Giữ nguyên hình rập, không lật", "chieu": "Đúng chiều hướng đã chọn",
         "trong-vai": "Nằm trọn trong khổ vải", "khong-chong": "Không mảnh nào chồng lên nhau", "du-bo": "Bộ nào cũng đủ chi tiết",
         "dung-don": "Đúng số lượng từng cỡ", "gioi-han": "Không vượt giới hạn đã nhập"}


def match_angle(P, Q):
    """[(sai lệch lớn nhất theo từng tọa độ, góc)] cho 0 và 180, khớp nhất đứng đầu. Q = T + P hoặc Q = T - P."""
    P, Q = np.asarray(P, float), np.asarray(Q, float)
    # T đặt giữa khoảng sai lệch thì sai lệch lớn nhất là nhỏ nhất có thể.
    return sorted((float(np.ptp(Q - s * P, axis=0).max()) / 2, ang) for ang, s in ((0, 1.0), (180, -1.0)))


def _shift(geoms, offset):
    xy, k = shapely.get_coordinates(geoms, return_index=True)
    return shapely.set_coordinates(geoms, xy - offset[k])


def _is_deep(a, b, inter) -> bool:
    """Phần chồng `inter` của a và b có ăn sâu quá TOL không.

    Hai phép đo bù nhau, và không phép nào bắt nhầm cặp tách rời được bằng cách dời tối đa TOL:
    đỉnh của mảnh này nằm sâu trong mảnh kia (mũi nhọn đâm vào), và co mỗi mảnh vào TOL/2 mà vẫn
    chồng (hai dải bắt chéo, không đỉnh nào nằm trong mảnh kia).
    """
    pts = shapely.points(shapely.get_coordinates(inter))
    if max(shapely.distance(pts, g.boundary).max() for g in (a, b)) > TOL:
        return True
    a, b = (g.buffer(-TOL / 2, join_style="mitre") for g in (a, b))
    return a.intersection(b, grid_size=GRID).area > 1e-9


def find_overlaps(polys, strict: bool = False):
    """(các cặp [(i, j, mm² chồng)] vi phạm, mm² chồng lớn nhất kể cả cặp còn trong sai số)."""
    P = np.array(polys, dtype=object)
    i, j = STRtree(P).query(P, predicate="intersects")
    i, j = i[i < j], j[i < j]
    # Dời từng cặp về sát gốc: từ x cỡ trăm mét, GRID gần bằng bước nhảy của số thực nên GEOS có lúc văng ngoại lệ,
    # có lúc trả diện tích 0 cho cặp chồng thật. Dời một số nguyên mm nên phép trừ không sinh thêm sai số.
    A, B = P[i], P[j]
    corner = np.floor(shapely.bounds(A)[:, :2])
    A, B = _shift(A, corner), _shift(B, corner)
    inter = shapely.intersection(A, B, grid_size=GRID)
    area = shapely.area(inter)
    bad = [(int(i[k]), int(j[k]), float(area[k])) for k in np.flatnonzero(area > 1e-9)
           if (strict and area[k] > STRICT_TOL) or _is_deep(A[k], B[k], inter[k])]
    return bad, float(area.max(initial=0.0))


def check(inst: dict, sol: dict, mode: str = "tu_do", max_layers=None, max_sets=None, table=None, fixed=None,
          strict: bool = False, minutes=None) -> dict:
    """Kiểm tra mọi điều kiện ở mục 6. Trả về {"valid", "errors", "max_overlap_mm2", "rules"} kèm chỉ tiêu của compute_metrics.

    rules: cùng các lỗi đó xếp vào 8 nhóm điều kiện, mỗi nhóm {id, label, ok, issues: [{text, marker, items}], measured}.
    items là vị trí của chi tiết trong danh sách placements.

    inst: kết quả của planio.parse_input. sol: file kết quả đã đọc từ JSON, hỏng định dạng cũng chỉ báo lỗi.
    fixed: {(size, piece_id): 0|180} là góc người dùng đặt riêng ở chế độ tự do. Trỏ tới chi tiết không có hoặc góc
    khác 0 và 180 thì ném InputError: bỏ qua là báo hợp lệ trong khi yêu cầu của người dùng chưa được kiểm tra.
    strict: dùng nội bộ, siết sai số còn 1e-6. Đạt chế độ nghiêm thì chắc chắn đạt chế độ thường.
    """
    if mode not in MODES:
        raise ValueError(f"chế độ lạ: {mode}")
    tol = STRICT_TOL if strict else TOL
    err: list[str] = []
    found: dict[str, list[dict]] = {k: [] for k in RULES}

    def bad(rule, text, marker=None, items=None):
        err.append(text)
        found[rule].append({"text": text} | ({} if marker is None else {"marker": marker}) | ({} if items is None else {"items": items}))
    deviation = outside = 0.0
    rotated = wrong_way = required = missing = extra = 0
    W, order = inst["W"], {s: n for s, n in inst["order"].items() if n > 0}
    types = {(p["size"], p["id"]): p["vertices"] for p in inst["pieces"]}
    fixed = fixed or {}
    wrong = [f"góc đặt riêng {'/'.join(k) if isinstance(k, tuple) else show(k)}: không khớp chi tiết nào cần cắt" for k in fixed if k not in types]
    wrong += [f"góc đặt riêng {'/'.join(k)}: phải là 0 hoặc 180, đang là {brief(v)}"
              for k, v in fixed.items() if k in types and not (is_num(v) and v in (0, 180))]
    if wrong:
        raise InputError(wrong)
    need: dict[str, Counter] = defaultdict(Counter)
    for p in inst["pieces"]:
        need[p["size"]][p["id"]] += p["quantity"]

    lists = {}
    for key in ("markers", "placements"):
        lists[key] = sol.get(key) if isinstance(sol, dict) else None
        if not isinstance(lists[key], list):
            bad("cau-truc", f"file kết quả thiếu danh sách {key}")
            lists[key] = []

    spreads: dict[int, list[int]] = {}
    for m in lists["markers"]:
        mid, sp = (m.get("marker_id"), m.get("spreads")) if isinstance(m, dict) else (None, None)
        if not is_int(mid):
            bad("cau-truc", f"markers: marker_id phải là số nguyên, đang là {brief(mid)}")
            continue
        if mid in spreads:
            bad("cau-truc", f"sơ đồ {mid}: trùng marker_id", mid)
            continue
        # is_num chặn từ 1e9 để chỉ tiêu không tràn số. Đơn hàng cũng bị chặn ở mức đó nên không loại oan.
        if not isinstance(sp, list) or not sp or not all(is_int(x) and is_num(x) and x > 0 for x in sp):
            bad("cau-truc", f"sơ đồ {mid}: spreads phải là danh sách số nguyên dương nhỏ hơn 1 tỉ, đang là {brief(sp)}", mid)
            sp = []
        for x in sp:
            if max_layers is not None and x > max_layers:
                bad("gioi-han", f"sơ đồ {mid}: bàn trải {x} lớp vượt giới hạn {max_layers}", mid)
        spreads[mid] = sp

    placed: list[dict] = []  # các chi tiết đọc được, để tính chỉ tiêu
    by_marker: dict[int, list[dict]] = defaultdict(list)
    for k, pl in enumerate(lists["placements"]):
        if not isinstance(pl, dict):
            bad("cau-truc", f"placements #{k}: phải là một đối tượng JSON", None, [k])
            continue
        mid, sid, size, pid = (pl.get(x) for x in ("marker_id", "set_id", "size", "piece_id"))
        tag = f"sơ đồ {show(mid)} bộ {show(sid)} {show(size)}/{show(pid)} (#{k})"
        if not is_int(mid) or mid not in spreads:
            bad("cau-truc", f"{tag}: marker_id không có trong markers", mid if is_int(mid) else None, [k])
            continue
        if not is_int(sid):
            bad("cau-truc", f"{tag}: set_id phải là số nguyên", mid, [k])
            continue
        P = types.get((size, pid)) if isinstance(size, str) and isinstance(pid, str) else None
        if P is None:
            bad("hinh-dang", f"{tag}: không có chi tiết này trong dữ liệu đầu vào", mid, [k])
            continue
        Q = pl.get("vertices")
        if Q is None:
            bad("du-bo", f"{tag}: chưa được đặt lên vải", mid, [k])
            continue
        if not is_points(Q) or len(P) != len(Q):
            bad("hinh-dang", f"{tag}: sai số đỉnh hoặc tọa độ không hợp lệ", mid, [k])
            continue
        fits = match_angle(P, Q)
        ok = {ang for e, ang in fits if e <= tol}
        deviation = max(deviation, fits[0][0])
        rotated += bool(ok) and 0 not in ok
        if not ok:
            bad("hinh-dang", f"{tag}: không phải bản giữ nguyên hoặc xoay 180° (lệch {fits[0][0]:.4g} mm)", mid, [k])
        x0, y0, y1 = min(q[0] for q in Q), min(q[1] for q in Q), max(q[1] for q in Q)
        outside = max(outside, -x0, -y0, y1 - W)
        if x0 < -tol or y0 < -tol or y1 > W + tol:
            bad("trong-vai", f"{tag}: ra ngoài tấm vải (x từ {x0:.7g}, y {y0:.7g}..{y1:.7g}, khổ {W})", mid, [k])
        if mode == "1_chieu" and ok and 0 not in ok:
            wrong_way += 1
            bad("chieu", f"{tag}: xoay 180° trong chế độ tất cả 1 chiều", mid, [k])
        want = fixed.get((size, pid))
        if mode == "tu_do" and want is not None and ok and want not in ok:
            wrong_way += 1
            bad("chieu", f"{tag}: sai góc người dùng đặt ({want}°)", mid, [k])
        poly = Polygon(Q)
        if not poly.is_valid:  # rập có khía tự chạm; rập méo thì đã báo sai hình ở trên
            poly = shapely.make_valid(poly, method="structure", keep_collapsed=False)
        placed.append(pl)
        by_marker[mid].append({"k": k, "tag": tag, "sid": sid, "size": size, "pid": pid, "ok": ok, "poly": poly})

    metrics = compute_metrics(inst, {"markers": [{"marker_id": m, "spreads": sp} for m, sp in spreads.items()],
                                     "placements": placed}, minutes)
    max_overlap = 0.0
    for row in metrics["markers"]:
        mid, length = row["marker_id"], row["length_m"] * 1000
        items = by_marker[mid]
        if not items:
            bad("cau-truc", f"sơ đồ {mid}: không có chi tiết nào", mid)
            continue
        sets: dict[int, list[dict]] = defaultdict(list)
        for it in items:
            sets[it["sid"]].append(it)
        for sid, its in sets.items():
            sizes = {i["size"] for i in its}
            if len(sizes) != 1:
                bad("du-bo", f"sơ đồ {mid} bộ {sid}: lẫn nhiều cỡ {sorted(sizes)}", mid, [i["k"] for i in its])
                continue
            s = sizes.pop()
            have = Counter(i["pid"] for i in its)
            required, missing, extra = required + need[s].total(), missing + (need[s] - have).total(), extra + (have - need[s]).total()
            if have != need[s]:
                bad("du-bo", f"sơ đồ {mid} bộ {sid} cỡ {s}: thiếu {dict(need[s] - have)} thừa {dict(have - need[s])}", mid, [i["k"] for i in its])
            if mode == "bo_1_chieu" and not set.intersection(*[i["ok"] or {0, 180} for i in its]):
                wrong_way += min(sum(a not in (i["ok"] or {0, 180}) for i in its) for a in (0, 180))
                bad("chieu", f"sơ đồ {mid} bộ {sid} cỡ {s}: các chi tiết không cùng một chiều", mid, [i["k"] for i in its])
        if max_sets is not None and row["sets"] > max_sets:
            bad("gioi-han", f"sơ đồ {mid}: {row['sets']} bộ vượt giới hạn {max_sets}", mid)
        # Mục 6 chỉ cho sai số 0,01 mm với tọa độ đỉnh, phần chồng và biên vải, không cho bàn cắt.
        if table is not None and length > table + STRICT_TOL:
            bad("gioi-han", f"sơ đồ {mid}: dài {length:.3f} mm vượt bàn cắt {table}", mid)
        pairs, worst = find_overlaps([i["poly"] for i in items], strict)
        max_overlap = max(max_overlap, worst)
        for i, j, a in pairs:
            bad("khong-chong", f"{items[i]['tag']} chồng lên {items[j]['tag']}: {a:.4g} mm²", mid, [items[i]["k"], items[j]["k"]])
    made = metrics["products"]
    for s in sorted(set(order) | set(made)):
        if made.get(s, 0) != order.get(s, 0):
            bad("dung-don", f"cỡ {s}: cắt {made.get(s, 0)}, đặt hàng {order.get(s, 0)}")
    rows = metrics["markers"]
    measured = {"cau-truc": {"markers": len(lists["markers"]), "placements": len(lists["placements"])},
                "hinh-dang": {"max_deviation_mm": deviation}, "chieu": {"rotated": rotated, "wrong": wrong_way},
                "trong-vai": {"max_outside_mm": outside}, "khong-chong": {"max_overlap_mm2": max_overlap},
                "du-bo": {"required": required, "placed": len(placed), "missing": missing, "extra": extra},
                "dung-don": {"max_abs_diff": max((abs(made.get(s, 0) - order.get(s, 0)) for s in set(order) | set(made)), default=0)},
                "gioi-han": {"max_spread_layers": max((x for m in rows for x in m["spreads"]), default=0), "max_marker_sets": max((m["sets"] for m in rows), default=0),
                             "max_marker_length_mm": max((m["length_m"] * 1000 for m in rows), default=0.0)}}
    rules = [{"id": k, "label": label, "ok": not found[k], "issues": found[k], "measured": measured[k]} for k, label in RULES.items()]
    return {"valid": not err, "errors": err, "max_overlap_mm2": max_overlap, "rules": rules, **metrics}


def _read_result(path):
    try:
        return parse_json(Path(path).read_bytes())
    except InputError as e:
        raise InputError([f"{path}: {m}" for m in e.errors]) from None


def _read_angles(path) -> dict:
    goc = _read_result(path)
    if not isinstance(goc, dict):
        raise InputError([f'{path}: file góc phải có dạng {{"S/R1": 180, ...}}'])
    return {tuple(k.split("/", 1)): v for k, v in goc.items()}


def main(argv=None) -> int:
    # Tên chi tiết trong file hỏng có thể chứa ký tự không ghi được ra UTF-8, ví dụ \ud800: in dạng \ud800 thay vì văng lỗi.
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    ap = argparse.ArgumentParser(description="Kiểm tra kết quả Cutting Plan")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--che-do", default="tu_do", choices=MODES)
    ap.add_argument("--max-lop", type=int)
    ap.add_argument("--max-bo", type=int)
    ap.add_argument("--ban-cat", type=float)
    ap.add_argument("--goc", help='JSON {"S/R1": 180, ...}')
    ap.add_argument("--nghiem", action="store_true", help="siết sai số còn 1e-6, dùng nội bộ")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        inst, sol = read_input(a.input), _read_result(a.output)
        r = check(inst, sol, a.che_do, a.max_lop, a.max_bo, a.ban_cat, _read_angles(a.goc) if a.goc else None, a.nghiem)
    except InputError as e:
        print("dữ liệu đầu vào sai:", *e.errors, sep="\n  - ")
        return 2
    except OSError as e:
        print(f"không đọc được file: {e}")
        return 2
    if a.json:
        print(json.dumps(r, ensure_ascii=False))
    else:
        print(f"{'HỢP LỆ' if r['valid'] else 'KHÔNG HỢP LỆ'}  hiệu suất {r['efficiency']:.3f}%  vải {r['fabric_m']:.3f} m  "
              f"thừa {r['waste_m']:.3f} m  {r['num_markers']} sơ đồ, {r['num_spreads']} bàn trải")
        for m in r["markers"]:
            print(f"  sơ đồ {m['marker_id']}: {m['ratio']} × {m['spreads']} lớp, dài {m['length_m']:.4f} m, {m['efficiency']:.2f}%")
        for e in r["errors"][:30]:
            print("  -", e)
        if len(r["errors"]) > 30:
            print(f"  … còn {len(r['errors']) - 30} lỗi nữa")
    return 0 if r["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
