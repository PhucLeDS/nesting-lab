"""Đọc dữ liệu đầu vào (mục 3.1 của đề) và ghi file kết quả (mục 3.2)."""
from __future__ import annotations

import json
from operator import index
from pathlib import Path
from reprlib import repr as brief  # repr thường văng RecursionError khi giá trị trong file hỏng là danh sách lồng quá sâu
from typing import TypedDict

import shapely
from shapely.geometry import Polygon

if __package__:
    from .metrics import is_num, is_points, shoelace
else:
    from metrics import is_num, is_points, shoelace

# Mục 6 "Độ chính xác": lệch đúng 0,01 mm vẫn được chấp nhận, nên chừa thêm 1e-9 cho nhiễu của phép tính số thực.
TOL = 0.01 + 1e-9  # mm
PIECE_FIELDS = ("id", "size", "quantity", "vertices")


class Piece(TypedDict):
    id: str
    size: str
    quantity: int
    vertices: list[list[float]]


class Instance(TypedDict):
    """Cùng dạng với JSON của đề nên dùng thẳng được cho check() và compute_metrics()."""
    W: float
    order: dict[str, int]
    pieces: list[Piece]


class InputError(ValueError):
    """Dữ liệu đầu vào sai. `errors` gom mọi lỗi tìm thấy để người dùng sửa một lượt.

    `wide`: [{size, piece_id, height_mm}] khi lỗi duy nhất của file là có chi tiết cao hơn khổ vải."""

    def __init__(self, errors: list[str], wide: list[dict] | None = None):
        super().__init__("\n".join(errors))
        self.errors = errors
        self.wide = wide or []


def show(v) -> str:
    """Tên cỡ, tên chi tiết để ghép vào câu báo lỗi, kể cả khi file hỏng và nó không phải chuỗi."""
    return v if isinstance(v, str) else brief(v)


def _whole(v) -> int | None:
    """Số nguyên, nhận cả 60.0 vì nhiều công cụ xuất JSON ghi số nguyên kiểu đó. None nếu không phải."""
    return int(v) if is_num(v) and v == int(v) else None


def _shape_error(v) -> str | None:
    if not is_points(v):
        return "vertices phải là danh sách đỉnh [x, y] với x, y là số hữu hạn"
    if len({tuple(q) for q in v}) < 3:
        return "đa giác phải có ít nhất 3 đỉnh khác nhau"
    # Đường viền cắt chéo thì công thức dây giày lệch với diện tích thật. Chỉ tự chạm (khía bấm, khe cắt)
    # thì hai số bằng nhau: hình vẫn rõ ràng nên không từ chối cả mã hàng vì nó. Tọa độ làm tròn khiến hai mép
    # khe dài so le và lệch diện tích theo chiều dài khe, nên ngưỡng tính bằng sai số tọa độ nhân chu vi.
    outline = Polygon(v)
    area, eps = shoelace(v), TOL * outline.length
    if abs(shapely.make_valid(outline, method="structure", keep_collapsed=False).area - area) > eps:
        return "đường viền tự cắt"
    if area <= eps:
        return "diện tích bằng 0"
    return None


def parse_json(data: bytes | str):
    """Đọc JSON, bỏ BOM ở cả hai kiểu (json.loads chỉ tự bỏ khi nhận bytes). Hỏng kiểu gì cũng ném InputError."""
    try:
        return json.loads(data.removeprefix("\ufeff") if isinstance(data, str) else data)
    except (ValueError, RecursionError) as e:
        where = f", sai ở dòng {e.lineno} cột {e.colno}" if isinstance(e, json.JSONDecodeError) else ""
        raise InputError([f"file không phải JSON hợp lệ{where}"]) from None


