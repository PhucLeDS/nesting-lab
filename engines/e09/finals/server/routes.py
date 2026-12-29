"""HTTP endpoints. Thin: validate, call the job service, shape the answer."""

from __future__ import annotations
import math
from typing import Any
from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from .http_utils import client_key
from .job import Job
from .jobs import BudgetError, NotSaved, QueueFull
from .schemas import (
    Health,
    JobCreated,
    JobRequest,
    JobState,
    JobSummary,
    PlanPatch,
    PlanVersionRequest,
    Rename,
    ValidateRequest,
)
from .workspace import set_cookie_header
from .validate import validate

router = APIRouter(prefix="/api")
NOT_FOUND = "Không tìm thấy lượt tính (mã sai, hoặc đã bị xóa khỏi lịch sử)."
STATE_DOC = {200: {"model": JobState}}


def _service(request: Request):
    return request.app.state.cutplan.service()


def _workspace(request: Request) -> int | None:
    """The caller's workspace id; None when the browser has no (known) cookie yet. Such a caller owns nothing."""
    return getattr(request.state, "workspace_id", None)


def _ws(request: Request) -> int:
    """Workspace id for lookups: -1 matches nothing, so a caller without a workspace gets 404 like for any id that is not theirs."""
    workspace = _workspace(request)
    return -1 if workspace is None else workspace


def _job_or_404(request: Request, job_id: str):
    job = _service(request).get(job_id, _workspace(request))
    if job is None:
        raise HTTPException(404, NOT_FOUND)
    return job


def _order_id(order_id: int) -> int:
    """SQLite ids are 64-bit: anything outside is an order that cannot exist (404, not an overflow error)."""
    if not 0 < order_id < 2**63:
        raise HTTPException(404, NO_ORDER)
    return order_id


def _page(response: Response, total: int):
    response.headers["X-Total-Count"] = str(total)


# ---------------------------------------------------------------- samples
@router.get("/samples", tags=["Dữ liệu mẫu"], summary="Danh sách bộ dữ liệu mẫu")
def samples(request: Request) -> list[dict[str, Any]]:
    return request.app.state.cutplan.samples.listing()


@router.get(
    "/samples/{name}",
    tags=["Dữ liệu mẫu"],
    summary="Một bộ dữ liệu mẫu (đúng định dạng file đề thi)",
    responses={404: {"description": "Không có bộ dữ liệu này"}},
)
def sample(name: str, request: Request) -> dict[str, Any]:
    data = request.app.state.cutplan.samples.get(name)
    if data is None:
        raise HTTPException(404, "Không có bộ dữ liệu này")
    return data


# ---------------------------------------------------------------- validation
@router.post(
    "/validate",
    tags=["Kiểm tra"],
    summary="Kiểm tra độc lập một file kết quả với đầu vào",
    description="Chạy bộ kiểm tra riêng, không dùng thuật toán giác: đủ số lượng từng cỡ, đủ chi tiết mỗi bộ, không chồng, nằm trong khổ vải, đúng chiều hướng.",
)
def check(body: ValidateRequest) -> dict[str, Any]:
    out = validate(body.input, body.result, body.mode, body.limits, body.piece_rot)
    for key in ("max_overlap_mm", "max_outside_mm"):
        if not math.isfinite(out[key]):
            out[key] = 1e9  # JSON has no infinity
    return out


# ---------------------------------------------------------------- jobs
@router.post(
    "/jobs",
    tags=["Lượt tính"],
    summary="Bắt đầu một lượt tính (xếp hàng nếu máy đang bận)",
    response_model=JobCreated,
    description="Trình duyệt chưa có phiên làm việc sẽ nhận cookie `cp_workspace` (HttpOnly) ở phản hồi này; các lượt hỏi sau đó dùng cookie đó.",
    responses={
        400: {"description": "Dữ liệu không hợp lệ (thông báo tiếng Việt)"},
        413: {"description": "Dữ liệu quá lớn"},
        429: {"description": "Hàng đợi đầy, quá số lượt cho phép hoặc bấm quá nhanh"},
    },
)
def create_job(body: JobRequest, request: Request) -> dict[str, str]:
    workspace = _workspace(request)
    if workspace is None:
        raise HTTPException(503, "Không tạo được phiên làm việc.")
    try:
        job = _service(request).submit(body, client_key(request), workspace)
    except (ValueError, BudgetError) as e:
        raise HTTPException(400, f"Dữ liệu không hợp lệ: {e}")
    except QueueFull as e:
        raise HTTPException(429, str(e))
    return {"job_id": job.id}


