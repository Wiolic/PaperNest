"""扩展接收端（规格 8b 第 3、8 节）：真起 ThreadingHTTPServer，端口 0 由系统分配。

只连 127.0.0.1。根 conftest 的断网护栏拦所有 `connect`，这里把它换成"只放行回环地址"的版本。
"""

from __future__ import annotations

import json
import logging
import socket
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from papernest.adapters.base import (
    ClaimDecision,
    DeliverOutcome,
    ExtDelivery,
    ExtReport,
    LoginCredentials,
    LoginDecision,
    LoginSelectors,
    SessionInfo,
    SessionItem,
    SessionPause,
)
from papernest.adapters.receiver import BIND_HOST, HttpPdfReceiver
from tests.helpers.minipdf import make_pdf

TOKEN = "recv-token-0123456789abcdef"
ORIGIN = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
MAX_BYTES = 4096
DOI = "10.5555/rcv.1"
PDF = make_pdf(["Receiver Test Page\nhttps://doi.org/10.5555/rcv.1"])


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """覆盖根 conftest 的同名护栏：只放行连到 127.0.0.1（本文件测的就是本机接收端）。"""
    real_connect = socket.socket.connect

    def _guard(self: socket.socket, address: Any) -> None:
        caller = sys._getframe(1).f_code.co_name
        if caller in {"socketpair", "_fallback_socketpair"} or address[0] == "127.0.0.1":
            return real_connect(self, address)
        raise AssertionError(f"测试里不允许连到 127.0.0.1 以外：{address}")

    monkeypatch.setattr(socket.socket, "connect", _guard)


class FakeHandler:
    def __init__(self) -> None:
        self.states: dict[str, str] = {DOI: "pending", "10.5555/rcv.2": "claimed"}
        self.paused: SessionPause | None = None
        self.claim_result = ClaimDecision(go=True)
        self.begin_result = LoginDecision(go=True, sso_url="https://sso.example.test/x")
        self.cred_result: LoginCredentials | None = LoginCredentials(
            username="fakeuser-zz9",
            password="fake-pw-zz9",
            selectors=LoginSelectors(
                username="",
                password="",
                submit="",
                submit_mode="auto",
                submit_texts=["登录"],
                form_wait_ms=10000,
                submit_settle_ms=15000,
            ),
            second_factor_markers=["x"],
            error_markers=[],
        )
        self.calls: list[tuple[str, Any]] = []
        self.fail = False

    def session(self) -> SessionInfo:
        if self.fail:
            raise RuntimeError("内部错误，含 secret-detail")
        return SessionInfo(
            session="s1",
            items=[SessionItem(doi=d, state=s) for d, s in self.states.items()],  # type: ignore[arg-type]
            rules=[{"name": "R", "hosts": ["example.test"]}],
            max_bytes=MAX_BYTES,
            challenge_wait_s=300,
            paused=self.paused,
        )

    def claim(self, doi: str, host: str) -> ClaimDecision:
        self.calls.append(("claim", (doi, host)))
        return self.claim_result

    def report(self, doi: str, report: ExtReport) -> None:
        self.calls.append(("report", (doi, report)))

    def deliver(self, doi: str, meta: ExtDelivery, data: bytes) -> DeliverOutcome:
        self.calls.append(("deliver", (doi, meta, data)))
        return DeliverOutcome(result="caught")

    def login_begin(self, doi: str, host: str, landing: str) -> LoginDecision:
        self.calls.append(("login_begin", (doi, host, landing)))
        return self.begin_result

    def login_credentials(self, doi: str, auth_host: str) -> LoginCredentials | None:
        self.calls.append(("login_credentials", (doi, auth_host)))
        return self.cred_result

    def login_result(self, doi: str, outcome: str) -> None:
        self.calls.append(("login_result", (doi, outcome)))


