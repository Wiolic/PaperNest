"""共享 HTTP 客户端：User-Agent、按主机限速、重试、磁盘缓存（规格 04 第 3.1 节）。"""

from __future__ import annotations

import contextlib
import hashlib
import json
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from papernest import __version__
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import atomic_write

DEFAULT_INTERVALS: dict[str, float] = {
    "api.crossref.org": 0.2,
    "api.openalex.org": 0.15,
    "api.unpaywall.org": 0.2,
}
_RETRY_STATUS = {429, 502, 503, 504}
_BACKOFF = (1.0, 2.0, 4.0)
_MAX_WAIT = 60.0
_CACHE_STATUS = {200, 404}
# 联系邮箱不进缓存键、也不落盘
_PRIVATE_PARAMS = frozenset({"mailto", "email"})


class HttpResult(BaseModel):
    status: int
    data: Any = None
    from_cache: bool = False


def _retry_after(resp: httpx.Response) -> float:
    raw = resp.headers.get("Retry-After")
    if not raw:
        return 0.0
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 0.0


class HttpClient:
    def __init__(
        self,
        *,
        cache_dir: Path | None,
        contact_email: str = "",
        min_interval: dict[str, float] | None = None,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cache_dir = cache_dir
        ua = f"PaperNest/{__version__} (+https://github.com/Wiolic/PaperNest)"
        if contact_email:
            ua += f"; mailto:{contact_email}"
        self.user_agent = ua
        self._intervals = dict(DEFAULT_INTERVALS)
        if min_interval:
            self._intervals.update(min_interval)
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._last: dict[str, float] = {}
        self._transport = transport
        self._client = httpx.Client(
            headers={"User-Agent": ua},
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
        )

    # ---- 限速 ----

    def _throttle(self, host: str) -> None:
        interval = self._intervals.get(host, 0.0)
        if interval <= 0:
            return
        with self._lock:
            now = self._clock()
            last = self._last.get(host)
            if last is not None and now - last < interval:
                self._sleep(interval - (now - last))
                now = self._clock()
            self._last[host] = now

    # ---- 缓存 ----

    @staticmethod
    def _cache_key(url: str, params: dict[str, str] | None) -> str:
        items = sorted((k, v) for k, v in (params or {}).items() if k not in _PRIVATE_PARAMS)
        return hashlib.sha256(json.dumps([url, items], ensure_ascii=False).encode()).hexdigest()

    def _cache_path(self, url: str, key: str) -> Path | None:
        if self.cache_dir is None:
            return None
        return self.cache_dir / urlsplit(url).netloc / key[:2] / f"{key}.json"

    def _cache_read(self, path: Path | None, ttl: timedelta) -> HttpResult | None:
        if path is None or not path.is_file():
            return None
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
            fetched = datetime.fromisoformat(obj["fetched_at"])
            if datetime.now() - fetched > ttl:
                return None
            return HttpResult(status=int(obj["status"]), data=obj["data"], from_cache=True)
        except (OSError, ValueError, KeyError, TypeError):
            return None  # 损坏当作未命中

    def _cache_write(
        self, path: Path | None, url: str, params: dict[str, str] | None, res: HttpResult
    ) -> None:
        if path is None or res.status not in _CACHE_STATUS:
            return
        clean = {k: v for k, v in (params or {}).items() if k not in _PRIVATE_PARAMS}
        obj = {
            "url": url,
            "params": clean,
            "status": res.status,
            "fetched_at": datetime.now().isoformat(),
            "data": res.data,
        }
        with contextlib.suppress(OSError):  # 缓存写失败不影响主流程
            atomic_write(path, json.dumps(obj, ensure_ascii=False))

    # ---- 请求 ----

    def _request(self, url: str, params: dict[str, str] | None) -> httpx.Response:
        host = urlsplit(url).netloc
        last_status: int | None = None
        for attempt in range(len(_BACKOFF) + 1):
            self._throttle(host)
            wait = 0.0
            try:
                resp = self._client.get(url, params=params)
            except (httpx.TransportError, httpx.TimeoutException):
                resp = None
            if resp is not None:
                last_status = resp.status_code
                if resp.status_code not in _RETRY_STATUS:
                    return resp
                wait = _retry_after(resp)
            if attempt == len(_BACKOFF):
                break
            self._sleep(min(_MAX_WAIT, max(_BACKOFF[attempt], wait)))
        raise PaperNestError(
            ErrorCode.EXTERNAL_SERVICE,
            f"访问 {host} 失败（重试后仍无响应或被限流）",
            {"host": host, "status": last_status},
        )

    def get_json(
        self,
        url: str,
        params: dict[str, str] | None = None,
        *,
        cache_ttl: timedelta | None = None,
    ) -> HttpResult:
        key = self._cache_key(url, params)
        path = self._cache_path(url, key) if cache_ttl is not None else None
        if cache_ttl is not None:
            hit = self._cache_read(path, cache_ttl)
            if hit is not None:
                return hit
        resp = self._request(url, params)
        host = urlsplit(url).netloc
        if resp.status_code == 404:
            res = HttpResult(status=404, data=None)
        elif 200 <= resp.status_code < 300:
            try:
                res = HttpResult(status=resp.status_code, data=resp.json())
            except ValueError as e:
                raise PaperNestError(
                    ErrorCode.EXTERNAL_SERVICE,
                    f"{host} 返回了无法解析的内容",
                    {"host": host, "status": resp.status_code},
                ) from e
        else:
            raise PaperNestError(
                ErrorCode.EXTERNAL_SERVICE,
                f"{host} 返回错误状态 {resp.status_code}",
                {"host": host, "status": resp.status_code},
            )
        if cache_ttl is not None:
            self._cache_write(path, url, params, res)
        return res

    def get_bytes(self, url: str, *, max_bytes: int) -> HttpResult:
        """阶段 8 下载用；超过 max_bytes 报错。data 为 bytes。"""
        host = urlsplit(url).netloc
        resp = self._request(url, None)
        if resp.status_code == 404:
            return HttpResult(status=404, data=None)
        if not 200 <= resp.status_code < 300:
            raise PaperNestError(
                ErrorCode.EXTERNAL_SERVICE,
                f"{host} 返回错误状态 {resp.status_code}",
                {"host": host, "status": resp.status_code},
            )
        if len(resp.content) > max_bytes:
            raise PaperNestError(
                ErrorCode.EXTERNAL_SERVICE,
                f"文件超过大小上限 {max_bytes} 字节",
                {"host": host, "status": resp.status_code},
            )
        return HttpResult(status=resp.status_code, data=resp.content)

    def open_plain_client(self, *, timeout: float) -> httpx.Client:
        """不跟随重定向、不进缓存、不限速的客户端，沿用 User-Agent 与（测试用）transport。

        网页抓取（adapters/web）要逐跳检查地址，所以不能用上面的 follow_redirects 客户端。
        """
        return httpx.Client(
            headers={"User-Agent": self.user_agent},
            timeout=timeout,
            transport=self._transport,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._client.close()
