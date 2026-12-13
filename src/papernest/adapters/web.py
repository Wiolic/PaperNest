"""网页抓取适配器（规格 10b 第 2 节）。

失败表达：`fetch` 抛 `WebFetchError`，带机器可读的 `reason` 与中文说明；服务层逐条捕获并记入计划，
不让一条失败拖垮整批。网址本身不合法（非 http/https、无主机名）由调用者用 `validate_web_url`
转成 `PaperNestError(INVALID_ARGUMENT)`。

已知限制：地址检查（解析）与实际连接之间各有一次 DNS 查询，恶意域名可在两次之间改解析结果
（DNS 重绑定）。这里不做连接级钉 IP——最保守可行的做法是每一跳都先检查再请求；
本软件只在本机用户自己的电脑上跑，抓取目标由用户给出，风险可接受。
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from datetime import datetime
from typing import Literal
from urllib.parse import urljoin, urlsplit

import httpx

from papernest.adapters.base import FetchedPage
from papernest.adapters.http import HttpClient
from papernest.core.errors import ErrorCode, PaperNestError

__all__ = [
    "ACCEPTED_TYPES",
    "MAX_REDIRECTS",
    "FailReason",
    "HttpWebFetcher",
    "WebFetchError",
    "check_address",
    "validate_web_url",
]

MAX_REDIRECTS = 5
FETCH_TIMEOUT_S = 30.0
ACCEPTED_TYPES = frozenset({"text/html", "application/xhtml+xml", "application/pdf"})
_REDIRECT_STATUS = frozenset({301, 302, 303, 307, 308})

FailReason = Literal[
    "network_error",
    "http_status",
    "blocked_address",
    "unsupported_content",
    "too_large",
    "too_many_redirects",
    "invalid_url",
]

Resolver = Callable[[str], list[str]]


class WebFetchError(Exception):
    def __init__(
        self, reason: FailReason, message: str, *, status: int | None = None, url: str = ""
    ) -> None:
        super().__init__(message)
        self.reason: FailReason = reason
        self.message = message
        self.status = status  # 仅 http_status 有
        self.url = url


def validate_web_url(url: str) -> str:
    """只允许带主机名的 http/https；返回去掉首尾空白的网址，否则抛 INVALID_ARGUMENT。"""
    s = url.strip()
    try:
        parts = urlsplit(s)
        host = parts.hostname
    except ValueError as e:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, f"网址不合法：{url!r}") from e
    if parts.scheme.lower() not in ("http", "https") or not host:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"网址不合法（只支持 http/https）：{url!r}", {"url": url}
        )
    return s


def default_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return [str(i[4][0]) for i in infos]


def _ip_blocked(raw: str) -> bool:
    try:
        ip = ipaddress.ip_address(raw.split("%", 1)[0])  # 去 IPv6 zone id
    except ValueError:
        return True  # 认不出的地址一律当不安全
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or not ip.is_global  # 共享地址段 100.64/10 等
    )


def check_address(url: str, resolve: Resolver = default_resolver) -> None:
    """主机名（或字面 IP）解析后任一结果落在本机/内网/保留网段即抛 blocked_address。"""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        host = None
    if not host:
        raise WebFetchError("invalid_url", "网址不合法", url=url)
    h = host.lower().rstrip(".")
    if h == "localhost" or h.endswith(".localhost"):
        raise WebFetchError("blocked_address", "不允许访问本机或内网地址", url=url)
    literal = True
    try:
        ipaddress.ip_address(h)
        addrs = [h]
    except ValueError:
        literal = False
        try:
            addrs = resolve(h)
        except OSError as e:
            raise WebFetchError("network_error", f"无法解析主机名 {h}", url=url) from e
    if not addrs:
        raise WebFetchError("network_error", f"无法解析主机名 {h}", url=url)
    # 代理软件的 fake-ip 模式（Clash、sing-box 等）把所有域名解析到 198.18.0.0/15，
    # 真实连接由代理按域名完成；该网段公网上不存在真实主机，所以主机名解析到这里放行。
    # 字面写 198.18.x.x 的网址不豁免。
    if any(_ip_blocked(a) and (literal or not _is_fake_ip(a)) for a in addrs):
        raise WebFetchError("blocked_address", "不允许访问本机或内网地址", url=url)


_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")


def _network_message(e: Exception) -> str:
    """把 httpx 异常类名换成用户看得懂的中文（验收时界面直接显示了 ConnectError）。"""
    if isinstance(e, httpx.TimeoutException):
        return "抓取失败：连接超时"
    if isinstance(e, httpx.ConnectError):
        return "抓取失败：连不上该网站"
    if isinstance(e, httpx.TooManyRedirects):
        return "抓取失败：重定向次数过多"
    return f"抓取失败：网络错误（{type(e).__name__}）"


def _is_fake_ip(raw: str) -> bool:
    try:
        ip = ipaddress.ip_address(raw.split("%", 1)[0])
    except ValueError:
        return False
    return isinstance(ip, ipaddress.IPv4Address) and ip in _FAKE_IP_NET


def _split_content_type(raw: str) -> tuple[str, str | None]:
    parts = [p.strip() for p in raw.split(";")]
    ctype = parts[0].lower()
    charset: str | None = None
    for p in parts[1:]:
        k, _, v = p.partition("=")
        if k.strip().lower() == "charset" and v.strip():
            charset = v.strip().strip("\"'").lower()
    return ctype, charset


class HttpWebFetcher:
    def __init__(
        self,
        http: HttpClient,
        *,
        max_page_mb: int = 10,
        resolver: Resolver = default_resolver,
        now: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._http = http
        self._max_bytes = max_page_mb * 1024 * 1024
        self._resolve = resolver
        self._now = now

    def fetch(self, url: str) -> FetchedPage:
        cur = url.strip()
        with self._http.open_plain_client(timeout=FETCH_TIMEOUT_S) as client:
            for hop in range(MAX_REDIRECTS + 1):
                # 先查 scheme 再解析主机名：非 http(s) 的重定向目标不必去做 DNS 查询
                if urlsplit(cur).scheme.lower() not in ("http", "https"):
                    raise WebFetchError("invalid_url", "只支持 http/https 网址", url=cur)
                check_address(cur, self._resolve)
                try:
                    with client.stream("GET", cur) as resp:
                        if resp.status_code in _REDIRECT_STATUS and resp.headers.get("location"):
                            if hop == MAX_REDIRECTS:
                                raise WebFetchError(
                                    "too_many_redirects",
                                    f"重定向超过 {MAX_REDIRECTS} 次",
                                    url=cur,
                                )
                            cur = urljoin(cur, resp.headers["location"])
                            continue
                        return self._read(resp, cur)
                except WebFetchError:
                    raise
                except (httpx.HTTPError, OSError, ValueError) as e:
                    raise WebFetchError("network_error", _network_message(e), url=cur) from e
        raise WebFetchError("too_many_redirects", f"重定向超过 {MAX_REDIRECTS} 次", url=cur)

    def _read(self, resp: httpx.Response, url: str) -> FetchedPage:
        status = resp.status_code
        if not 200 <= status < 300:
            raise WebFetchError("http_status", f"服务器返回状态 {status}", status=status, url=url)
        ctype, charset = _split_content_type(resp.headers.get("content-type", ""))
        if ctype not in ACCEPTED_TYPES:
            raise WebFetchError(
                "unsupported_content", f"不支持的内容类型：{ctype or '未知'}", url=url
            )
        limit = self._max_bytes
        too_large = WebFetchError(
            "too_large", f"页面超过大小上限 {limit // (1024 * 1024)} MB", url=url
        )
        declared = resp.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            raise too_large
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_bytes():
            total += len(chunk)
            if total > limit:
                raise too_large  # 流式读取，超限立即中止
            chunks.append(chunk)
        return FetchedPage(
            final_url=url,
            status=status,
            content_type=ctype,
            charset=charset,
            body=b"".join(chunks),
            fetched_at=self._now(),
        )