class Rig:
    def __init__(self) -> None:
        self.handler = FakeHandler()
        self.receiver = HttpPdfReceiver()
        assert self.receiver.start(self.handler, token=TOKEN, port=0, max_bytes=MAX_BYTES)
        assert self.receiver.port
        self.port: int = self.receiver.port
        self.base = f"http://{BIND_HOST}:{self.port}"
        self.http = httpx.Client(base_url=self.base, trust_env=False, timeout=10)

    def headers(self, **over: str | None) -> dict[str, str]:
        h = {"Origin": ORIGIN, "Authorization": f"Bearer {TOKEN}"}
        for k, v in over.items():
            key = k.replace("_", "-")
            if v is None:
                h.pop(key, None)
            else:
                h[key] = v
        return h

    def get(self, path: str, **over: str | None) -> httpx.Response:
        return self.http.get(path, headers=self.headers(**over))

    def post(self, path: str, body: Any, **over: str | None) -> httpx.Response:
        return self.http.post(path, content=json.dumps(body).encode(), headers=self.headers(**over))

    def pdf(self, data: bytes = PDF, doi: str = DOI, **over: str | None) -> httpx.Response:
        h = self.headers(
            X_PaperNest_Doi=doi, X_PaperNest_Method="meta", X_PaperNest_Host="pdf.example.test"
        )
        for k, v in over.items():
            key = k.replace("_", "-")
            if v is None:
                h.pop(key, None)
            else:
                h[key] = v
        return self.http.post("/v1/pdf", content=data, headers=h)

    def close(self) -> None:
        self.http.close()
        self.receiver.stop()


@pytest.fixture
def rig() -> Iterator[Rig]:
    r = Rig()
    yield r
    r.close()


def err(resp: httpx.Response) -> str:
    body = resp.json()
    assert set(body) == {"error"}, body  # 响应体只有错误码，不回显请求内容
    return str(body["error"])


# ---- 形态 ----


def test_binds_loopback_only(rig: Rig) -> None:
    assert BIND_HOST == "127.0.0.1"
    assert rig.receiver._server is not None  # noqa: SLF001
    assert rig.receiver._server.server_address[0] == "127.0.0.1"  # noqa: SLF001
    assert rig.receiver._server.daemon_threads is True  # noqa: SLF001


def test_session_happy_path_and_no_cors_headers(rig: Rig) -> None:
    resp = rig.get("/v1/session")
    assert resp.status_code == 200
    body = resp.json()
    assert body["session"] == "s1" and body["paused"] is None
    assert body["items"] == [
        {"doi": DOI, "state": "pending"},
        {"doi": "10.5555/rcv.2", "state": "claimed"},
    ]
    assert body["rules"] == [{"name": "R", "hosts": ["example.test"]}]
    assert body["max_bytes"] == MAX_BYTES and body["challenge_wait_s"] == 300
    assert not [h for h in resp.headers if h.lower().startswith("access-control-")]


def test_session_paused_field(rig: Rig) -> None:
    rig.handler.paused = SessionPause(reason="challenge", hint="请处理")
    assert rig.get("/v1/session").json()["paused"] == {"reason": "challenge", "hint": "请处理"}


# ---- 第 3.2 节每一行 ----


def test_1_bad_host_421(rig: Rig) -> None:
    for host in ("evil.example", f"127.0.0.1:{rig.port + 1}", f"localhost:{rig.port}"):
        resp = rig.get("/v1/session", Host=host)
        assert resp.status_code == 421 and err(resp) == "bad_host"


def test_2_bad_origin_403(rig: Rig) -> None:
    for origin in ("https://evil.example", "http://127.0.0.1", "null", "chrome-extension:/x"):
        resp = rig.get("/v1/session", Origin=origin)
        assert resp.status_code == 403 and err(resp) == "bad_origin"


def test_2_missing_origin_goes_to_token_check(rig: Rig) -> None:
    # Edge 扩展 service worker 的 GET 不带 Origin（8b ★ 验收实测）：放行到令牌检查
    resp = rig.get("/v1/session", Origin=None)
    assert resp.status_code == 200
    resp = rig.get("/v1/session", Origin=None, Authorization=None)
    assert resp.status_code == 401 and err(resp) == "unauthorized"


def test_3_missing_or_wrong_token_401(rig: Rig) -> None:
    for auth in (None, "Bearer wrong", "Basic " + TOKEN, TOKEN, f"bearer {TOKEN}"):
        resp = rig.get("/v1/session", Authorization=auth)
        assert resp.status_code == 401 and err(resp) == "unauthorized", auth
    assert rig.handler.calls == []


