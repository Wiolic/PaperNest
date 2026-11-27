"""会话令牌与 Host 头校验（规格 06 第 3.2 节）。"""

from __future__ import annotations

import re
import secrets

from starlette.requests import Request

from papernest.core.errors import ErrorCode, PaperNestError

API_PREFIX = "/api/v1"
HEALTH_PATH = f"{API_PREFIX}/health"
# EventSource 不能带请求头，只有事件流路径允许 ?token=
_QUERY_TOKEN_PATH = re.compile(rf"^{re.escape(API_PREFIX)}/jobs/[^/]+/events$")
_LOCAL_NAMES = ("127.0.0.1", "localhost", "[::1]")


def allowed_hosts(port: int | None) -> set[str] | None:
    """允许的 Host 头；port 为 None（端口未知）时返回 None，表示只校验主机名部分。"""
    if port is None:
        return None
    return {f"{name}:{port}" for name in _LOCAL_NAMES}


def check_host(host_header: str | None, port: int | None) -> None:
    host = (host_header or "").strip().lower()
    allowed = allowed_hosts(port)
    if allowed is not None:
        ok = host in allowed
    else:
        name, sep, tail = host.rpartition(":")
        ok = bool(sep) and tail.isdigit() and name in _LOCAL_NAMES
    if not ok:
        raise PaperNestError(ErrorCode.BAD_HOST, "不接受该 Host 头", {"host": host_header or ""})


def needs_token(path: str) -> bool:
    return path.startswith(API_PREFIX) and path != HEALTH_PATH


def extract_token(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    scheme, _, value = auth.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    header = request.headers.get("x-papernest-token")
    if header:
        return header.strip()
    if _QUERY_TOKEN_PATH.match(request.url.path):
        return request.query_params.get("token")
    return None


def check_token(request: Request, expected: str) -> None:
    given = extract_token(request)
    if given is None or not secrets.compare_digest(given.encode(), expected.encode()):
        raise PaperNestError(ErrorCode.UNAUTHORIZED, "缺少或不正确的会话令牌")
