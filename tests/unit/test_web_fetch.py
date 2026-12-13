"""网页抓取适配器（规格 10b 第 2 节）：全部替身，不触网。"""

from __future__ import annotations

from collections.abc import Callable, Iterator

import httpx
import pytest

from papernest.adapters.http import HttpClient
from papernest.adapters.web import HttpWebFetcher, WebFetchError, validate_web_url
from papernest.core.errors import ErrorCode, PaperNestError

PUBLIC = "93.184.216.34"
HTML = b"<html><body>hello</body></html>"


def _resolver(table: dict[str, list[str]] | None = None) -> Callable[[str], list[str]]:
    table = table or {}

    def resolve(host: str) -> list[str]:
        return table.get(host, [PUBLIC])

    return resolve


def _fetcher(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    max_page_mb: int = 10,
    table: dict[str, list[str]] | None = None,
) -> HttpWebFetcher:
    http = HttpClient(cache_dir=None, transport=httpx.MockTransport(handler))
    return HttpWebFetcher(http, max_page_mb=max_page_mb, resolver=_resolver(table))


def _ok(ctype: str = "text/html; charset=utf-8", body: bytes = HTML) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": ctype}, content=body)


def _fail(f: HttpWebFetcher, url: str) -> WebFetchError:
    with pytest.raises(WebFetchError) as ei:
        f.fetch(url)
    return ei.value