@router.get(
    "/jobs",
    tags=["Lượt tính"],
    summary="Lịch sử lượt tính của bạn, mới nhất trước (không kèm hình học)",
    response_model=list[JobSummary],
    description="Chỉ thấy lượt tính của chính trình duyệt này. Tổng số có trong header `X-Total-Count`.",
)
def my_jobs(
    request: Request,
    response: Response,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    order_id: int | None = Query(None, ge=1, lt=2**63),
    kind: str | None = Query(None, pattern="^(plan|marker|renest|table_curve)$"),
) -> list[dict]:
    workspace = _workspace(request)
    rows, total = _service(request).store.list_jobs(workspace, limit, offset, order_id, kind) if workspace else ([], 0)
    _page(response, total)
    return rows


@router.get(
    "/jobs/{job_id}",
    tags=["Lượt tính"],
    summary="Trạng thái và kết quả một lượt tính (hỏi lại mỗi ~1 giây)",
    responses={**STATE_DOC, 404: {"description": NOT_FOUND}},
)
def job_state(
    job_id: str,
    request: Request,
    bg: bool = Query(False, description="1 when the page is in a background tab (its timers are slow)"),
) -> JSONResponse:
    job = _job_or_404(request, job_id)
    if isinstance(job, Job):
        job.touch(bg)
    return JSONResponse(job.state())


@router.post(
    "/jobs/{job_id}/stop",
    tags=["Lượt tính"],
    summary="Dừng: hủy ngay nếu đang chờ; nếu đang chạy thì giữ kết quả tốt nhất",
    responses={**STATE_DOC, 404: {"description": NOT_FOUND}},
)
def stop_job(job_id: str, request: Request) -> JSONResponse:
    return JSONResponse(_service(request).stop(_job_or_404(request, job_id)))


@router.patch(
    "/jobs/{job_id}", tags=["Lượt tính"], summary="Đổi tên lượt tính", responses={404: {"description": NOT_FOUND}}
)
def rename_job(job_id: str, body: Rename, request: Request) -> dict:
    _job_or_404(request, job_id)
    if not _service(request).store.rename_job(_ws(request), job_id, body.name):
        raise HTTPException(409, "Lượt tính này chưa được lưu nên chưa đổi tên được.")
    return {"job_id": job_id, "name": body.name}


@router.delete(
    "/jobs/{job_id}",
    tags=["Lượt tính"],
    status_code=204,
    summary="Xóa một lượt tính đã xong khỏi lịch sử",
    responses={
        404: {"description": NOT_FOUND},
        409: {"description": "Lượt tính đang chạy hoặc đang chờ: hãy dừng trước"},
    },
)
def delete_job(job_id: str, request: Request) -> Response:
    done = _service(request).delete_job(_ws(request), job_id)
    if done is None:
        raise HTTPException(404, NOT_FOUND)
    if done is False:
        raise HTTPException(409, "Lượt tính đang chạy hoặc đang chờ. Hãy dừng trước khi xóa.")
    return Response(status_code=204)