def test_checks_run_in_order_host_origin_token(rig: Rig) -> None:
    resp = rig.get("/nope", Host="evil.example", Origin=None, Authorization=None)
    assert resp.status_code == 421
    resp = rig.get("/nope", Origin="https://evil.example", Authorization=None)
    assert resp.status_code == 403
    resp = rig.get("/nope", Authorization=None)
    assert resp.status_code == 401  # 令牌先于路径检查：不给陌生人探路


def test_4_unknown_path_404_and_wrong_method_405(rig: Rig) -> None:
    assert rig.get("/v1/nothing").status_code == 404
    assert err(rig.get("/")) == "not_found"
    assert rig.get("/v1/claim").status_code == 405
    assert rig.post("/v1/session", {}).status_code == 405
    for method in ("PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"):
        resp = rig.http.request(method, "/v1/session", headers=rig.headers())
        assert resp.status_code == 405, method
    # 查询串不影响路由，也不进响应
    assert rig.get("/v1/session?x=secret-query").status_code == 200


def test_5_json_body_over_64k_413(rig: Rig) -> None:
    resp = rig.http.post("/v1/claim", content=b"x" * (64 * 1024 + 1), headers=rig.headers())
    assert resp.status_code == 413 and err(resp) == "too_large"
    exact = {"doi": DOI, "host": "a" * 10}
    assert rig.post("/v1/claim", exact).status_code == 200


def test_5_pdf_content_length_over_max_413(rig: Rig) -> None:
    resp = rig.pdf(b"%PDF-" + b"x" * MAX_BYTES)
    assert resp.status_code == 413 and err(resp) == "too_large"
    rig.handler.states[DOI] = "claimed"
    assert rig.pdf(b"%PDF-" + b"x" * (MAX_BYTES - 5)).status_code == 200  # 恰好等于上限放行


def test_5_missing_content_length_411(rig: Rig) -> None:
    def chunks() -> Iterator[bytes]:
        yield b"%PDF-1.4 "
        yield b"x" * 100

    h = rig.headers(X_PaperNest_Doi=DOI, X_PaperNest_Method="meta", X_PaperNest_Host="h.test")
    resp = rig.http.post("/v1/pdf", content=chunks(), headers=h)  # 分块传输：没有 Content-Length
    assert resp.status_code == 411 and err(resp) == "length_required"


def _raw(rig: Rig, head: str, body: bytes = b"") -> bytes:
    with socket.create_connection((BIND_HOST, rig.port), timeout=10) as s:
        s.sendall(head.encode() + body)
        s.shutdown(socket.SHUT_WR)
        out = b""
        while chunk := s.recv(4096):
            out += chunk
    return out


def _pdf_head(rig: Rig, length: int) -> str:
    return (
        f"POST /v1/pdf HTTP/1.1\r\nHost: {BIND_HOST}:{rig.port}\r\nOrigin: {ORIGIN}\r\n"
        f"Authorization: Bearer {TOKEN}\r\nX-PaperNest-Doi: {DOI}\r\nX-PaperNest-Method: meta\r\n"
        f"X-PaperNest-Host: h.test\r\nContent-Length: {length}\r\n\r\n"
    )


def test_5_body_cut_off_midway_is_survived(rig: Rig) -> None:
    """声明的长度在上限内但对端只发一半就断开：回 400，服务照常工作；声明超限的不读体。"""
    out = _raw(rig, _pdf_head(rig, MAX_BYTES), b"%PDF-" + b"x" * 600)
    assert b" 400 " in out.split(b"\r\n", 1)[0] and b"bad_request" in out
    assert rig.handler.calls == []  # 没交给处理器
    out = _raw(rig, _pdf_head(rig, MAX_BYTES + 1), b"%PDF-" + b"x" * 600)
    assert b" 413 " in out.split(b"\r\n", 1)[0]
    assert rig.get("/v1/session").status_code == 200  # 之后仍可用


