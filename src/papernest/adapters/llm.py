"""OpenAI 兼容的 LLM 客户端（规格 04 第 5 节）。

密钥卫生：api_key 只交给 SDK，不进异常消息、details、日志与 repr；
对外抛的错误只带状态码，不带 SDK 异常原文。
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any, cast

import httpx
from pydantic import ValidationError

from papernest.adapters.base import M, Tier, UsageRecord, cancel_check
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import LlmCfg

log = logging.getLogger(__name__)

_RETRY_STATUS = {429, 500, 502, 503, 504}
_BACKOFF = (2.0, 4.0, 8.0, 16.0)
_MAX_WAIT = 60.0
_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


class LLMOutputError(PaperNestError):
    def __init__(self, message: str, details: dict[str, Any]) -> None:
        super().__init__(ErrorCode.LLM_OUTPUT_INVALID, message, details)


def _strip_fence(s: str) -> str:
    s = s.strip()
    m = _FENCE_RE.match(s)
    return m.group(1).strip() if m else s


def _emit(on_event: Callable[[str], None], text: str) -> None:
    try:
        on_event(text)
    except Exception:  # 回调出错不影响主流程
        log.warning("LLM 事件回调失败", exc_info=False)


def _supports_thinking_switch(base_url: str) -> bool:
    """只有 DeepSeek 官方端点确认接受 `thinking` 字段；别家 OpenAI 兼容端点可能因未知字段报 400。"""
    return "deepseek.com" in (base_url or "").lower()


def _retry_after(headers: Any) -> float:
    try:
        return max(0.0, float(headers.get("retry-after", "")))
    except (ValueError, TypeError, AttributeError):
        return 0.0


class OpenAICompatLLM:
    def __init__(
        self,
        cfg: LlmCfg,
        api_key: str,
        *,
        usage_sink: Callable[[UsageRecord], None] | None = None,
        http_client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_retries: int = 4,
    ) -> None:
        try:
            import openai
        except ImportError as e:
            raise PaperNestError(
                ErrorCode.NOT_SUPPORTED,
                "缺少依赖 openai，请运行 `uv sync --extra llm` 安装",
                {"package": "openai"},
            ) from e
        self._openai = openai
        self._cfg = cfg
        self._client = openai.OpenAI(
            api_key=api_key,
            base_url=cfg.base_url,
            timeout=float(cfg.timeout_seconds),
            max_retries=0,
            # openai 3.x 声明的是 httpx2 的 Client 类型；运行时按鸭子类型使用
            http_client=cast(Any, http_client),
        )
        self._sink = usage_sink
        self._sleep = sleep
        self._max_retries = max_retries
        self._sem = threading.BoundedSemaphore(max(1, cfg.max_concurrency))

    def __repr__(self) -> str:
        return f"OpenAICompatLLM(base_url={self._cfg.base_url!r})"

    def _wait(self, seconds: float) -> None:
        """退避等待切成 1 秒一片，每片检查任务是否已取消（已取消则抛 CANCELLED）。"""
        check = cancel_check.get()
        if check is None:
            self._sleep(seconds)
            return
        left = seconds
        while True:
            check()
            if left <= 0:
                return
            step = min(1.0, left)
            self._sleep(step)
            left -= step

    # ---- 一次 HTTP 往返（含重试） ----

    def _model(self, tier: Tier) -> str:
        return self._cfg.model_extract if tier == "extract" else self._cfg.model_summarize

    def _record(self, tier: Tier, model: str, usage: Any, job_id: str | None) -> None:
        if self._sink is None or usage is None:
            return
        try:
            self._sink(
                UsageRecord(
                    at=datetime.now(),
                    tier=tier,
                    model=model,
                    prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
                    completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
                    job_id=job_id,
                )
            )
        except Exception:  # sink 出错不影响主流程
            log.warning("记录 LLM 用量失败", exc_info=False)

    def _chat(
        self,
        tier: Tier,
        messages: list[dict[str, str]],
        *,
        json_mode: bool,
        job_id: str | None,
        on_event: Callable[[str], None] | None = None,
        thinking: bool = True,
        timeout: float | None = None,
    ) -> tuple[str, str | None]:
        openai = self._openai
        model = self._model(tier)
        kwargs: dict[str, Any] = {"model": model, "messages": messages, "temperature": 0}
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if not thinking and _supports_thinking_switch(self._cfg.base_url):
            # DeepSeek v4 默认开思考：短判断题关掉后快约 3 倍（10g ★ 验收实测 85 s → 18 s）
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        if timeout is not None:
            kwargs["timeout"] = timeout
        last_status: int | None = None
        for attempt in range(self._max_retries + 1):
            wait = 0.0
            reason = ""
            try:
                with self._sem:
                    resp = self._client.chat.completions.create(**kwargs)
            except openai.APIStatusError as e:
                status = e.status_code
                last_status = status
                if status in (401, 403):
                    raise PaperNestError(
                        ErrorCode.CREDENTIALS_INVALID,
                        "LLM 密钥无效或无权限，请检查密钥",
                        {"status": status},
                    ) from None
                if status not in _RETRY_STATUS:
                    raise PaperNestError(
                        ErrorCode.EXTERNAL_SERVICE,
                        f"LLM 服务返回错误状态 {status}",
                        {"status": status},
                    ) from None
                wait = _retry_after(e.response.headers)
                reason = f"HTTP {status}"
            except (openai.APIConnectionError, openai.APITimeoutError):
                last_status = None
                reason = "连接失败或超时"
                if timeout is not None:
                    # 调用方要快（短超时）：卡住的请求立刻重发，不再退避等待
                    if attempt == self._max_retries:
                        break
                    if on_event is not None:
                        _emit(on_event, f"重试 {attempt + 1}：{reason}")
                    continue
            else:
                # 部分兼容端点会以 200 返回 choices 为 null/空（内容过滤、上游报错）：按可重试处理
                if not resp.choices:
                    last_status = None
                    reason = "choices 为空"
                else:
                    choice = resp.choices[0]
                    self._record(tier, model, resp.usage, job_id)
                    return choice.message.content or "", choice.finish_reason
            if attempt == self._max_retries:
                break
            if on_event is not None:
                _emit(on_event, f"重试 {attempt + 1}：{reason}")
            base = _BACKOFF[min(attempt, len(_BACKOFF) - 1)]
            self._wait(min(_MAX_WAIT, max(base, wait)))
        raise PaperNestError(
            ErrorCode.EXTERNAL_SERVICE,
            "LLM 服务多次重试后仍失败（限流、超时或服务端错误）",
            {"status": last_status},
        )

    # ---- 对外接口 ----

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
        """`thinking=False`：要求关闭模型的思考模式（只对认得这个开关的端点发送）。

        `timeout`：单次请求的超时（秒），覆盖配置里的；给了就表示要快，超时后立刻重发。
        """
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        errors: list[str] = []
        raw = ""
        for round_no in range(2):
            raw, finish = self._chat(
                tier,
                messages,
                json_mode=True,
                job_id=job_id,
                on_event=on_event,
                thinking=thinking,
                timeout=timeout,
            )
            problem: str | None = None
            if finish == "length":
                problem = "输出被截断（超过长度上限）"
            else:
                try:
                    return schema.model_validate(json.loads(_strip_fence(raw)))
                except json.JSONDecodeError as e:
                    problem = f"JSON 解析失败：{e}"
                except ValidationError as e:
                    problem = f"字段校验失败：{e}"
            errors.append(problem)
            if round_no == 0:
                if on_event is not None:
                    _emit(on_event, f"修正轮 1：{problem[:300]}")
                messages = [
                    *messages,
                    {"role": "assistant", "content": raw},
                    {
                        "role": "user",
                        "content": f"上一次输出不合法：{problem[:1500]}。"
                        "只输出修正后的完整 JSON 对象。",
                    },
                ]
        raise LLMOutputError(
            "LLM 输出不符合要求的格式",
            {"errors": errors, "raw_excerpt": raw[:2000]},
        )

    def complete_text(
        self, tier: Tier, system: str, user: str, *, job_id: str | None = None
    ) -> str:
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        errors: list[str] = []
        raw = ""
        for _ in range(2):
            raw, _ = self._chat(tier, messages, json_mode=False, job_id=job_id)
            if raw.strip():
                return raw
            errors.append("输出为空")
        raise LLMOutputError(
            "LLM 没有给出可用的文本输出", {"errors": errors, "raw_excerpt": raw[:2000]}
        )
