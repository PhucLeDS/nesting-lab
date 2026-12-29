"""Turning nested markers into a Plan (the JSON the web app shows): layers per spread, the eight exam metrics, validation."""

from __future__ import annotations
import math
from .core import Order
from .planner import DEFAULT_LAYERS
from .sizes import sort_sizes
from .validate import validate

# (counts, layers, placements) of one marker
MarkerSpec = tuple[dict, int, list]

PLAN_TITLES = {
    "fabric": ("Tiết kiệm vải nhất", "Tổng lượng vải ít nhất tìm được."),
    "markers": ("Ít sơ đồ nhất", "Ưu tiên ít sơ đồ khác nhau, dễ tổ chức cắt hơn."),
    "spreads": ("Ít bàn trải nhất", "Ưu tiên ít lần trải vải."),
    "alt": ("Phương án thay thế", "Tổ hợp sơ đồ khác, lượng vải gần với phương án tốt nhất."),
    "layout": (
        "Cách xếp khác",
        'Cùng tỷ lệ cỡ và số lớp như phương án "{base}", nhưng {n} sơ đồ ({mixes}) xếp chi tiết theo cách khác. {cost}',
    ),
    "thin": (
        "Chồng vải thấp hơn",
        "Cùng các sơ đồ và lượng vải như phương án tốt nhất, nhưng mỗi bàn trải tối đa {cap} lớp thay vì {before}; đổi lại phải trải {spreads} bàn thay vì {spreads_before}.",
    ),
}


def split_layers(y: int, cap: int) -> list[int]:
    """Fewest spreads, as even as possible: 195 layers with cap 100 -> [98, 97]."""
    k = math.ceil(y / cap)
    return [y // k + (1 if i < y % k else 0) for i in range(k)]


def mix_text(n, sizes) -> str:
    """(2, 0, 1, 1) with sizes (S, M, L, XL) -> "2S + 1L + 1XL". A name that is not up to four capital letters gets an "x" so it stays readable:
    sizes (41, 42) -> "2x41 + 1x42", "Free size" -> "3xFree size", 2XL -> "1x2XL"."""
    return " + ".join(
        f"{v}{s}" if s.isalpha() and s.isupper() and len(s) <= 4 else f"{v}x{s}" for v, s in zip(n, sizes) if v
    )


def marker_length(placements: list) -> float:
    return max(x for q in placements for x, _ in q["vertices"])


def _marker_json(
    marker_id: int, order: Order, counts: dict, layers: int, placements: list, layer_cap: int, sizes: list
) -> dict:
    kit = sum(order.kit_area[s] * counts.get(s, 0) for s in order.sizes)
    length = marker_length(placements)
    return {
        "marker_id": marker_id,
        "counts": {s: int(counts.get(s, 0)) for s in sizes},
        "spreads": split_layers(layers, layer_cap),
        "layers": layers,
        "length_mm": length,
        "efficiency": 100 * kit / (length * order.W),
        "placements": [{**q, "marker_id": marker_id} for q in placements],
    }


def build_plan(
    order: Order,
    req: dict,
    limits: dict,
    mode: str,
    piece_rot: list,
    specs: list[MarkerSpec],
    *,
    plan_id: str,
    name: str,
    description: str,
    recommended: bool,
    whole_order: bool,
    minutes: float,
    layer_cap: int | None = None,
) -> dict:
    """`whole_order`: the plan must produce exactly the ordered quantities (kind=plan); otherwise it is validated against what its markers make.
    `layer_cap`: layers per spread of this plan, when lower than the limit."""
    W = order.W
    cap = layer_cap or limits["max_layers"] or DEFAULT_LAYERS
    sizes = sort_sizes(
        set(req["input"]["order"]) | {s for counts, _, _ in specs for s in counts}
    )  # every size of the order, also the ones with no sets in a marker
    markers = [_marker_json(i + 1, order, counts, y, pl, cap, sizes) for i, (counts, y, pl) in enumerate(specs)]
    fabric = sum(m["length_mm"] * m["layers"] for m in markers)
    used_area = sum(sum(order.kit_area[s] * m["counts"][s] for s in order.sizes) * m["layers"] for m in markers)
    produced = {s: sum(m["layers"] * m["counts"][s] for m in markers) for s in order.sizes}
    fabric_by_size = {s: 0.0 for s in order.sizes}
    for m in markers:
        kit = {s: order.kit_area[s] * m["counts"][s] for s in order.sizes}
        total = sum(kit.values())
        for s in order.sizes:
            fabric_by_size[s] += m["length_mm"] * m["layers"] * kit[s] / total
    n_products = sum(produced.values())
    auto = {
        "max_layers": max(max(m["spreads"]) for m in markers),
        "max_sets": max(sum(m["counts"].values()) for m in markers),
        "max_length": math.ceil(max(m["length_mm"] for m in markers) / 10) * 10,
    }
    result = {
        "markers": [{"marker_id": m["marker_id"], "spreads": m["spreads"]} for m in markers],
        "placements": [q for m in markers for q in m["placements"]],
    }
    checked_input = req["input"] if whole_order else {**req["input"], "order": produced}
    return {
        "id": plan_id,
        "name": name,
        "description": description,
        "recommended": recommended,
        "markers": markers,
        "metrics": {
            "n_markers": len(markers),
            "n_spreads": sum(len(m["spreads"]) for m in markers),
            "total_fabric_m": fabric / 1000,
            "efficiency": 100 * used_area / (fabric * W),
            "consumption_avg_m": fabric / 1000 / n_products,
            "consumption_by_size": {s: fabric_by_size[s] / 1000 / produced[s] for s in order.sizes if produced[s]},
            "waste_m": (fabric - used_area / W) / 1000,
            "time_min": minutes,
        },
        "suggested": {k: limits[k] or auto[k] for k in auto},
        "suggested_source": {k: "user" if limits[k] else "auto" for k in auto},
        "validation": validate(checked_input, result, mode, limits, piece_rot),
    }
