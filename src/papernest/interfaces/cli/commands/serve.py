"""serve：启动本机 HTTP 服务（API 与前端）。"""

from __future__ import annotations

import secrets
import socket
import threading
import webbrowser
from typing import Annotated

import typer

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import load_user_config
from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _guard, _library_root
from papernest.services.context import remember_library

ALLOWED_HOSTS = ("127.0.0.1", "localhost", "::1")


def _open_browser(url: str) -> None:
    # 稍后打开，等服务先起来
    threading.Timer(1.0, webbrowser.open, args=(url,)).start()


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
    no_browser: Annotated[
        bool, typer.Option("--no-browser", help="不自动打开浏览器；缺省读用户配置")
    ] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """启动本机 HTTP 服务（API 与前端）。"""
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
        open_browser = cfg.open_browser and not no_browser
        _ensure_port_free(host, use_port)
        token = secrets.token_urlsafe(32)
        app = create_app(root, token=token, port=use_port)
        remember_library(root)
        shown = f"[{host}]" if ":" in host else host
        url = f"http://{shown}:{use_port}/#token={token}"
        typer.echo(f"服务地址：{url}")
        if open_browser:
            _open_browser(url)
        install_access_log_redaction()  # SSE 的 ?token= 不进访问日志
        uvicorn.run(app, host=host, port=use_port, log_level="info")


def register(app: typer.Typer) -> None:
    app.command("serve")(serve)