def test_5_bad_content_length_values(rig: Rig) -> None:
    for bad in ("abc", "-5"):
        head = _pdf_head(rig, 0).replace("Content-Length: 0", f"Content-Length: {bad}")
        assert b" 400 " in _raw(rig, head).split(b"\r\n", 1)[0], bad


def test_6_not_pdf_415(rig: Rig) -> None:
    for data in (b"<html>login</html>", b"%PD", b""):
        resp = rig.pdf(data)
        assert resp.status_code == 415 and err(resp) == "not_pdf", data
    assert rig.handler.calls == []


def test_7_doi_must_be_in_session_with_right_state(rig: Rig) -> None:
    host = {"host": "pubs.example.test"}
    # claim 要求 pending
    for doi in ("10.5555/unknown", "10.5555/rcv.2"):
        resp = rig.post("/v1/claim", {"doi": doi, **host})
        assert resp.status_code == 409 and err(resp) == "not_in_session"
    # pdf 要求 claimed
    resp = rig.pdf(doi=DOI)
    assert resp.status_code == 409 and err(resp) == "not_in_session"
    resp = rig.pdf(doi="10.5555/unknown")
    assert resp.status_code == 409
    # report 接受 pending 或 claimed，不接受清单外
    assert rig.post(
        "/v1/report", {"doi": DOI, "outcome": "no_pdf_link", "host": "h.test"}
    ).json() == {"ok": True}
    assert (
        rig.post(
            "/v1/report", {"doi": "10.5555/rcv.2", "outcome": "not_pdf", "host": "h.test"}
        ).status_code
        == 200
    )
    resp = rig.post(
        "/v1/report", {"doi": "10.5555/unknown", "outcome": "network", "host": "h.test"}
    )
    assert resp.status_code == 409
    rig.handler.states["10.5555/rcv.3"] = "caught"
    rig.handler.states["10.5555/rcv.4"] = "done"
    for doi in ("10.5555/rcv.3", "10.5555/rcv.4"):
        resp = rig.post("/v1/report", {"doi": doi, "outcome": "network", "host": "h.test"})
        assert resp.status_code == 409
    # 409 都发生在处理器之前
    assert [c[0] for c in rig.handler.calls] == ["report", "report"]


def test_7_doi_normalized_before_matching(rig: Rig) -> None:
    for sent in ("10.5555/RCV.1", "10.5555%2Frcv.1", " 10.5555/rcv.1. "):
        resp = rig.post("/v1/claim", {"doi": sent, "host": "pubs.example.test"})
        assert resp.status_code == 200, sent
    assert rig.handler.calls[0] == ("claim", (DOI, "pubs.example.test"))


# ---- 协议 v1 ----


def test_claim_three_answers(rig: Rig) -> None:
    body = {"doi": DOI, "host": "Pubs.Example.Test"}
    assert rig.post("/v1/claim", body).json() == {"go": True}
    assert rig.handler.calls[-1] == ("claim", (DOI, "pubs.example.test"))
    rig.handler.claim_result = ClaimDecision(go=False, retry_after_s=75)
    assert rig.post("/v1/claim", body).json() == {"go": False, "retry_after_s": 75}
    rig.handler.claim_result = ClaimDecision(go=False, stop="quota")
    assert rig.post("/v1/claim", body).json() == {"go": False, "stop": "quota"}


def test_malformed_requests_400(rig: Rig) -> None:
    bad_claims: list[Any] = [
        {"doi": DOI},
        {"host": "a.test"},
        {"doi": DOI, "host": "a.test", "extra": 1},
        {"doi": 5, "host": "a.test"},
        {"doi": DOI, "host": "a b"},
        {"doi": DOI, "host": ""},
        {"doi": DOI, "host": "http://a.test/x"},
        [1, 2],
    ]
    for body in bad_claims:
        resp = rig.post("/v1/claim", body)
        assert resp.status_code == 400 and err(resp) == "bad_request", body
    resp = rig.http.post("/v1/claim", content=b"{not json", headers=rig.headers())
    assert resp.status_code == 400
    resp = rig.http.post("/v1/claim", content=b"\xff\xfe", headers=rig.headers())
    assert resp.status_code == 400
    bad_reports: list[Any] = [
        {"doi": DOI, "host": "h.test"},
        {"doi": DOI, "outcome": "ok", "host": "h.test"},
        {"doi": DOI, "outcome": "network"},
        {"doi": DOI, "outcome": "network", "host": "h.test", "method": "click"},
        {"doi": DOI, "outcome": "network", "host": "h.test", "x": 1},
        {"outcome": "network", "host": "h.test"},
    ]
    for body in bad_reports:
        assert rig.post("/v1/report", body).status_code == 400, body
    assert rig.handler.calls == []
    for over in (
        {"X_PaperNest_Method": "click"},
        {"X_PaperNest_Method": None},
        {"X_PaperNest_Host": None},
        {"X_PaperNest_Host": "bad host!"},
        {"X_PaperNest_Doi": None},
    ):
        assert rig.pdf(**over).status_code == 400, over