@router.get(
    "/jobs/{job_id}/export",
    tags=["Lượt tính"],
    summary="File kết quả của một phương án, đúng định dạng nộp (mục 3.2 đề thi)",
    responses={404: {"description": "Không có lượt tính hoặc phương án này"}},
)
def export_plan(
    job_id: str,
    request: Request,
    plan: str | None = Query(None, description="Mã phương án (P1, M1, R1, V1...). Mặc định: phương án đề xuất"),
) -> JSONResponse:
    _job_or_404(request, job_id)
    chosen = _service(request).plan(_ws(request), job_id, plan)
    if chosen is None:
        raise HTTPException(404, "Lượt tính này chưa có phương án nào" if not plan else f"Không có phương án {plan}")
    result = {
        "markers": [{"marker_id": m["marker_id"], "spreads": m["spreads"]} for m in chosen["markers"]],
        "placements": [
            {k: q[k] for k in ("marker_id", "set_id", "size", "piece_id", "vertices")}
            for m in chosen["markers"]
            for q in m["placements"]
        ],
    }
    return JSONResponse(
        result, headers={"Content-Disposition": f'attachment; filename="cutting-plan-{job_id}-{chosen["id"]}.json"'}
    )


# ---------------------------------------------------------------- saved plans: versions, notes, sharing
PLAN_404 = {404: {"description": "Không có lượt tính hoặc phương án này (hoặc không phải của bạn)"}}
NO_PLAN = "Không có phương án này"


@router.get(
    "/jobs/{job_id}/plans",
    tags=["Phương án đã lưu"],
    summary="Các phương án của một lượt tính, kể cả bản chỉnh tay (không kèm hình học)",
    responses=PLAN_404,
)
def job_plans(job_id: str, request: Request) -> list[dict]:
    plans = _service(request).store.plans_of_job(_ws(request), job_id)
    if plans is None:
        raise HTTPException(404, NOT_FOUND)
    return plans


@router.get(
    "/jobs/{job_id}/plans/{code}",
    tags=["Phương án đã lưu"],
    summary="Một phương án đầy đủ (hình học, chỉ tiêu, ghi chú)",
    responses=PLAN_404,
)
def one_plan(job_id: str, code: str, request: Request) -> dict:
    plan = _service(request).store.plan(_ws(request), job_id, code)
    if plan is None:
        raise HTTPException(404, NO_PLAN)
    return plan


@router.post(
    "/jobs/{job_id}/plans/{code}/versions",
    tags=["Phương án đã lưu"],
    status_code=201,
    summary="Lưu bản chỉnh tay thành phiên bản mới của phương án",
    description="Chỉ gửi vị trí các chi tiết của những sơ đồ đã sửa. Máy chủ tự kiểm tra độc lập và tính lại chiều dài, hiệu suất, định mức; không tin số liệu từ trình duyệt. Bản chưa hợp lệ vẫn được lưu, với `validation.ok = false`.",
    responses={
        **PLAN_404,
        400: {"description": "Dữ liệu sai"},
        409: {"description": "Lượt tính chưa xong hoặc chưa được lưu"},
        429: {"description": "Dữ liệu đã lưu vượt hạn mức"},
    },
)
def save_version(job_id: str, code: str, body: PlanVersionRequest, request: Request) -> dict:
    try:
        plan = _service(request).save_version(_ws(request), job_id, code, body)
    except NotSaved:
        raise HTTPException(409, "Lượt tính này chưa được lưu vào cơ sở dữ liệu nên chưa lưu phiên bản được.")
    except QueueFull as e:
        raise HTTPException(429, str(e))
    except (ValueError, KeyError) as e:
        raise HTTPException(400, f"Dữ liệu không hợp lệ: {e}")
    if plan is None:
        raise HTTPException(404, NOT_FOUND)
    return plan


@router.patch(
    "/jobs/{job_id}/plans/{code}",
    tags=["Phương án đã lưu"],
    summary="Đổi tên hoặc ghi chú một phương án",
    responses=PLAN_404,
)
def patch_plan(job_id: str, code: str, body: PlanPatch, request: Request) -> dict:
    plan = _service(request).store.update_plan(_ws(request), job_id, code, body.name, body.note)
    if plan is None:
        raise HTTPException(404, NO_PLAN)
    return plan