def parse_input(data: dict | bytes | str) -> Instance:
    """Kiểm tra và chuẩn hóa dữ liệu đầu vào, nhận nội dung file hoặc dict đã đọc. Sai thì ném InputError.

    Chỉ giữ các cỡ có số lượng đặt lớn hơn 0; chi tiết của cỡ khác bị bỏ qua, không kiểm tra.
    Đỉnh giữ nguyên số lượng, thứ tự và chiều quay, kể cả khi đỉnh cuối lặp lại đỉnh đầu.
    """
    if isinstance(data, (bytes, str)):
        data = parse_json(data)
    if not isinstance(data, dict):
        raise InputError(["dữ liệu phải là một đối tượng JSON gồm W, order và pieces"])
    missing = [k for k in ("W", "order", "pieces") if k not in data]
    if missing:
        raise InputError([f"thiếu trường {k}" for k in missing])

    errors: list[str] = []
    W, raw_order, raw_pieces = data["W"], data["order"], data["pieces"]
    W_ok = is_num(W) and W > 0
    if not W_ok:
        errors.append(f"W (khổ vải) phải là số dương hữu hạn, đang là {brief(W)}")
    order: dict[str, int] = {}
    wrong = set()  # cỡ có số lượng sai vẫn xem tiếp chi tiết, để mọi lỗi của file được báo trong một lần
    if not isinstance(raw_order, dict):
        errors.append('order phải có dạng {"S": số lượng, "M": số lượng, ...}')
    else:
        for size, v in raw_order.items():
            n = _whole(v)
            if n is None or n < 0:
                errors.append(f"order: số lượng đặt cỡ {size} phải là số nguyên không âm, đang là {brief(v)}")
                wrong.add(size)
            elif n > 0:
                order[size] = n
        if not order and not errors:
            errors.append("order: không có cỡ nào cần cắt")
    if not isinstance(raw_pieces, list):
        raise InputError(errors + ["pieces phải là danh sách chi tiết"])

    pieces: list[Piece] = []
    seen: set = set()
    wide: list[dict] = []
    for k, p in enumerate(raw_pieces, 1):
        if not isinstance(p, dict):
            errors.append(f"chi tiết thứ {k}: phải là một đối tượng JSON")
            continue
        size, pid = p.get("size"), p.get("id")
        if isinstance(size, str) and size not in order and size not in wrong and isinstance(raw_order, dict):
            continue
        tag = f"chi tiết thứ {k}" + (f" ({show(size)}/{show(pid)})" if size and pid else "")
        missing = [f for f in PIECE_FIELDS if f not in p]
        if missing:
            errors.append(f"{tag}: thiếu trường {', '.join(missing)}")
            continue
        if not isinstance(size, str) or not isinstance(pid, str) or not pid:
            errors.append(f"{tag}: size và id phải là chuỗi, id không được rỗng")
            continue
        if (size, pid) in seen:
            errors.append(f"{tag}: trùng cả cỡ và tên với một chi tiết phía trước")
        seen.add((size, pid))
        q = _whole(p["quantity"])
        if q is None or q < 1:
            errors.append(f"{tag}: quantity phải là số nguyên dương, đang là {brief(p['quantity'])}")
        v = p["vertices"]
        bad = _shape_error(v)
        if bad:
            errors.append(f"{tag}: {bad}")
            continue
        height = max(y for _, y in v) - min(y for _, y in v)
        if W_ok and height > W + TOL:
            errors.append(f"{tag}: cao {height:.2f} mm, lớn hơn khổ vải {W} mm nên không đặt được "
                          "(chi tiết chỉ được giữ nguyên hoặc xoay 180°)")
            wide.append({"size": size, "piece_id": pid, "height_mm": height})
        pieces.append({"id": pid, "size": size, "quantity": q or 0, "vertices": [[float(x), float(y)] for x, y in v]})
    have = {p.get("size") for p in raw_pieces if isinstance(p, dict) and isinstance(p.get("size"), str)}
    errors += [f"cỡ {s} có đơn hàng nhưng không có chi tiết nào trong pieces" for s in order if s not in have]
    if errors:
        raise InputError(errors, wide if len(wide) == len(errors) else None)
    return {"W": W, "order": order, "pieces": pieces}


def read_input(path) -> Instance:
    return parse_input(Path(path).read_bytes())


def dump_result(result: dict) -> str:
    """Nội dung file kết quả, mỗi sơ đồ và mỗi chi tiết một dòng như ví dụ trong đề.

    Chỉ ghi các trường đề yêu cầu, nên `result` có thể mang thêm dữ liệu riêng của phần mềm.
    Tọa độ ghi đủ chữ số để đọc lại ra đúng số thực ban đầu: làm tròn 3 số lẻ đã đủ khiến hai chi tiết
    áp sát chồng lên nhau tới 0,001 mm. Số lớp lẻ hoặc tọa độ NaN thì ném lỗi, không ghi file sai.
    """
    markers = [{"marker_id": index(m["marker_id"]), "spreads": [index(x) for x in m["spreads"]]} for m in result["markers"]]
    placements = [{"marker_id": index(p["marker_id"]), "set_id": index(p["set_id"]), "size": p["size"], "piece_id": p["piece_id"],
                   # Cộng 0.0 để -0.0 thành 0.0.
                   "vertices": [[float(x) + 0.0, float(y) + 0.0] for x, y in p["vertices"]]} for p in result["placements"]]
    blocks = (",\n".join("  " + json.dumps(i, ensure_ascii=False, allow_nan=False) for i in items) for items in (markers, placements))
    return '{{"markers": [\n{}\n], "placements": [\n{}\n]}}\n'.format(*blocks)


def write_result(path, result: dict) -> None:
    Path(path).write_text(dump_result(result), encoding="utf-8", newline="\n")
