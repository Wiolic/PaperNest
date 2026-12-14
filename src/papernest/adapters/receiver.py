"""浏览器扩展的本机接收端（阶段 8b，规格 8b 第 3 节）。

只在 `acquire assist` 运行期间监听 `127.0.0.1`，任务结束即关闭，没有常驻端口。扩展把用户
自己 Edge 里读到的 PDF 交过来；本模块只做协议与安全检查，清单、闸门与库都由服务层传入的
`ExtensionHandler` 处理，本模块只 import `adapters.base` 与标准库。

接收端不做的事（评审时逐条核对，`tests/integration/test_receiver.py` 各有测试）：
- 不对外：只绑 127.0.0.1，从不绑 0.0.0.0 或其他网卡；
- 不信任网页：`Host` 必须是 127.0.0.1:<端口>（防 DNS 重绑定），带 `Origin` 时必须以
  `chrome-extension://` 开头（网页的 http(s) Origin 一律拒绝），再核对令牌。无 `Origin`
  放行到令牌检查：Edge 扩展 service worker 的 GET 请求不带 `Origin`（8b ★ 验收实测）；
  网页要带 `Authorization` 头必经 CORS 预检，预检一定带 `Origin`，所以网页仍进不来；
- 不设 CORS 响应头：扩展靠主机权限访问，网页拿不到响应；
- 不回显请求内容：错误响应体只有 `{"error": "<code>"}`；
- 不写访问日志到文件：日志只含"方法 路径 状态码"，不含头、体、查询串；
- 不存、不打印令牌：令牌由调用方传入，只用 `hmac.compare_digest` 比较；
- 不接受超大请求：JSON 体 ≤ 64 KiB，PDF 体 ≤ max_bytes，且必须带 Content-Length；
- 不接受不是 PDF 的内容：体必须以 `%PDF-` 开头；
- 不替服务层做主：清单外的 DOI、状态不对的篇目一律 409。
"""

from __future__ import annotations

import hmac
import json
import logging
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import unquote, urlsplit

from papernest.adapters.base import (
    ClaimDecision,
    ExtDelivery,
    ExtensionHandler,
    ExtReport,
    SessionInfo,
)

__all__ = ["BIND_HOST", "HttpPdfReceiver"]

_log = logging.getLogger(__name__)
BIND_HOST = "127.0.0.1"  # 恒为回环地址，没有配置项可改
JSON_MAX_BYTES = 64 * 1024
_DRAIN_MAX = 1024 * 1024  # 拒绝后最多再读掉这么多对端内容
_CHUNK = 64 * 1024
_ORIGIN_PREFIX = "chrome-extension://"
_ROUTES: dict[str, str] = {
    "/v1/session": "GET",
    "/v1/claim": "POST",
    "/v1/report": "POST",
    "/v1/pdf": "POST",
    "/v1/login/begin": "POST",
    "/v1/login/credentials": "POST",
    "/v1/login/result": "POST",
}
_NO_STORE_PATHS = frozenset({"/v1/login/credentials"})  # 响应里有学校账号密码（规格 08c 4.2）
_LOGIN_OUTCOMES = frozenset(
    {"ok", "failed", "second_factor", "captcha", "timeout", "no_permission"}
)
_LANDING_MAX = 2048
_PDF_METHODS = frozenset({"meta", "template"})
_HOST_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789.-")


class _Reject(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def _norm_doi(raw: object) -> str | None:
    """与 core.models.normalize_doi 同口径的轻量版（本模块不得 import core）；只用于核对清单。"""
    if not isinstance(raw, str):
        return None
    s = unquote(raw).strip().lower()
    while s and s[-1] in ".,;:":
        s = s[:-1]
    return s or None


def _clean_host(raw: object) -> str:
    if not isinstance(raw, str):
        raise _Reject(400, "bad_request")
    host = raw.strip().lower()
    if not host or len(host) > 253 or not set(host) <= _HOST_CHARS:
        raise _Reject(400, "bad_request")
    return host


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False  # 关闭时不等还在阻塞的 claim 线程（它们是守护线程）
    allow_reuse_address = False  # Windows 上 SO_REUSEADDR 允许别的进程抢占同一端口

    def __init__(self, port: int, handler: ExtensionHandler, token: str, max_bytes: int) -> None:
        self.ext_handler = handler
        self.token = token
        self.max_bytes = max_bytes
        super().__init__((BIND_HOST, port), _Request)

    def server_bind(self) -> None:
        excl = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)  # 仅 Windows 有
        if excl is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, excl, 1)
        super().server_bind()

    @property
    def bound_port(self) -> int:
        return int(self.server_address[1])


