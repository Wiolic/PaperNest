"""按回放文件构造 httpx.MockTransport；未匹配的请求让测试失败（规格 04 第 10.1 节）。"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

HTTP_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "http"
_IGNORED = {"mailto", "email"}


def _norm(params: dict[str, Any] | None) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((k, str(v)) for k, v in (params or {}).items() if k not in _IGNORED))


class ReplayTransport(httpx.MockTransport):
    """记录收到的请求（`requests`），便于断言 User-Agent、次数等。"""

    def __init__(self, entries: list[dict[str, Any]]) -> None:
        self.entries = entries
        self.requests: list[httpx.Request] = []
        super().__init__(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url.copy_with(query=None))
        got = _norm(dict(request.url.params))
        for e in self.entries:
            r = e["request"]
            if (
                r.get("method", "GET") == request.method
                and r["url"] == url
                and _norm(r.get("params")) == got
            ):
                resp = e["response"]
                headers = resp.get("headers") or {}
                if "json" in resp:
                    return httpx.Response(resp["status"], json=resp["json"], headers=headers)
                return httpx.Response(resp["status"], text=resp.get("text", ""), headers=headers)
        raise AssertionError(f"回放数据里没有匹配的请求：{request.method} {request.url}")


def load_replay(name: str) -> ReplayTransport:
    path = HTTP_FIXTURES / f"{name}.json"
    return ReplayTransport(json.loads(path.read_text(encoding="utf-8")))


class SequenceTransport(httpx.MockTransport):
    """按调用顺序返回预置响应（重试、限流测试）；响应可以是函数。"""

    def __init__(
        self, responses: list[httpx.Response | Callable[[httpx.Request], httpx.Response]]
    ) -> None:
        self.requests: list[httpx.Request] = []
        self._it = iter(responses)
        super().__init__(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        nxt = next(self._it)
        return nxt(request) if callable(nxt) else nxt