def test_report_fields_and_detail_truncated(rig: Rig) -> None:
    body = {
        "doi": DOI,
        "outcome": "no_access",
        "method": "template",
        "host": "h.test",
        "http_status": 403,
        "detail": "x" * 500,
    }
    assert rig.post("/v1/report", body).json() == {"ok": True}
    doi, rep = rig.handler.calls[-1][1]
    assert doi == DOI and isinstance(rep, ExtReport)
    assert (rep.outcome, rep.method, rep.http_status, rep.host) == (
        "no_access",
        "template",
        403,
        "h.test",
    )
    assert rep.detail is not None and len(rep.detail) == 200


def test_pdf_delivered_to_handler(rig: Rig) -> None:
    rig.handler.states[DOI] = "claimed"
    resp = rig.pdf()
    assert resp.status_code == 200 and resp.json() == {"result": "caught"}
    doi, meta, data = rig.handler.calls[-1][1]
    assert doi == DOI and data == PDF
    assert (meta.method, meta.host) == ("meta", "pdf.example.test")


def test_handler_exception_gives_generic_500(rig: Rig) -> None:
    rig.handler.fail = True
    resp = rig.get("/v1/session")
    assert resp.status_code == 500 and err(resp) == "internal"
    assert "secret-detail" not in resp.text
    rig.handler.fail = False
    assert rig.get("/v1/session").status_code == 200  # 服务没被拖垮


def test_error_bodies_never_echo_request(rig: Rig) -> None:
    resp = rig.post("/v1/claim", {"doi": "secret-doi-value", "host": "secret.host"})
    assert "secret" not in resp.text
    resp = rig.http.get("/v1/session?token=abc", headers=rig.headers(Authorization="Bearer zzz"))
    assert "abc" not in resp.text and "zzz" not in resp.text


def test_log_records_only_method_path_status(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="papernest.adapters.receiver"):
        rig.get("/v1/session?token=querysecret")
        rig.get("/v1/session", Authorization="Bearer leaked-token-value")
        rig.http.request("GET", "/v1/session", headers=rig.headers(Host="evil.example"))
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "GET /v1/session 200" in text and "GET /v1/session 401" in text
    assert "querysecret" not in text and "leaked-token-value" not in text and TOKEN not in text
    assert "evil.example" not in text


