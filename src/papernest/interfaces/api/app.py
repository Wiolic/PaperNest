from __future__ import annotations

import html
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from papernest import __version__
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.api import deps, security
from papernest.interfaces.api.routers import (
    acquire,
    config,
    discovery,
    doctor,
    exports,
    ingest,
    jobs,
    knowledge,
    library,
    maintenance,
    overview,
    papers,
    reviews,
    usage,
    vocab,
    word,
)
from papernest.interfaces.api.routers import index as index_router
from papernest.services.context import AdapterMode

WEB_DIST = Path(__file__).resolve().parents[2] / "web_dist"
TOKEN_PLACEHOLDER = "<!-- papernest-token -->"

# 错误码到 HTTP 状态的映射；未列出的按 500
_STATUS: dict[str, int] = {
    ErrorCode.CREDENTIALS_MISSING: 400,
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.LIBRARY_NOT_FOUND: 404,
    ErrorCode.CITEKEY_NOT_FOUND: 404,
    ErrorCode.JOB_NOT_FOUND: 404,
    ErrorCode.REVIEW_NOT_FOUND: 404,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.SOURCE_MISSING: 404,
    ErrorCode.CITEKEY_EXISTS: 409,
    ErrorCode.LIBRARY_EXISTS: 409,
    ErrorCode.FILE_EXISTS: 409,
    ErrorCode.VOCAB_CONFLICT: 409,
    ErrorCode.LIBRARY_FORMAT_TOO_NEW: 409,
    ErrorCode.REVIEW_CLOSED: 409,
    ErrorCode.CANCELLED: 409,
    ErrorCode.CONFIRMATION_REQUIRED: 409,
    ErrorCode.WORD_UNAVAILABLE: 409,
    ErrorCode.NOTE_INVALID: 422,
    ErrorCode.CITEKEY_INVALID: 422,
    ErrorCode.CONFIG_INVALID: 422,
    ErrorCode.INVALID_ARGUMENT: 422,
    ErrorCode.BAD_HOST: 421,
    ErrorCode.LOCKED: 423,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.NOT_SUPPORTED: 501,
    ErrorCode.EXTERNAL_SERVICE: 502,
    ErrorCode.LLM_OUTPUT_INVALID: 502,
    ErrorCode.CREDENTIALS_INVALID: 502,
}


def _error_response(
    status: int, code: str, message: str, details: dict[str, Any] | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": str(code), "message": message, "details": details or {}}},
    )


def _paper_error_response(exc: PaperNestError) -> JSONResponse:
    return _error_response(_STATUS.get(exc.code, 500), exc.code, exc.message, exc.details)


async def _handle_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, PaperNestError)
    return _paper_error_response(exc)


async def _handle_validation(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    # 不回显 input：PUT /config/key 的请求体里是密钥
    errors = [
        {"loc": list(e.get("loc", ())), "msg": e.get("msg", ""), "type": e.get("type", "")}
        for e in exc.errors()
    ]
    return _error_response(422, ErrorCode.INVALID_ARGUMENT, "请求参数不合法", {"errors": errors})


async def _handle_http(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    code = ErrorCode.SOURCE_MISSING if exc.status_code == 404 else ErrorCode.INVALID_ARGUMENT
    return _error_response(exc.status_code, code, str(exc.detail))


async def _handle_unexpected(_: Request, exc: Exception) -> JSONResponse:
    return _error_response(500, ErrorCode.INTERNAL, "服务内部错误", {"type": type(exc).__name__})


class _GuardMiddleware:
    """Host 校验对所有路径生效；令牌校验只管 /api/v1（health 除外）。"""

    def __init__(self, app: ASGIApp, *, port: int | None) -> None:
        self.app = app
        self.port = port

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        try:
            security.check_host(request.headers.get("host"), self.port)
            if security.needs_token(request.url.path):
                deps.require_token(request)
        except PaperNestError as e:
            await _paper_error_response(e)(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _render_index(token: str) -> str:
    text = (WEB_DIST / "index.html").read_text(encoding="utf-8")
    meta = f'<meta name="papernest-token" content="{html.escape(token)}" />'
    if TOKEN_PLACEHOLDER in text:
        return text.replace(TOKEN_PLACEHOLDER, meta)
    return text.replace("</head>", f"    {meta}\n  </head>", 1)


def create_app(
    library_path: Path,
    *,
    token: str,
    port: int | None = None,
    adapters: AdapterMode = "online",
) -> FastAPI:
    """port 为实际监听端口，用于 Host 校验；None 时只校验主机名，不校验端口。

    adapters 供测试注入：测试一律用 "none" 或 "offline"，不触网。
    """
    library_path = Path(library_path)
    ctx, runner = deps.build_runtime(library_path, adapters)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            # 取 app.state 上当下的实例：library/open 可能已换过
            app.state.runner.shutdown(wait=False)
            app.state.ctx.close()

    app = FastAPI(
        title="PaperNest",
        version=__version__,
        lifespan=lifespan,
        openapi_url=f"{security.API_PREFIX}/openapi.json",
        docs_url=None,
        redoc_url=None,
    )
    app.state.token = token
    app.state.port = port
    app.state.adapters = adapters
    app.state.library_path = library_path
    app.state.ctx = ctx
    app.state.runner = runner

    app.add_exception_handler(PaperNestError, _handle_error)
    app.add_exception_handler(RequestValidationError, _handle_validation)
    app.add_exception_handler(StarletteHTTPException, _handle_http)
    app.add_exception_handler(Exception, _handle_unexpected)
    app.add_middleware(_GuardMiddleware, port=port)

    @app.get(security.HEALTH_PATH)
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    for module in (
        library,
        overview,
        maintenance,
        papers,
        index_router,
        ingest,
        reviews,
        jobs,
        knowledge,
        doctor,
        exports,
        usage,
        config,
        vocab,
        discovery,
        acquire,
        word,
    ):
        app.include_router(module.router, prefix=security.API_PREFIX)

    # 前端：最后挂载，避免盖住 /api
    if (WEB_DIST / "index.html").exists():

        def index() -> Response:
            return HTMLResponse(_render_index(token), headers={"Cache-Control": "no-store"})

        app.add_api_route("/", index, methods=["GET"], include_in_schema=False)
        app.add_api_route("/index.html", index, methods=["GET"], include_in_schema=False)
        app.mount("/", _SpaStaticFiles(token, directory=WEB_DIST, html=True), name="web")
    return app


class _SpaStaticFiles(StaticFiles):
    """前端路由（/library、/settings/key …）刷新或直接打开时回退到 index.html。

    只回退"像页面路由"的路径：不在 /api 下、末段不含点（带扩展名的缺失资源仍 404）。
    """

    def __init__(self, token: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._token = token

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as e:
            last = path.rstrip("/").rsplit("/", 1)[-1]
            if e.status_code != 404 or path.startswith("api") or "." in last:
                raise
            return HTMLResponse(_render_index(self._token), headers={"Cache-Control": "no-store"})
