"""PdfReceiver 替身（规格 8b 第 3.1 节）：不开端口，测试直接调用处理器。

`start` 记下处理器与参数并按 `port_busy` 返回；`stop` 记次数。之后测试里用 `claim`、`report`、
`deliver` 模拟扩展的请求——这些方法照搬真实接收端的第 3.2 节第 7 行检查（DOI 在清单内且状态
合要求），不合则抛 `Rejected(409)`，这样服务层测试看到的就是扩展真能到达处理器的那些调用。
"""

from __future__ import annotations

from papernest.adapters.base import (
    ClaimDecision,
    DeliverOutcome,
    ExtDelivery,
    ExtensionHandler,
    ExtMethod,
    ExtOutcome,
    ExtReport,
    LoginCredentials,
    LoginDecision,
    LoginOutcome,
    SessionInfo,
)


class Rejected(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code


class FakeReceiver:
    def __init__(self, *, port_busy: bool = False) -> None:
        self.port_busy = port_busy
        self.handler: ExtensionHandler | None = None
        self.token: str | None = None
        self.port: int | None = None
        self.max_bytes: int | None = None
        self.starts = 0
        self.stops = 0
        self.running = False

    # ---- PdfReceiver ----

    def start(self, handler: ExtensionHandler, *, token: str, port: int, max_bytes: int) -> bool:
        self.starts += 1
        if self.port_busy:
            return False
        self.handler, self.token, self.port, self.max_bytes = handler, token, port, max_bytes
        self.running = True
        return True

    def stop(self) -> None:
        self.stops += 1
        self.running = False

    # ---- 模拟扩展的请求 ----

    def _h(self) -> ExtensionHandler:
        assert self.handler is not None, "接收端没有启动"
        return self.handler

    def _check(self, doi: str, *states: str) -> None:
        for item in self._h().session().items:
            if item.doi == doi.strip().lower():
                if item.state not in states:
                    raise Rejected(409, "not_in_session")
                return
        raise Rejected(409, "not_in_session")

    def session(self) -> SessionInfo:
        return self._h().session()

    def claim(self, doi: str, host: str = "pubs.example.test") -> ClaimDecision:
        self._check(doi, "pending")
        return self._h().claim(doi.strip().lower(), host)

    def report(
        self,
        doi: str,
        outcome: ExtOutcome,
        *,
        method: ExtMethod | None = None,
        host: str = "pubs.example.test",
        http_status: int | None = None,
        detail: str | None = None,
    ) -> None:
        self._check(doi, "pending", "claimed")
        rep = ExtReport(
            outcome=outcome, host=host, method=method, http_status=http_status, detail=detail
        )
        self._h().report(doi.strip().lower(), rep)

    def deliver(
        self,
        doi: str,
        data: bytes,
        *,
        method: ExtMethod = "meta",
        host: str = "pubs.example.test",
    ) -> DeliverOutcome:
        self._check(doi, "claimed")
        assert self.max_bytes is not None and len(data) <= self.max_bytes
        assert data.startswith(b"%PDF-")
        return self._h().deliver(doi.strip().lower(), ExtDelivery(method=method, host=host), data)

    # ---- 自动登录（规格 08c 第 4.2 节）：同样先做"DOI 在清单内"的检查 ----

    def login_begin(self, doi: str, host: str, landing: str) -> LoginDecision:
        self._check(doi, "pending", "claimed", "caught", "done")
        return self._h().login_begin(doi.strip().lower(), host, landing)

    def login_credentials(self, doi: str, auth_host: str) -> LoginCredentials:
        """条件不满足时处理器返回 None，真实接收端回 409 not_in_session。"""
        self._check(doi, "pending", "claimed", "caught", "done")
        cred = self._h().login_credentials(doi.strip().lower(), auth_host)
        if cred is None:
            raise Rejected(409, "not_in_session")
        return cred

    def login_result(self, doi: str, outcome: LoginOutcome) -> None:
        self._check(doi, "pending", "claimed", "caught", "done")
        self._h().login_result(doi.strip().lower(), outcome)
