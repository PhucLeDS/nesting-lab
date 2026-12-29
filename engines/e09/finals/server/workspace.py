"""The anonymous workspace of a browser: a random token in an HttpOnly cookie; the database keeps only its hash.

A request without a known cookie has no workspace: it sees nothing and cannot touch anything. POST /api/jobs creates one
and answers with Set-Cookie, so the browser polls its own job right after submitting.
"""

from __future__ import annotations
import contextvars, http.cookies
import anyio
from starlette.responses import JSONResponse
from .limits import RateLimiter
from .proxy import client_address

COOKIE = "cp_workspace"
MAX_AGE_S = 365 * 86400
current_workspace: contextvars.ContextVar = contextvars.ContextVar(
    "current_workspace", default=None
)  # read by JobRegistry (assistant) and the routes


def _cookie_value(scope) -> str | None:
    for name, value in scope["headers"]:
        if name == b"cookie":
            jar = http.cookies.SimpleCookie()
            try:
                jar.load(value.decode("latin-1"))
            except http.cookies.CookieError:
                return None
            return jar[COOKIE].value if COOKIE in jar else None
    return None


def set_cookie_header(token: str, secure: bool, max_age: int = MAX_AGE_S) -> tuple[bytes, bytes]:
    parts = [f"{COOKIE}={token}", "Path=/", f"Max-Age={max_age}", "HttpOnly", "SameSite=Lax"] + (
        ["Secure"] if secure else []
    )
    return b"set-cookie", "; ".join(parts).encode("latin-1")


class WorkspaceMiddleware:
    """Finds (or, for POST /api/jobs, creates) the caller's workspace and stores its id in scope['state'] and a context variable."""

    def __init__(self, app, state, new_per_hour: int):
        self.app, self.state, self.new_per_hour = app, state, new_per_hour
        self.limiter = RateLimiter()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, send)
        creates = scope["method"] == "POST" and scope["path"] == "/api/jobs"
        token = _cookie_value(scope)
        service = self.state.service()
        workspace_id, new_token = await anyio.to_thread.run_sync(
            self._resolve, service, token, creates, self._address(scope)
        )
        if workspace_id == -1:
            return await JSONResponse(
                {"detail": "Quá nhiều phiên làm việc mới từ địa chỉ này. Hãy thử lại sau."}, status_code=429
            )(scope, receive, send)
        scope.setdefault("state", {})["workspace_id"] = workspace_id
        secure = scope.get("scheme") == "https" or dict(scope["headers"]).get(b"x-forwarded-proto") == b"https"

        async def send_with_cookie(message):
            if new_token and message["type"] == "http.response.start":
                message["headers"] = [*message["headers"], set_cookie_header(new_token, secure)]
            await send(message)

        reset = current_workspace.set(workspace_id)
        try:
            await self.app(scope, receive, send_with_cookie)
        finally:
            current_workspace.reset(reset)

    def _resolve(self, service, token, creates, address):
        found, _ = service.store.open_workspace(token, create=False)
        if found or not creates:
            return found, None
        if not self.limiter.allow(address, self.new_per_hour, 3600):
            return -1, None
        return service.store.open_workspace(None, create=True)

    @staticmethod
    def _address(scope) -> str:
        headers = dict(scope["headers"])
        return client_address(
            scope["client"][0] if scope.get("client") else None, headers.get(b"x-forwarded-for", b"").decode("latin-1")
        )
