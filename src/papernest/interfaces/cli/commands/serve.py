"""serve：启动本机 HTTP 服务（REST API；网页前端已在阶段 10c 退役）。"""

from __future__ import annotations

import secrets
import socket
from typing import Annotated

import typer

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import load_user_config
from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _guard, _library_root
from papernest.services.context import remember_library

ALLOWED_HOSTS = ("127.0.0.1", "localhost", "::1")


def _ensure_port_free(host: str, port: int) -> None:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
        except OSError as e:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                f"端口 {port} 已被占用；用 --port 指定其他端口",
                {"port": port},
            ) from e


def serve(
    ctx: typer.Context,
    host: Annotated[str, typer.Option(help="监听地址（只允许本机回环地址）")] = "127.0.0.1",
    port: Annotated[
        int | None, typer.Option(min=1, max=65535, help="监听端口；缺省读用户配置")
    ] = None,
    # 网页前端退役后已无页面可开；选项保留（隐藏、无效果），免得旧脚本报错
    no_browser: Annotated[bool, typer.Option("--no-browser", hidden=True)] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """启动本机 HTTP 服务（REST API，供脚本与浏览器扩展使用）。"""
    with _guard(as_json):
        import uvicorn

        from papernest.interfaces.api.app import create_app
        from papernest.interfaces.api.security import install_access_log_redaction

        if host not in ALLOWED_HOSTS:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                f"--host 只允许 {', '.join(ALLOWED_HOSTS)}，收到 {host!r}",
                {"host": host},
            )
        root = _library_root(ctx, library)
        cfg = load_user_config().serve
        use_port = port if port is not None else cfg.port
        del no_browser
        _ensure_port_free(host, use_port)
        token = secrets.token_urlsafe(32)
        app = create_app(root, token=token, port=use_port)
        remember_library(root)
        shown = f"[{host}]" if ":" in host else host
        typer.echo(f"API 地址：http://{shown}:{use_port}/api/v1")
        typer.echo(f"会话令牌：{token}（请求头 Authorization: Bearer <令牌>）")
        install_access_log_redaction()  # SSE 的 ?token= 不进访问日志
        uvicorn.run(app, host=host, port=use_port, log_level="info")


def register(app: typer.Typer) -> None:
    app.command("serve")(serve)