def test_concurrent_requests(rig: Rig) -> None:
    codes: list[int] = []

    def hit() -> None:
        with httpx.Client(base_url=rig.base, trust_env=False, timeout=10) as c:
            codes.append(c.get("/v1/session", headers=rig.headers()).status_code)

    threads = [threading.Thread(target=hit) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert codes == [200] * 8


# ---- 生命周期 ----


def test_stop_closes_port_and_is_idempotent() -> None:
    r = Rig()
    port = r.port
    assert r.get("/v1/session").status_code == 200
    r.close()
    r.receiver.stop()  # 再停无害
    assert r.receiver.port is None
    with pytest.raises(httpx.ConnectError):
        httpx.get(f"http://{BIND_HOST}:{port}/v1/session", trust_env=False, timeout=10)


def test_restart_after_stop_and_start_twice() -> None:
    h = FakeHandler()
    rcv = HttpPdfReceiver()
    assert rcv.start(h, token=TOKEN, port=0, max_bytes=MAX_BYTES)
    first = rcv.port
    assert rcv.start(h, token=TOKEN, port=0, max_bytes=MAX_BYTES)  # 再 start 先停旧的
    assert rcv.port is not None
    with pytest.raises(httpx.ConnectError):
        httpx.get(f"http://{BIND_HOST}:{first}/v1/session", trust_env=False, timeout=10)
    rcv.stop()


def test_port_in_use_returns_false() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((BIND_HOST, 0))
        s.listen(1)
        port = s.getsockname()[1]
        rcv = HttpPdfReceiver()
        assert rcv.start(FakeHandler(), token=TOKEN, port=port, max_bytes=MAX_BYTES) is False
        assert rcv.port is None
        rcv.stop()  # 没起来也能 stop


def test_imports_only_base_and_stdlib_and_docstring_lists_non_goals() -> None:
    import ast

    import papernest.adapters.receiver as mod

    tree = ast.parse(Path(mod.__file__ or "").read_text("utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module)
    foreign = {
        n
        for n in names
        if n.split(".")[0] not in sys.stdlib_module_names and n != "papernest.adapters.base"
    }
    assert foreign == set() or foreign <= {"__future__"}
    doc = mod.__doc__ or ""
    for phrase in (
        "只绑 127.0.0.1",
        "Origin",
        "不设 CORS",
        "不回显",
        "不写访问日志",
        "令牌",
        "不接受超大",
        "%PDF-",
    ):
        assert phrase in doc, phrase


def test_end_to_end_real_receiver_with_service_handler(
    small_lib_path: Path, tmp_path: Path
) -> None:
    """run_assist + 真实接收端 + 服务层处理器：扩展走一遍 session → claim → pdf，库里入 inbox。"""
    import time
    from datetime import datetime

    from papernest.services.acquire_assist import AssistParams, AssistResult, run_assist
    from papernest.services.acquire_support import AcquireRuntime
    from papernest.services.jobs import NullJob
    from tests.helpers.acquire_env import add_wanted, make_ctx, pdf_for, set_acquire

    with socket.socket() as s:
        s.bind((BIND_HOST, 0))
        port = s.getsockname()[1]
    ctx = make_ctx(small_lib_path)
    set_acquire(ctx, extension_port=port, min_interval_seconds=0, jitter_seconds=0)
    title = "Distinctive Iridium Oxide Catalyst For Acidic Water Splitting"
    w = add_wanted(ctx, DOI, title)
    dl = tmp_path / "dl"
    dl.mkdir()
    rt = AcquireRuntime(
        now=datetime.now,
        sleep=lambda s: time.sleep(min(s, 0.02)),
        random=lambda: 0.0,
        open_url=lambda u: None,
    )
    box: dict[str, AssistResult] = {}
    params = AssistParams(wanted_ids=[w.id], watch_dir=str(dl), timeout_minutes=1)
    t = threading.Thread(
        target=lambda: box.update(r=run_assist(ctx, params, NullJob(), runtime=rt, token=TOKEN))
    )
    t.start()
    base = f"http://{BIND_HOST}:{port}"
    hdr = {"Origin": ORIGIN, "Authorization": f"Bearer {TOKEN}"}
    with httpx.Client(base_url=base, trust_env=False, timeout=10) as c:
        for _ in range(200):  # 接收端在任务线程里启动
            try:
                info = c.get("/v1/session", headers=hdr)
                break
            except httpx.TransportError:
                time.sleep(0.05)
        else:
            raise AssertionError("接收端没有启动")
        assert info.json()["items"] == [{"doi": DOI, "state": "pending"}]
        assert c.post("/v1/claim", json={"doi": DOI, "host": "h.test"}, headers=hdr).json() == {
            "go": True
        }
        h = {
            **hdr,
            "X-PaperNest-Doi": DOI,
            "X-PaperNest-Method": "meta",
            "X-PaperNest-Host": "p.test",
        }
        resp = c.post("/v1/pdf", content=pdf_for(DOI, title), headers=h)
        assert resp.json() == {"result": "caught"}
    t.join(timeout=30)
    assert not t.is_alive()
    res = box["r"]
    assert res.caught == 1 and res.items[0].via == "extension" and res.extension_used
    with pytest.raises(httpx.TransportError):  # 任务结束，端口已关
        httpx.get(f"{base}/v1/session", headers=hdr, trust_env=False, timeout=10)


# ---- 自动登录端点（规格 08c 第 4.2 节、第 8.2 节） ----

LOGIN_PATHS = ("/v1/login/begin", "/v1/login/credentials", "/v1/login/result")
LOGIN_BODIES: dict[str, dict[str, Any]] = {
    "/v1/login/begin": {"doi": DOI, "host": "pubs.example.test", "landing": "https://x.test/a"},
    "/v1/login/credentials": {"doi": DOI, "auth_host": "auth.example.edu.cn"},
    "/v1/login/result": {"doi": DOI, "outcome": "ok"},
}


@pytest.mark.parametrize("path", LOGIN_PATHS)
def test_login_endpoints_run_the_32_checks(rig: Rig, path: str) -> None:
    body = LOGIN_BODIES[path]
    assert rig.post(path, body, Host="evil.example").status_code == 421
    assert rig.post(path, body, Origin="https://evil.example").status_code == 403
    assert rig.post(path, body, Authorization="Bearer wrong").status_code == 401
    assert rig.post(path, body, Authorization=None).status_code == 401
    assert rig.get(path).status_code == 405
    assert rig.post(path, {**body, "doi": "10.5555/other"}).status_code == 409
    assert rig.post(path, {**body, "extra": 1}).status_code == 400
    assert rig.handler.calls == []


def test_login_begin_responses(rig: Rig) -> None:
    path = "/v1/login/begin"
    assert rig.post(path, LOGIN_BODIES[path]).json() == {
        "go": True,
        "sso_url": "https://sso.example.test/x",
    }
    rig.handler.begin_result = LoginDecision(go=False, wait=True, retry_after_s=30)
    assert rig.post(path, LOGIN_BODIES[path]).json() == {
        "go": False,
        "wait": True,
        "retry_after_s": 30,
    }
    rig.handler.begin_result = LoginDecision(go=False, stop="login_failed")
    assert rig.post(path, LOGIN_BODIES[path]).json() == {"go": False, "stop": "login_failed"}


def test_login_credentials_no_store_and_409_without_reason(rig: Rig) -> None:
    path = "/v1/login/credentials"
    resp = rig.post(path, LOGIN_BODIES[path])
    assert resp.status_code == 200 and resp.headers["Cache-Control"] == "no-store"
    body = resp.json()
    assert body["username"] == "fakeuser-zz9" and body["password"] == "fake-pw-zz9"
    assert body["selectors"]["submit_mode"] == "auto" and body["selectors"]["form_wait_ms"] == 10000
    assert body["second_factor_markers"] == ["x"] and body["error_markers"] == []
    rig.handler.cred_result = None
    resp = rig.post(path, LOGIN_BODIES[path])
    assert resp.status_code == 409 and err(resp) == "not_in_session"
    assert resp.headers["Cache-Control"] == "no-store"
    assert "fakeuser" not in resp.text


def test_login_credentials_auth_host_passed_verbatim(rig: Rig) -> None:
    path = "/v1/login/credentials"
    rig.post(path, {"doi": DOI, "auth_host": "Auth.Example.EDU.cn"})
    assert rig.handler.calls[-1] == ("login_credentials", (DOI, "Auth.Example.EDU.cn"))


def test_other_endpoints_have_no_cache_control(rig: Rig) -> None:
    assert "Cache-Control" not in rig.get("/v1/session").headers


def test_login_result_validation(rig: Rig) -> None:
    path = "/v1/login/result"
    for bad in ({"doi": DOI, "outcome": "weird"}, {"doi": DOI}, {"doi": DOI, "outcome": 1}):
        assert rig.post(path, bad).status_code == 400
    ok = rig.post(path, {"doi": DOI, "outcome": "failed", "detail": "pw=secret-xyz"})
    assert ok.json() == {"ok": True}
    assert rig.handler.calls == [("login_result", (DOI, "failed"))]  # detail 不传给处理器