@router.delete(
    "/jobs/{job_id}/plans/{code}",
    tags=["Phương án đã lưu"],
    status_code=204,
    summary="Xóa một bản chỉnh tay",
    responses={
        **PLAN_404,
        409: {"description": "Phương án do thuật toán tạo không xóa riêng được; hãy xóa cả lượt tính"},
    },
)
def delete_plan(job_id: str, code: str, request: Request) -> Response:
    done = _service(request).store.delete_plan(_ws(request), job_id, code)
    if done is None:
        raise HTTPException(404, NO_PLAN)
    if done is False:
        raise HTTPException(409, "Phương án do thuật toán tạo không xóa riêng được; hãy xóa cả lượt tính.")
    return Response(status_code=204)


@router.post(
    "/jobs/{job_id}/plans/{code}/share",
    tags=["Phương án đã lưu"],
    status_code=201,
    summary="Tạo đường dẫn chỉ-xem cho một phương án",
    description="Trả về `token` một lần duy nhất; ai có đường dẫn đều xem được phương án này (không xem được gì khác). Tạo lại sẽ thay đường dẫn cũ.",
    responses=PLAN_404,
)
def share_plan(job_id: str, code: str, request: Request) -> dict:
    shared = _service(request).share(_ws(request), job_id, code)
    if shared is None:
        raise HTTPException(404, NO_PLAN)
    return shared


@router.delete(
    "/jobs/{job_id}/plans/{code}/share",
    tags=["Phương án đã lưu"],
    status_code=204,
    summary="Thu hồi đường dẫn chỉ-xem",
    responses=PLAN_404,
)
def unshare_plan(job_id: str, code: str, request: Request) -> Response:
    if _service(request).store.set_share(_ws(request), job_id, code, None) is None:
        raise HTTPException(404, NO_PLAN)
    return Response(status_code=204)


@router.get(
    "/shared/{token}",
    tags=["Phương án đã lưu"],
    summary="Xem một phương án qua đường dẫn chỉ-xem (không cần phiên làm việc)",
    responses={404: {"description": "Đường dẫn sai hoặc đã thu hồi"}},
)
def shared_plan(token: str, request: Request) -> dict:
    found = _service(request).store.shared_plan(token)
    if found is None:
        raise HTTPException(404, "Đường dẫn không đúng hoặc đã bị thu hồi.")
    return found


# ---------------------------------------------------------------- orders
ORDER_404 = {404: {"description": "Không có đơn hàng này (hoặc không phải của bạn)"}}
NO_ORDER = "Không có đơn hàng này"


@router.get(
    "/orders",
    tags=["Đơn hàng"],
    summary="Các đơn hàng bạn đã tính, dùng gần nhất trước",
    description="Cùng một bộ dữ liệu vào là cùng một đơn hàng; mỗi lần bấm tính vẫn là một lượt tính mới (kết quả không bao giờ được lấy lại từ lịch sử). Tổng số trong `X-Total-Count`.",
)
def my_orders(
    request: Request, response: Response, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)
) -> list[dict]:
    workspace = _workspace(request)
    rows, total = _service(request).store.list_orders(workspace, limit, offset) if workspace else ([], 0)
    _page(response, total)
    return rows


@router.get(
    "/orders/{order_id}", tags=["Đơn hàng"], summary="Một đơn hàng và các lượt tính của nó", responses=ORDER_404
)
def one_order(order_id: int, request: Request) -> dict:
    order_id = _order_id(order_id)
    order = _service(request).store.get_order(_ws(request), order_id)
    if order is None:
        raise HTTPException(404, NO_ORDER)
    return order


@router.get(
    "/orders/{order_id}/input",
    tags=["Đơn hàng"],
    summary="Dữ liệu đầu vào của đơn hàng (để nạp lại vào ứng dụng)",
    responses=ORDER_404,
)
def order_input(order_id: int, request: Request) -> JSONResponse:
    order_id = _order_id(order_id)
    data = _service(request).store.order_input(_ws(request), order_id)
    if data is None:
        raise HTTPException(404, NO_ORDER)
    return JSONResponse(data)


