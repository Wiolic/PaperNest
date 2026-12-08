"""会话令牌与 Host 头校验（规格 06 第 3.2 节）。"""

from __future__ import annotations

import logging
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


_TOKEN_QS = re.compile(r"([?&]token=)[^&\s\"#]*")


def redact_token(text: str) -> str:
    """把地址里的 `token=...` 换成 `token=REDACTED`。"""
    return _TOKEN_QS.sub(r"\1REDACTED", text)


class RedactTokenFilter(logging.Filter):
    """uvicorn 访问日志会原样打印请求路径，SSE 地址里带着会话令牌，写日志前先抹掉。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(redact_token(a) if isinstance(a, str) else a for a in record.args)
        if isinstance(record.msg, str):
            record.msg = redact_token(record.msg)
        return True


def install_access_log_redaction() -> None:
    """给 `uvicorn.access` 加令牌过滤器（重复调用只加一次）。"""
    lg = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RedactTokenFilter) for f in lg.filters):
        lg.addFilter(RedactTokenFilter())