class _Request(BaseHTTPRequestHandler):
    server: _Server
    timeout = 30  # 套接字读写超时；不影响 claim 在服务层里的等待

    # ---- 日志与错误页：只记方法、路径、状态码 ----

    def log_request(self, code: object = "-", size: object = "-") -> None:
        _log.debug("%s %s %s", self.command, urlsplit(self.path).path, code)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return None  # 解析错误信息可能含请求行内容，一律不记

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self._send(code, {"error": "bad_request"})

    # ---- 响应 ----

    def _send(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.close_connection = True
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if urlsplit(self.path).path in _NO_STORE_PATHS:
                self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
        except OSError:
            pass  # 对端已断开

    # ---- 请求体 ----

    def _content_length(self) -> int:
        raw = self.headers.get("Content-Length")
        if raw is None:
            raise _Reject(411, "length_required")
        try:
            n = int(raw)
        except ValueError:
            raise _Reject(400, "bad_request") from None
        if n < 0:
            raise _Reject(400, "bad_request")
        return n

    def _read_body(self, limit: int) -> bytes:
        n = self._content_length()
        if n > limit:
            raise _Reject(413, "too_large")
        buf = bytearray()
        while len(buf) < n:
            chunk = self.rfile.read(min(_CHUNK, n - len(buf)))
            if not chunk:
                raise _Reject(400, "bad_request")  # 对端中途断开
            buf += chunk
            if len(buf) > limit:  # 双保险：累计量也不得超过上限
                raise _Reject(413, "too_large")
        return bytes(buf)

    def _linger(self) -> None:
        """拒绝后先关写端、再把对端还在发的内容读掉一部分（有界）：否则对端可能因连接重置而收不到响应。"""
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(1.0)
            left = _DRAIN_MAX
            while left > 0:
                chunk = self.connection.recv(_CHUNK)
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            return

    # ---- 分发 ----

    def _dispatch(self) -> None:
        try:
            self._check_envelope()
            path = urlsplit(self.path).path
            want = _ROUTES.get(path)
            if want is None:
                raise _Reject(404, "not_found")
            if self.command != want:
                raise _Reject(405, "method_not_allowed")
            handler = self.server.ext_handler
            if path == "/v1/session":
                self._send(200, self._session(handler.session()))
            elif path == "/v1/claim":
                self._send(200, self._claim(handler))
            elif path == "/v1/report":
                self._send(200, self._report(handler))
            elif path == "/v1/login/begin":
                self._send(200, self._login_begin(handler))
            elif path == "/v1/login/credentials":
                self._send(200, self._login_credentials(handler))
            elif path == "/v1/login/result":
                self._send(200, self._login_result(handler))
            else:
                self._send(200, self._pdf(handler))
        except _Reject as r:
            self._send(r.status, {"error": r.code})
            self._linger()
        except Exception:  # noqa: BLE001 - 处理器的任何错误都只回固定错误码，不回显内容
            _log.warning("接收端处理器出错", exc_info=True)
            self._send(500, {"error": "internal"})

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _dispatch

    def _check_envelope(self) -> None:
        """第 3.2 节检查 1-3：Host、Origin、令牌，按序。"""
        if self.headers.get("Host") != f"{BIND_HOST}:{self.server.bound_port}":
            raise _Reject(421, "bad_host")
        origin = self.headers.get("Origin")
        # 无 Origin 不拒绝：扩展 service worker 的 GET 不带它；
        # 网页带不了 Authorization 而不带 Origin（预检必带）
        if origin is not None and not origin.startswith(_ORIGIN_PREFIX):
            raise _Reject(403, "bad_origin")
        auth = self.headers.get("Authorization") or ""
        scheme, _, given = auth.partition(" ")
        if scheme != "Bearer" or not hmac.compare_digest(
            given.encode("utf-8"), self.server.token.encode("utf-8")
        ):
            raise _Reject(401, "unauthorized")

    # ---- 各端点 ----

    @staticmethod
    def _session(info: SessionInfo) -> dict[str, Any]:
        return info.model_dump(mode="json")

    def _in_session(self, handler: ExtensionHandler, doi: object, *states: str) -> str:
        """第 3.2 节检查 7：DOI 归一化后在本次会话清单内，且状态合要求。"""
        want = _norm_doi(doi)
        if want is None:
            raise _Reject(400, "bad_request")
        for item in handler.session().items:
            if _norm_doi(item.doi) == want:
                if item.state not in states:
                    raise _Reject(409, "not_in_session")
                return want
        raise _Reject(409, "not_in_session")

    def _json_body(self) -> dict[str, Any]:
        raw = self._read_body(JSON_MAX_BYTES)
        try:
            doc = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise _Reject(400, "bad_request") from None
        if not isinstance(doc, dict):
            raise _Reject(400, "bad_request")
        return doc

    def _claim(self, handler: ExtensionHandler) -> dict[str, Any]:
        doc = self._json_body()
        if set(doc) != {"doi", "host"}:
            raise _Reject(400, "bad_request")
        host = _clean_host(doc["host"])
        doi = self._in_session(handler, doc["doi"], "pending")
        dec: ClaimDecision = handler.claim(doi, host)
        if dec.go:
            return {"go": True}
        if dec.stop is not None:
            return {"go": False, "stop": dec.stop}
        return {"go": False, "retry_after_s": dec.retry_after_s or 60}

    def _report(self, handler: ExtensionHandler) -> dict[str, Any]:
        doc = self._json_body()
        doi_raw = doc.pop("doi", None)
        detail = doc.get("detail")
        if isinstance(detail, str):
            doc["detail"] = detail[:200]
        if "host" in doc:
            doc["host"] = _clean_host(doc["host"])
        try:
            rep = ExtReport.model_validate(doc)
        except (
            ValueError
        ):  # pydantic 的 ValidationError 是 ValueError 子类；本模块不直接 import pydantic
            raise _Reject(400, "bad_request") from None
        doi = self._in_session(handler, doi_raw, "pending", "claimed")
        handler.report(doi, rep)
        return {"ok": True}

    def _in_session_any(self, handler: ExtensionHandler, doi: object) -> str:
        """登录三端点：DOI 须在清单内；状态由处理器按登录闸门自己判断。"""
        return self._in_session(handler, doi, "pending", "claimed", "caught", "done")

    def _login_begin(self, handler: ExtensionHandler) -> dict[str, Any]:
        doc = self._json_body()
        if set(doc) != {"doi", "host", "landing"}:
            raise _Reject(400, "bad_request")
        host = _clean_host(doc["host"])
        landing = doc["landing"]
        if not isinstance(landing, str) or not landing or len(landing) > _LANDING_MAX:
            raise _Reject(400, "bad_request")
        doi = self._in_session_any(handler, doc["doi"])
        dec = handler.login_begin(doi, host, landing)
        if dec.go and dec.sso_url:
            return {"go": True, "sso_url": dec.sso_url}
        if dec.wait:
            out: dict[str, Any] = {"go": False, "wait": True}
            if dec.retry_after_s:
                out["retry_after_s"] = dec.retry_after_s
            return out
        return {"go": False, "stop": dec.stop or "login_required"}

    def _login_credentials(self, handler: ExtensionHandler) -> dict[str, Any]:
        doc = self._json_body()
        if set(doc) != {"doi", "auth_host"}:
            raise _Reject(400, "bad_request")
        auth_host = doc["auth_host"]
        # 不转小写：与用户配置逐字相等才下发（规格 08c 4.3 第 5 条）
        if not isinstance(auth_host, str) or not auth_host or len(auth_host) > 253:
            raise _Reject(400, "bad_request")
        doi = self._in_session_any(handler, doc["doi"])
        cred = handler.login_credentials(doi, auth_host)
        if cred is None:
            raise _Reject(409, "not_in_session")  # 不说明哪一条前提不满足
        return {
            "username": cred.username,
            "password": cred.password,
            "selectors": cred.selectors.model_dump(mode="json"),
            "second_factor_markers": cred.second_factor_markers,
            "error_markers": cred.error_markers,
        }

    def _login_result(self, handler: ExtensionHandler) -> dict[str, Any]:
        doc = self._json_body()
        if not {"doi", "outcome"} <= set(doc) or not set(doc) <= {"doi", "outcome", "detail"}:
            raise _Reject(400, "bad_request")
        outcome = doc["outcome"]
        if not isinstance(outcome, str) or outcome not in _LOGIN_OUTCOMES:
            raise _Reject(400, "bad_request")
        if "detail" in doc and not isinstance(doc["detail"], str):
            raise _Reject(400, "bad_request")  # detail 收下但不使用，免得误带的内容进日志
        doi = self._in_session_any(handler, doc["doi"])
        handler.login_result(doi, outcome)  # type: ignore[arg-type]
        return {"ok": True}

    def _pdf(self, handler: ExtensionHandler) -> dict[str, Any]:
        data = self._read_body(self.server.max_bytes)
        if not data.startswith(b"%PDF-"):
            raise _Reject(415, "not_pdf")
        method = (self.headers.get("X-PaperNest-Method") or "").strip()
        if method not in _PDF_METHODS:
            raise _Reject(400, "bad_request")
        host = _clean_host(self.headers.get("X-PaperNest-Host"))
        doi = self._in_session(handler, self.headers.get("X-PaperNest-Doi"), "claimed")
        out = handler.deliver(doi, ExtDelivery(method=method, host=host), data)  # type: ignore[arg-type]
        return {"result": out.result}


class HttpPdfReceiver:
    """`PdfReceiver` 的真实实现；一个实例对应一次 assist 任务。"""

    def __init__(self) -> None:
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int | None:
        """实际监听的端口（传入 0 时由系统分配）；未启动为 None。"""
        return self._server.bound_port if self._server is not None else None

    def start(self, handler: ExtensionHandler, *, token: str, port: int, max_bytes: int) -> bool:
        self.stop()
        try:
            server = _Server(port, handler, token, max_bytes)
        except OSError:
            return False
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="papernest-receiver",
            daemon=True,
        )
        self._server, self._thread = server, thread
        thread.start()
        return True

    def stop(self) -> None:
        server, thread = self._server, self._thread
        self._server = self._thread = None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        if thread is not None:
            thread.join(timeout=5)