@router.get(
    "/orders/{order_id}/compare",
    tags=["Đơn hàng"],
    summary="So sánh các phương án của một đơn hàng qua nhiều lượt tính",
    description="Mỗi lượt tính góp phương án đề xuất của nó, cộng các bản chỉnh tay; xếp theo hợp lệ trước rồi tổng vải ít nhất. `all=true` thêm mọi phương án. Không kèm hình học.",
    responses=ORDER_404,
)
def compare_order(order_id: int, request: Request, limit: int = Query(30, ge=1, le=200), all: bool = False) -> dict:
    order_id = _order_id(order_id)
    found = _service(request).store.compare(_ws(request), order_id, limit, all)
    if found is None:
        raise HTTPException(404, NO_ORDER)
    return found


@router.patch("/orders/{order_id}", tags=["Đơn hàng"], summary="Đổi tên đơn hàng", responses=ORDER_404)
def rename_order(order_id: int, body: Rename, request: Request) -> dict:
    order_id = _order_id(order_id)
    if not _service(request).store.rename_order(_ws(request), order_id, body.name):
        raise HTTPException(404, NO_ORDER)
    return {"order_id": order_id, "name": body.name}


@router.delete(
    "/orders/{order_id}",
    tags=["Đơn hàng"],
    status_code=204,
    summary="Xóa đơn hàng cùng mọi lượt tính của nó",
    responses={**ORDER_404, 409: {"description": "Có lượt tính đang chạy hoặc đang chờ"}},
)
def delete_order(order_id: int, request: Request) -> Response:
    order_id = _order_id(order_id)
    done = _service(request).delete_order(_ws(request), order_id)
    if done is None:
        raise HTTPException(404, NO_ORDER)
    if done is False:
        raise HTTPException(409, "Đơn hàng có lượt tính đang chạy hoặc đang chờ. Hãy dừng trước.")
    return Response(status_code=204)


# ---------------------------------------------------------------- my data
@router.get(
    "/me", tags=["Dữ liệu của tôi"], summary="Phiên làm việc ẩn danh của trình duyệt này: đang lưu gì, giữ bao lâu"
)
def me(request: Request) -> dict:
    service = _service(request)
    s = service.settings
    workspace = _workspace(request)
    return {
        "has_workspace": workspace is not None,
        "stored": service.store.usage(workspace) if workspace else {"orders": 0, "jobs": 0, "plans": 0, "bytes": 0},
        "saving": service.store.saving,
        "limits": {
            "retention_days": s.retention_days,
            "max_jobs": s.max_jobs_per_workspace,
            "max_bytes": s.max_workspace_bytes,
            "max_active_jobs": s.max_per_workspace,
        },
        "note": "Không lưu tên, email hay địa chỉ. Phiên làm việc chỉ là một mã ngẫu nhiên trong cookie của trình duyệt.",
    }


@router.delete(
    "/me",
    tags=["Dữ liệu của tôi"],
    summary="Xóa toàn bộ dữ liệu của tôi",
    description="Dừng các lượt tính đang chạy, xóa đơn hàng, lượt tính, phương án, bản chỉnh tay và đường dẫn chia sẻ, rồi xóa cookie.",
)
def delete_me(request: Request, response: Response) -> dict:
    workspace = _workspace(request)
    if workspace is None:
        return {"deleted": {"orders": 0, "jobs": 0, "plans": 0, "bytes": 0}}
    removed = _service(request).delete_workspace(workspace)
    key, value = set_cookie_header("", request.url.scheme == "https", max_age=0)
    response.headers.append(key.decode(), value.decode())
    return {"deleted": removed}


# ---------------------------------------------------------------- operations
@router.get(
    "/health", tags=["Vận hành"], summary="Tình trạng máy chủ (dùng cho giám sát / Docker)", response_model=Health
)
def health(request: Request) -> dict:
    return _service(request).health()
