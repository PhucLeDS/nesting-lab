"""Small HTTP helpers: request body size limit, client key, Vietnamese validation errors, request log line."""

from __future__ import annotations
import hashlib, logging, time
from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from .proxy import client_address
from .schemas import vietnamese_errors

log = logging.getLogger("cutplan.http")


class WebFiles(StaticFiles):
    """The built web app. Files in assets/ carry a content hash in their name, so browsers may keep them forever; pages are always revalidated."""

    def file_response(self, full_path, *args, **kwargs):
        response = super().file_response(full_path, *args, **kwargs)
        path = str(full_path).replace("\\", "/")
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable"
            if "/dist/assets/" in path
            else "public, max-age=86400"
            if "/dist/images/" in path
            else "no-cache"
        )
        return response


class BodyLimitMiddleware:
    """Answers 413 when a request body is larger than `limit` bytes. A declared Content-Length is checked up front;
    a body sent in chunks (no length) is read and counted first, then handed on."""

    def __init__(self, app, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None:
            if declared.isdigit() and int(declared) > self.limit:
                return await self._too_large(scope, receive, send)
            return await self.app(scope, receive, send)
        messages, seen = [], 0
        while True:  # no Content-Length: count while reading
            msg = await receive()
            messages.append(msg)
            seen += len(msg.get("body", b""))
            if seen > self.limit:
                return await self._too_large(scope, receive, send)
            if msg["type"] != "http.request" or not msg.get("more_body"):
                break
        replay = iter(messages)

        async def replayed():
            # afterwards wait for the real disconnect: answering at once would spin forever in code that listens for it
            return next(replay, None) or await receive()

        await self.app(scope, replayed, send)

    async def _too_large(self, scope, receive, send):
        await JSONResponse(
            {"detail": f"Dữ liệu gửi lên quá lớn (tối đa {self.limit / 1048576:g} MB)."}, status_code=413
        )(scope, receive, send)


def client_key(request: Request) -> str:
    """Anonymous, stable per client address (the address itself is never stored or logged). X-Forwarded-For counts only from a trusted proxy (server/proxy.py)."""
    address = client_address(
        request.client.host if request.client else None, request.headers.get("x-forwarded-for", "")
    )
    return hashlib.sha256(address.encode()).hexdigest()[:10]


async def validation_error_handler(request: Request, exc: RequestValidationError):
    """400 with a Vietnamese `detail` string (as API.md promises); 422 when the body is not JSON at all."""
    errors = exc.errors()
    if any(e["type"] == "json_invalid" for e in errors):
        return JSONResponse({"detail": "Nội dung gửi lên không phải JSON hợp lệ."}, status_code=422)
    safe = [{"loc": [str(x) for x in e["loc"]], "type": e["type"]} for e in errors[:20]]
    return JSONResponse({"detail": vietnamese_errors(errors), "errors": safe}, status_code=400)


async def request_log_middleware(request: Request, call_next):
    """One line per request, without addresses or bodies. Job polling is logged at DEBUG only."""
    started = time.time()
    response = await call_next(request)
    polling = request.method == "GET" and request.url.path.startswith("/api/jobs/")
    if request.url.path.startswith("/api/"):
        log.log(
            logging.DEBUG if polling else logging.INFO,
            "%s %s -> %d (%d ms)",
            request.method,
            request.url.path,
            response.status_code,
            1000 * (time.time() - started),
        )
    return response
