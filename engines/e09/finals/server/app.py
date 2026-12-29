"""HTTP API (see API.md) + the static web app.   Run: python -m uvicorn server.app:app --port 8700   (or ./run.sh)"""

from __future__ import annotations
import logging, threading
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from .settings import ROOT, SETTINGS, Settings  # first: settings.py exports SOLVER_PROCS before the planner is imported
from . import proxy
from .assistant import router as assistant_router
from .http_utils import BodyLimitMiddleware, WebFiles, request_log_middleware, validation_error_handler
from .db import SchemaTooNew
from .jobs import JOBS, JobService
from .routes import router
from .workspace import WorkspaceMiddleware
from .samples import Samples

DESCRIPTION = """Giác sơ đồ và lập kế hoạch cắt. Mọi lượt tối ưu chạy lần lượt (mỗi lượt dùng cả máy); các lượt khác xếp hàng và thấy vị trí của mình.
Lỗi dữ liệu trả về mã 400 với `detail` bằng tiếng Việt; mã không tồn tại trả 404; hàng đợi đầy trả 429."""


class CutplanState:
    """What the routes share. The job service (SQLite file, worker threads) is created on first use, not at import."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.samples = Samples(ROOT / "data")
        self._service: JobService | None = None
        self._lock = threading.Lock()

    def service(self) -> JobService:
        with self._lock:
            if self._service is None:
                self._service = JobService(self.settings)
                JOBS.service = self._service
            return self._service

    def close(self):
        with self._lock:
            if self._service is not None:
                self._service.close()
                JOBS.service = None
                self._service = None


def create_app(settings: Settings = SETTINGS) -> FastAPI:
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    state = CutplanState(settings)
    proxy.configure(settings.trusted_proxies)

    @asynccontextmanager
    async def lifespan(app):
        try:
            state.service()  # open the database, report jobs a previous run left unfinished
        except SchemaTooNew as e:
            logging.getLogger("cutplan").critical("%s", e)
            raise
        yield
        state.close()  # stop the running job (its best result is saved) and kill engine processes

    app = FastAPI(
        title="Cutting Plan API",
        version=settings.version,
        description=DESCRIPTION,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.cutplan = state
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_middleware(
        GZipMiddleware, minimum_size=1000, compresslevel=5
    )  # level 9 costs far more time on a polled job state for a few percent
    app.middleware("http")(request_log_middleware)
    app.add_middleware(WorkspaceMiddleware, state=state, new_per_hour=settings.new_workspaces_per_hour)
    app.add_middleware(BodyLimitMiddleware, limit=settings.max_body_bytes)
    app.include_router(router)
    app.include_router(
        assistant_router
    )  # /api/assistant/*: settings from a sentence, questions about the result (basic mode works without a key)
    if (ROOT / "web/dist").exists():
        app.mount("/", WebFiles(directory=ROOT / "web/dist", html=True), name="web")
    return app


app = create_app()