def test_fetch_ok() -> None:
    seen: list[httpx.Request] = []

    def h(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return _ok()

    page = _fetcher(h).fetch("https://example.org/a")
    assert page.status == 200 and page.body == HTML
    assert page.content_type == "text/html" and page.charset == "utf-8"
    assert page.final_url == "https://example.org/a"
    assert "PaperNest" in seen[0].headers["user-agent"]


def test_fetch_accepts_pdf_and_xhtml() -> None:
    for ct in ("application/pdf", "application/xhtml+xml"):
        page = _fetcher(lambda r, ct=ct: _ok(ct)).fetch("https://example.org/x")
        assert page.content_type == ct and page.charset is None


def test_redirect_chain() -> None:
    def h(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/a":
            return httpx.Response(301, headers={"location": "/b"})
        if path == "/b":
            return httpx.Response(302, headers={"location": "https://example.com/c"})
        return _ok()

    page = _fetcher(h).fetch("https://example.org/a")
    assert page.final_url == "https://example.com/c"


def test_five_redirects_ok_six_fail() -> None:
    def make(n: int) -> Callable[[httpx.Request], httpx.Response]:
        def h(req: httpx.Request) -> httpx.Response:
            i = int(req.url.path.strip("/") or 0)
            if i < n:
                return httpx.Response(302, headers={"location": f"/{i + 1}"})
            return _ok()

        return h

    assert _fetcher(make(5)).fetch("https://example.org/0").final_url.endswith("/5")
    assert _fail(_fetcher(make(6)), "https://example.org/0").reason == "too_many_redirects"


def test_oversize_streaming_abort() -> None:
    yielded = 0

    def body() -> Iterator[bytes]:
        nonlocal yielded
        for _ in range(10):
            yielded += 1
            yield b"x" * (600 * 1024)

    def h(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html"}, content=body())

    err = _fail(_fetcher(h, max_page_mb=1), "https://example.org/big")
    assert err.reason == "too_large"
    assert yielded <= 3  # 超限后不再继续读


def test_oversize_declared_length() -> None:
    def h(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/html", "content-length": str(5 * 1024 * 1024)}
        )

    assert _fail(_fetcher(h, max_page_mb=1), "https://example.org/").reason == "too_large"


def test_unsupported_content() -> None:
    err = _fail(_fetcher(lambda r: _ok("image/png")), "https://example.org/a.png")
    assert err.reason == "unsupported_content"
    assert _fail(_fetcher(lambda r: httpx.Response(200)), "https://example.org/").reason == (
        "unsupported_content"
    )


@pytest.mark.parametrize("code", [403, 404, 500, 503])
def test_http_status(code: int) -> None:
    err = _fail(_fetcher(lambda r: httpx.Response(code)), "https://example.org/")
    assert err.reason == "http_status" and err.status == code
    assert str(code) in err.message


def test_redirect_without_location_is_status_error() -> None:
    err = _fail(_fetcher(lambda r: httpx.Response(302)), "https://example.org/")
    assert err.reason == "http_status" and err.status == 302


def test_network_error() -> None:
    def h(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    assert _fail(_fetcher(h), "https://example.org/").reason == "network_error"

    def t(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    assert _fail(_fetcher(t), "https://example.org/").reason == "network_error"


def test_resolve_failure_is_network_error() -> None:
    def bad(host: str) -> list[str]:
        raise OSError("no such host")

    http = HttpClient(cache_dir=None, transport=httpx.MockTransport(lambda r: _ok()))
    f = HttpWebFetcher(http, resolver=bad)
    assert _fail(f, "https://nonexistent.example.org/").reason == "network_error"


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/x",
        "http://LOCALHOST:8765/api",
        "http://foo.localhost/",
        "http://127.0.0.1:8765/",
        "http://127.1.2.3/",
        "http://10.0.0.5/",
        "http://172.16.3.4/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data",
        "http://0.0.0.0/",
        "http://100.64.0.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[fe80::1]/",
        "http://[fd00::1]/",
    ],
)
def test_blocked_literal_addresses(url: str) -> None:
    called = False

    def h(req: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return _ok()

    assert _fail(_fetcher(h), url).reason == "blocked_address"
    assert not called  # 检查先于连接


def test_blocked_by_resolution() -> None:
    f = _fetcher(lambda r: _ok(), table={"intranet.example.org": ["10.1.2.3"]})
    assert _fail(f, "https://intranet.example.org/").reason == "blocked_address"
    # 多个解析结果中任一落在内网即拒绝
    f2 = _fetcher(lambda r: _ok(), table={"mixed.example.org": [PUBLIC, "192.168.0.9"]})
    assert _fail(f2, "https://mixed.example.org/").reason == "blocked_address"
    f3 = _fetcher(lambda r: _ok(), table={"v6.example.org": ["::1"]})
    assert _fail(f3, "https://v6.example.org/").reason == "blocked_address"


def test_proxy_fake_ip_resolution_allowed() -> None:
    # 代理 fake-ip 模式：域名解析到 198.18.0.0/15，应放行
    f = _fetcher(lambda r: _ok(), table={"docs.example.org": ["198.18.0.68"]})
    assert f.fetch("https://docs.example.org/").status == 200
    f2 = _fetcher(lambda r: _ok(), table={"b.example.org": ["198.19.255.1"]})
    assert f2.fetch("https://b.example.org/").status == 200
    # 字面 IP 不豁免；fake-ip 与真实内网混合仍拒绝
    assert _fail(_fetcher(lambda r: _ok()), "http://198.18.0.1/").reason == "blocked_address"
    f3 = _fetcher(lambda r: _ok(), table={"m.example.org": ["198.18.0.9", "10.0.0.1"]})
    assert _fail(f3, "https://m.example.org/").reason == "blocked_address"


def test_network_error_message_is_chinese() -> None:
    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=req)

    err = _fail(_fetcher(boom), "https://example.org/")
    assert err.reason == "network_error" and "连不上" in str(err)


def test_redirect_to_internal_is_blocked() -> None:
    hits: list[str] = []

    def h(req: httpx.Request) -> httpx.Response:
        hits.append(str(req.url))
        if req.url.host == "example.org":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8765/secret"})
        return _ok()

    assert _fail(_fetcher(h), "https://example.org/").reason == "blocked_address"
    assert hits == ["https://example.org/"]  # 内网目标没有被请求

    def h2(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://evil.example.com/"})

    f = _fetcher(h2, table={"evil.example.com": ["192.168.1.2"]})
    assert _fail(f, "https://example.org/").reason == "blocked_address"


def test_redirect_to_non_http_scheme() -> None:
    def h(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "file:///etc/passwd"})

    assert _fail(_fetcher(h), "https://example.org/").reason == "invalid_url"


@pytest.mark.parametrize("url", ["ftp://example.org/x", "file:///c:/a.html", "javascript:alert(1)"])
def test_fetch_non_http_scheme(url: str) -> None:
    assert _fail(_fetcher(lambda r: _ok()), url).reason == "invalid_url"


def test_validate_web_url() -> None:
    assert validate_web_url("  https://example.org/a ") == "https://example.org/a"
    for bad in ("ftp://example.org", "example.org/a", "", "http://", "mailto:a@b.c"):
        with pytest.raises(PaperNestError) as ei:
            validate_web_url(bad)
        assert ei.value.code == ErrorCode.INVALID_ARGUMENT
