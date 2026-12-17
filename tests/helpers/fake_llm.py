"""假 OpenAI 端点与服务层用的 ScriptedLLM（规格 04 第 10.1 节）。"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from pydantic import BaseModel

from papernest.adapters.base import M, Tier


def completion(
    content: str,
    *,
    finish_reason: str = "stop",
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 0,
        "model": "fake",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


@dataclass
class Reply:
    status: int = 200
    content: str = ""
    finish_reason: str = "stop"
    headers: dict[str, str] = field(default_factory=dict)
    raw_json: dict[str, Any] | None = None


class FakeOpenAITransport(httpx.MockTransport):
    """按调用顺序返回预置响应；`bodies` 记录每次请求的 JSON。"""

    def __init__(
        self,
        replies: list[Reply | str],
        on_request: Callable[[httpx.Request], None] | None = None,
    ) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.requests: list[httpx.Request] = []
        self._replies = [Reply(content=r) if isinstance(r, str) else r for r in replies]
        self._i = 0
        self._lock = threading.Lock()
        self._on_request = on_request
        super().__init__(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self._on_request:
            self._on_request(request)
        with self._lock:
            self.requests.append(request)
            self.bodies.append(json.loads(request.content))
            reply = self._replies[min(self._i, len(self._replies) - 1)]
            self._i += 1
        if reply.status != 200:
            return httpx.Response(
                reply.status, json={"error": {"message": "err"}}, headers=reply.headers
            )
        body = reply.raw_json or completion(reply.content, finish_reason=reply.finish_reason)
        return httpx.Response(200, json=body, headers=reply.headers)


class ScriptedLLM:
    """直接实现 LLMClient；JSON 响应按调用顺序给出（dict 或 BaseModel）。"""

    def __init__(
        self,
        json_replies: list[dict[str, Any] | BaseModel | Exception] | None = None,
        text_replies: list[str] | None = None,
    ) -> None:
        self._json = list(json_replies or [])
        self._text = list(text_replies or [])
        self.calls: list[tuple[str, Tier, str, str]] = []

    def complete_json(
        self,
        tier: Tier,
        system: str,
        user: str,
        schema: type[M],
        *,
        job_id: str | None = None,
        on_event: Callable[[str], None] | None = None,
        thinking: bool = True,
        timeout: float | None = None,
    ) -> M:
        self.calls.append(("json", tier, system, user))
        item = self._json.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, BaseModel):
            return schema.model_validate(item.model_dump())
        return schema.model_validate(item)

    def complete_text(
        self, tier: Tier, system: str, user: str, *, job_id: str | None = None
    ) -> str:
        self.calls.append(("text", tier, system, user))
        return self._text.pop(0)
