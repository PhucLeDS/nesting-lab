"""Tám chỉ tiêu ở mục 3.2 của đề, tính thẳng từ dữ liệu đầu vào và file kết quả.

Không xét kết quả có hợp lệ hay không: phương án đang chỉnh tay dở dang vẫn có chỉ tiêu để hiển thị.
Bộ kiểm tra cũng lấy chỉ tiêu từ đây nên số trên giao diện và số khi kiểm tra luôn là một.
"""
from __future__ import annotations

from collections import Counter, defaultdict

SIZES = ("S", "M", "L", "XL")


def is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def is_num(v) -> bool:
    """Số hữu hạn. Chặn ở 1e9 mm để loại luôn NaN, vô cực và số nguyên quá lớn cho kiểu float."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e9


def is_points(v) -> bool:
    """Danh sách [x, y] toàn số hữu hạn."""
    return isinstance(v, (list, tuple)) and all(
        isinstance(q, (list, tuple)) and len(q) == 2 and is_num(q[0]) and is_num(q[1]) for q in v)


def shoelace(v) -> float:
    n = len(v)
    return abs(sum(v[i][0] * v[(i + 1) % n][1] - v[(i + 1) % n][0] * v[i][1] for i in range(n))) / 2


def sort_sizes(sizes) -> list[str]:
    """S, M, L, XL trước, cỡ lạ xếp sau theo tên."""
    return sorted(sizes, key=lambda s: (SIZES.index(s) if s in SIZES else len(SIZES), s))


def compute_metrics(inst: dict, result: dict, minutes: float | None = None) -> dict:
    """Chỉ tiêu của phương án `result` (định dạng mục 3.2) cho đơn hàng `inst` (định dạng mục 3.1).

    `minutes` là thời gian xử lý do bên gọi đo. Số trả về chưa làm tròn, đơn vị nằm trong tên khóa:
      num_markers, num_spreads, fabric_m, avg_m_per_product, m_per_product {cỡ: m}, waste_m, time_min;
      efficiency (%) là hiệu suất toàn đơn hàng ở mục 7;
      area_m2, fabric_m2: cộng dồn qua nhiều bộ dữ liệu rồi chia nhau thì ra hiệu suất chung ở mục 7;
      products {cỡ: số sản phẩm cắt được};
      markers: [{marker_id, ratio {cỡ: số bộ}, sets, spreads, layers, length_m, efficiency}].
    Diện tích lấy theo rập gốc. Chi tiết không có trong rập hoặc trỏ tới sơ đồ không tồn tại bị bỏ qua.
    """
    W = inst["W"]
    area_of = {(p["size"], p["id"]): shoelace(p["vertices"]) for p in inst["pieces"]}
    placed: dict = {m["marker_id"]: [] for m in result["markers"]}
    for pl in result["placements"]:
        if pl["marker_id"] in placed and (pl["size"], pl["piece_id"]) in area_of:
            placed[pl["marker_id"]].append(pl)

    rows, fabric, area = [], 0.0, 0.0  # fabric: mm vải đã trải, area: mm² chi tiết trên mọi lớp
    products: Counter = Counter()
    fabric_of: dict[str, float] = defaultdict(float)
    for m in result["markers"]:
        pls, layers = placed[m["marker_id"]], sum(m["spreads"])
        length = max((v[0] for pl in pls for v in pl["vertices"]), default=0.0)
        size_area: dict[str, float] = defaultdict(float)
        for pl in pls:
            size_area[pl["size"]] += area_of[pl["size"], pl["piece_id"]]
        marker_area = sum(size_area.values())
        ratio = Counter(size for _, size in {(pl["set_id"], pl["size"]) for pl in pls})
        for s in ratio:
            products[s] += ratio[s] * layers
            fabric_of[s] += length * layers * size_area[s] / marker_area
        fabric += length * layers
        area += marker_area * layers
        rows.append({"marker_id": m["marker_id"], "ratio": {s: ratio[s] for s in sort_sizes(ratio)},
                     "sets": len({pl["set_id"] for pl in pls}), "spreads": m["spreads"], "layers": layers,
                     "length_m": length / 1000, "efficiency": 100 * marker_area / (length * W) if length > 0 else 0.0})
    total = sum(products.values())
    return {
        "num_markers": len(rows), "num_spreads": sum(len(r["spreads"]) for r in rows), "markers": rows,
        "efficiency": 100 * area / (fabric * W) if fabric > 0 else 0.0,
        "fabric_m": fabric / 1000, "avg_m_per_product": fabric / 1000 / total if total else 0.0,
        "m_per_product": {s: fabric_of[s] / 1000 / products[s] for s in sort_sizes(products) if products[s]},
        "waste_m": (fabric - area / W) / 1000, "time_min": minutes,
        "products": {s: products[s] for s in sort_sizes(products)},
        "area_m2": area / 1e6, "fabric_m2": fabric * W / 1e6,
    }
