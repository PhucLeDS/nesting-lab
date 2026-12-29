"""Request and response models. Request errors are written for the person using the web app (Vietnamese)."""

from __future__ import annotations
import math
from typing import Annotated, Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from .sizemap import match, match_counts, names_of
from .sizes import SizeError, size_name, unify

SizeName = str  # any name (S, 2XL, 41, "Free size"); the request models give every size of one order one spelling, see sizes.py
Mode = Literal["one_way", "per_set", "free"]
JobKind = Literal["plan", "marker", "renest", "table_curve"]

# hard bounds, so a public endpoint cannot be asked for something absurd
MAX_PIECE_TYPES = 400  # entries in `pieces` (all sizes together)
MAX_VERTICES = 2000  # per piece
MAX_ORDER_PER_SIZE = 1_000_000
MAX_QUANTITY_PER_SET = 200  # copies of one piece inside one set
MAX_PLACEMENTS = 6000  # pieces on one marker (kind=renest)
MAX_CLOTH_MM = 20_000

Point = Annotated[list[float], Field(min_length=2, max_length=2)]


def _polygon_area(v: list[list[float]]) -> float:
    return abs(sum(v[i][0] * v[(i + 1) % len(v)][1] - v[(i + 1) % len(v)][0] * v[i][1] for i in range(len(v)))) / 2


def _check_vertices(v: list[list[float]]) -> list[list[float]]:
    if len(v) < 3:
        raise ValueError("cần ít nhất 3 đỉnh dạng [x, y]")
    if len(v) > MAX_VERTICES:
        raise ValueError(f"có quá nhiều đỉnh (tối đa {MAX_VERTICES})")
    if not all(math.isfinite(c) for p in v for c in p):
        raise ValueError("tọa độ phải là số hữu hạn")
    return v


def _size_text(v):
    """A size written as a JSON number (41, 41.5) is text from here on; the names themselves are matched to the order's later."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        try:
            return size_name(v)
        except SizeError as e:
            raise ValueError(str(e))
    return v


def _shaped(inp) -> bool:
    return (
        isinstance(inp, dict)
        and isinstance(inp.get("order"), dict)
        and isinstance(inp.get("pieces"), list)
        and all(isinstance(p, dict) and isinstance(p.get("size"), (str, int, float)) for p in inp["pieces"])
    )


def _unified(inp):
    """The input with one name per size (numbers become text; the pieces take the names of `order`). Input that is not shaped like an order
    is left as it is for the model to report."""
    if not _shaped(inp):
        return inp
    try:
        return unify(inp)
    except SizeError as e:
        raise ValueError(str(e))


class PieceIn(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str = Field(min_length=1, max_length=64)
    size: SizeName
    quantity: int = Field(ge=1, le=MAX_QUANTITY_PER_SET)
    vertices: list[Point]

    @field_validator("vertices")
    @classmethod
    def _vertices(cls, v):
        _check_vertices(v)
        if _polygon_area(v) < 1e-6:
            raise ValueError("hình dạng suy biến (diện tích 0)")
        return v


class InputIn(BaseModel):
    """The exam input file: {W, order, pieces}."""

    model_config = ConfigDict(extra="allow")
    W: float = Field(gt=0, le=MAX_CLOTH_MM, allow_inf_nan=False)
    order: dict[SizeName, int]
    pieces: list[PieceIn] = Field(min_length=1, max_length=MAX_PIECE_TYPES)

    @model_validator(mode="before")
    @classmethod
    def _one_name_per_size(cls, d):
        return _unified(d)

    @field_validator("order")
    @classmethod
    def _order(cls, o):
        if any(q < 0 or q > MAX_ORDER_PER_SIZE for q in o.values()):
            raise ValueError(f"số lượng mỗi cỡ phải từ 0 đến {MAX_ORDER_PER_SIZE}")
        if not any(q > 0 for q in o.values()):
            raise ValueError("không có sản phẩm nào để cắt")
        return o

    @model_validator(mode="after")
    def _every_ordered_size_has_pieces(self):
        have = {p.size for p in self.pieces}
        missing = [s for s, q in self.order.items() if q > 0 and s not in have]
        if missing:
            raise ValueError("cỡ " + ", ".join(missing) + " có trong đơn hàng nhưng không có rập")
        return self


class LimitsIn(BaseModel):
    """null (or missing) = the software proposes the value."""

    max_layers: Optional[int] = Field(None, gt=0, le=10_000)
    max_sets: Optional[int] = Field(None, gt=0, le=1_000)
    max_length: Optional[float] = Field(None, gt=0, le=1_000_000, allow_inf_nan=False)


class PieceRotIn(BaseModel):
    size: SizeName
    id: str = Field(max_length=64)
    angle: Literal[0, 180]
    _size = field_validator("size", mode="before")(lambda cls, v: _size_text(v))


class PlacementIn(BaseModel):
    model_config = ConfigDict(extra="allow")
    marker_id: int = 1
    set_id: int
    size: SizeName
    piece_id: str = Field(max_length=64)
    vertices: list[Point]
    rotation: Optional[int] = None
    _size = field_validator("size", mode="before")(lambda cls, v: _size_text(v))

    @field_validator("vertices")
    @classmethod
    def _vertices(cls, v):
        return _check_vertices(v)


class JobRequest(BaseModel):
    kind: JobKind
    input: InputIn
    name: str = Field("", max_length=160)
    mode: Mode = "free"
    piece_rot: list[PieceRotIn] = Field(default_factory=list, max_length=MAX_PIECE_TYPES)
    limits: LimitsIn = Field(default_factory=LimitsIn)
    time_budget_s: float = Field(180.0, allow_inf_nan=False)
    counts: Optional[dict[SizeName, int]] = None
    placements: Optional[list[PlacementIn]] = Field(None, max_length=MAX_PLACEMENTS)
    locked: Optional[list[int]] = Field(None, max_length=MAX_PLACEMENTS)
    parent_job_id: Optional[str] = Field(
        None,
        max_length=32,
        description="The job this one continues (for example the plan that was re-nested); must be one of yours",
    )
    lengths: Optional[list[float]] = Field(
        None,
        max_length=12,
        description="kind=table_curve: table lengths (mm) to compute; omitted = chosen automatically",
    )
    from_job_id: Optional[str] = Field(
        None, max_length=64, description="kind=table_curve: a finished job whose table length is the current one"
    )

    @model_validator(mode="before")
    @classmethod
    def _sizes_of_the_order(cls, d):
        """Every size name in the request (input, counts, piece_rot, placements) becomes the name the order uses; a size the input does not have is an error."""
        if not isinstance(d, dict):
            return d
        inp = _unified(d.get("input"))
        d = {**d, "input": inp}
        if not _shaped(inp):
            return d
        names = names_of(inp)
        try:
            if isinstance(d.get("counts"), dict):
                d["counts"] = match_counts(d["counts"], names)
            for key in ("piece_rot", "placements"):
                if isinstance(d.get(key), list):
                    d[key] = [
                        {**x, "size": match(x["size"], names)}
                        if isinstance(x, dict) and isinstance(x.get("size"), (str, int, float))
                        else x
                        for x in d[key]
                    ]
        except SizeError as e:
            raise ValueError(str(e))
        return d

    @field_validator("counts")
    @classmethod
    def _counts(cls, c):
        if c is not None and any(v < 0 or v > 1000 for v in c.values()):
            raise ValueError("số bộ mỗi cỡ phải từ 0 đến 1000")
        return c

    @model_validator(mode="after")
    def _kind_specific(self):
        if self.kind == "marker" and self.counts is not None and not any(v > 0 for v in self.counts.values()):
            raise ValueError(
                "số bộ của sơ đồ đang bằng 0 ở mọi cỡ. Hãy chọn ít nhất 1 bộ cho một cỡ, hoặc bỏ trống để phần mềm tự chọn"
            )
        if self.kind == "table_curve":
            if "time_budget_s" not in self.model_fields_set:
                self.time_budget_s = 150.0
            if any(not 0 < x <= 1_000_000 for x in self.lengths or []):
                raise ValueError("lengths phải là các chiều dài dương (mm)")
        if self.kind == "renest":
            if not self.placements:
                raise ValueError("sơ đồ trống, không có chi tiết để giác lại")
            if any(not 0 <= i < len(self.placements) for i in self.locked or []):
                raise ValueError("locked phải là danh sách chỉ số hợp lệ của placements")
        return self


class MarkerEdit(BaseModel):
    marker_id: int = Field(ge=1)
    placements: list[PlacementIn] = Field(min_length=1, max_length=MAX_PLACEMENTS)


class PlanVersionRequest(BaseModel):
    """A hand-edited version of a plan. Only geometry is accepted: lengths, efficiency and every metric are recomputed by the server."""

    markers: list[MarkerEdit] = Field(min_length=1, max_length=60)
    name: Optional[str] = Field(None, max_length=120)
    note: str = Field("", max_length=2000)

    @model_validator(mode="after")
    def _distinct_markers(self):
        ids = [m.marker_id for m in self.markers]
        if len(set(ids)) != len(ids):
            raise ValueError("mỗi sơ đồ chỉ được gửi một lần")
        return self


class PlanPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=120)
    note: Optional[str] = Field(None, max_length=2000)


class Rename(BaseModel):
    name: str = Field(min_length=1, max_length=160)


class ValidateRequest(BaseModel):
    """`input` and `result` are checked by the independent validator itself, which explains every problem in Vietnamese."""

    input: dict[str, Any]
    result: dict[str, Any]
    mode: Mode = "free"
    limits: Optional[dict[str, Any]] = None
    piece_rot: Optional[list[dict[str, Any]]] = None


# ---------------------------------------------------------------- responses (documentation of the JSON the web app reads)
class JobCreated(BaseModel):
    job_id: str


class JobState(BaseModel):
    """Everything the web app polls. `plans`, `preview`, `mixes` are described in API.md."""

    model_config = ConfigDict(extra="allow")
    job_id: str
    kind: JobKind
    status: Literal["queued", "running", "done", "error", "infeasible"]
    error: Optional[str] = None
    phase: str
    progress: float
    elapsed_s: float
    log: list[dict[str, Any]]
    trace: list[dict[str, Any]]
    plans: list[dict[str, Any]]
    ahead: int = Field(description="Jobs that run before this one (the running job counts); 0 unless status is queued")
    preview: Optional[dict[str, Any]] = None
    mixes: Optional[list[dict[str, Any]]] = None
    # optional additions (the web app may ignore them)
    outcome: Optional[Literal["completed", "stopped", "cancelled", "interrupted"]] = Field(
        None, description="How the job ended"
    )
    interrupted: bool = Field(
        False, description="The server restarted while this job ran; plans/preview hold the last saved best"
    )
    queue_position: Optional[int] = Field(None, description="1 = next to run; only while queued")
    queue_length: Optional[int] = None
    wait_estimate_s: Optional[int] = Field(None, description="Rough wait until this job starts, from the budgets ahead")
    time_budget_s: Optional[float] = None
    saved: bool = Field(
        True,
        description="False: the server could not write this job to disk (it still computes and answers while it runs)",
    )
    decisions: Optional[dict[str, Any]] = Field(
        None,
        description="kind=plan, finished jobs only: what the model predicted before each job and what came out, see API.md",
    )
    curve: Optional[dict[str, Any]] = Field(
        None, description="kind=table_curve: points, thresholds and recommendation, see API.md"
    )


class JobSummary(BaseModel):
    """One row of the history list (no geometry)."""

    job_id: str
    name: str
    kind: JobKind
    status: str
    outcome: Optional[str] = None
    settings: dict[str, Any]
    efficiency: Optional[float] = Field(None, description="% of cloth inside pieces, best plan")
    total_fabric_m: Optional[float] = None
    n_markers: Optional[int] = None
    elapsed_s: float
    created_at: float = Field(description="Unix time the job was submitted")
    finished_at: Optional[float] = None
    order_id: Optional[int] = None
    order_name: Optional[str] = None
    parent_job_id: Optional[str] = None


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    engine_present: bool
    cores: int
    queue_length: int
    running: bool
    max_queued: int
    stored_jobs: int
    saving: bool = Field(True, description="False: the database cannot be written; results are not saved")
    uptime_s: int


# ---------------------------------------------------------------- Vietnamese error text
_TYPE_TEXT = {
    "missing": "thiếu trường này",
    "int_parsing": "phải là số nguyên",
    "int_from_float": "phải là số nguyên",
    "float_parsing": "phải là một số",
    "string_type": "phải là chuỗi ký tự",
    "list_type": "phải là danh sách",
    "dict_type": "phải là đối tượng JSON",
    "model_type": "phải là đối tượng JSON",
    "greater_than": "phải lớn hơn {gt}",
    "greater_than_equal": "phải từ {ge} trở lên",
    "less_than_equal": "không được vượt quá {le}",
    "less_than": "phải nhỏ hơn {lt}",
    "too_short": "có quá ít phần tử (tối thiểu {min_length})",
    "too_long": "có quá nhiều phần tử (tối đa {max_length})",
    "string_too_long": "dài quá {max_length} ký tự",
    "string_too_short": "không được để trống",
    "finite_number": "phải là số hữu hạn",
    "bool_type": "phải là true hoặc false",
    "literal_error": "giá trị không hợp lệ (cho phép: {expected})",
    "enum": "giá trị không hợp lệ",
    "none_required": "phải để trống",
}


def vietnamese_errors(errors: list[dict], limit: int = 5) -> str:
    """Pydantic error list -> one short Vietnamese sentence, e.g. "input.W: phải lớn hơn 0; time_budget_s: ..."."""
    parts = []
    for e in errors[:limit]:
        where = ".".join(str(x) for x in e.get("loc", ()) if x != "body")
        if e["type"] == "value_error":
            text = str(e.get("ctx", {}).get("error", e["msg"])).removeprefix("Value error, ")
        elif e["type"] in _TYPE_TEXT:
            ctx = {k: (f"{v:g}" if isinstance(v, float) else v) for k, v in (e.get("ctx") or {}).items()}
            try:
                text = _TYPE_TEXT[e["type"]].format(**ctx)
            except (KeyError, IndexError):
                text = _TYPE_TEXT[e["type"]].split(" {")[0]
        else:
            text = e["msg"]
        if e["type"] == "literal_error":
            expected = (
                str((e.get("ctx") or {}).get("expected", ""))
                .replace("'", "")
                .replace('"', "")
                .replace(" or ", " hoặc ")
            )
            text = f"giá trị không hợp lệ (cho phép: {expected})"
        parts.append(f"{where}: {text}" if where else text)
    more = f" (và {len(errors) - limit} lỗi khác)" if len(errors) > limit else ""
    return "Dữ liệu không hợp lệ. " + "; ".join(parts) + more
