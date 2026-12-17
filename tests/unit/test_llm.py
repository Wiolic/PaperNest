from __future__ import annotations

import json
import logging
import threading
import time

import httpx
import pytest
from pydantic import BaseModel

from papernest.adapters.base import UsageRecord, cancel_check
from papernest.adapters.llm import LLMOutputError, OpenAICompatLLM
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import LlmCfg
from tests.helpers.fake_llm import FakeOpenAITransport, Reply

FAKE_KEY = "sk-test-SECRETKEY-98765"


class Out(BaseModel):
    answer: str
    n: int


GOOD = json.dumps({"answer": "ok", "n": 1})


def make(
    replies: list[Reply | str],
    *,
    sink: list[UsageRecord] | None = None,
    sleeps: list[float] | None = None,
    cfg: LlmCfg | None = None,
    on_request=None,  # type: ignore[no-untyped-def]
) -> tuple[OpenAICompatLLM, FakeOpenAITransport]:
    tr = FakeOpenAITransport(replies, on_request)
    llm = OpenAICompatLLM(
        cfg or LlmCfg(base_url="https://llm.example.org/v1"),
        FAKE_KEY,
        usage_sink=sink.append if sink is not None else None,
        http_client=httpx.Client(transport=tr),
        sleep=(sleeps.append if sleeps is not None else lambda s: None),
    )
    return llm, tr


def test_basic_json_and_params() -> None:
    llm, tr = make([GOOD])
    out = llm.complete_json("extract", "sys", "usr", Out)
    assert out == Out(answer="ok", n=1)
    body = tr.bodies[0]
    assert body["model"] == LlmCfg().model_extract and body["temperature"] == 0
    assert body["response_format"] == {"type": "json_object"}
    assert "reasoning_effort" not in body
    assert [m["role"] for m in body["messages"]] == ["system", "user"]


def test_tier_selects_model() -> None:
    llm, tr = make(["hi"])
    llm.complete_text("summarize", "s", "u")
    assert tr.bodies[0]["model"] == LlmCfg().model_summarize
    assert "response_format" not in tr.bodies[0]


def test_fence_stripped() -> None:
    llm, _ = make([f"```json\n{GOOD}\n```"])
    assert llm.complete_json("extract", "s", "u", Out).n == 1


def test_llm_retry_ratelimit_and_output_validation() -> None:
    sleeps: list[float] = []
    llm, tr = make(
        [Reply(status=429, headers={"retry-after": "9"}), Reply(status=503), GOOD],
        sleeps=sleeps,
    )
    assert llm.complete_json("extract", "s", "u", Out).answer == "ok"
    assert sleeps == [9.0, 4.0]
    assert len(tr.bodies) == 3
    # 重试用尽
    sleeps2: list[float] = []
    llm2, tr2 = make([Reply(status=500)], sleeps=sleeps2)
    with pytest.raises(PaperNestError) as ei:
        llm2.complete_json("extract", "s", "u", Out)
    assert ei.value.code == ErrorCode.EXTERNAL_SERVICE and ei.value.details["status"] == 500
    assert sleeps2 == [2.0, 4.0, 8.0, 16.0] and len(tr2.bodies) == 5


def test_repair_retry_succeeds() -> None:
    sink: list[UsageRecord] = []
    llm, tr = make(['{"answer": "x"}', GOOD], sink=sink)
    assert llm.complete_json("extract", "s", "u", Out).n == 1
    msgs = tr.bodies[1]["messages"]
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "user"]
    assert msgs[2]["content"] == '{"answer": "x"}'
    assert msgs[3]["content"].startswith("上一次输出不合法：")
    assert len(sink) == 2  # 修复重试也计用量


def test_repair_retry_still_invalid() -> None:
    llm, tr = make(["not json", "still {not json"])
    with pytest.raises(LLMOutputError) as ei:
        llm.complete_json("extract", "s", "u", Out)
    e = ei.value
    assert e.code == ErrorCode.LLM_OUTPUT_INVALID
    assert len(e.details["errors"]) == 2 and e.details["raw_excerpt"] == "still {not json"
    assert len(tr.bodies) == 2


def test_finish_reason_length_is_failure() -> None:
    llm, tr = make([Reply(content=GOOD, finish_reason="length"), GOOD])
    assert llm.complete_json("extract", "s", "u", Out).n == 1
    assert len(tr.bodies) == 2
    llm2, _ = make([Reply(content=GOOD, finish_reason="length")])
    with pytest.raises(LLMOutputError):
        llm2.complete_json("extract", "s", "u", Out)


def test_401_is_credentials_invalid_not_retried() -> None:
    llm, tr = make([Reply(status=401)])
    with pytest.raises(PaperNestError) as ei:
        llm.complete_json("extract", "s", "u", Out)
    assert ei.value.code == ErrorCode.CREDENTIALS_INVALID and len(tr.bodies) == 1


def test_other_4xx_external_not_retried() -> None:
    llm, tr = make([Reply(status=400)])
    with pytest.raises(PaperNestError) as ei:
        llm.complete_text("extract", "s", "u")
    assert ei.value.code == ErrorCode.EXTERNAL_SERVICE and len(tr.bodies) == 1


def test_connection_error_retried() -> None:
    calls = {"n": 0}

    def boom(request: httpx.Request) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("x", request=request)

    llm, _ = make(["fine"], on_request=boom)
    assert llm.complete_text("extract", "s", "u") == "fine"


def test_complete_text_empty_retried_once() -> None:
    llm, tr = make(["", "answer"])
    assert llm.complete_text("extract", "s", "u") == "answer"
    llm2, _ = make(["", "  "])
    with pytest.raises(LLMOutputError):
        llm2.complete_text("extract", "s", "u")


def test_concurrency_limit() -> None:
    state = {"now": 0, "peak": 0}
    lock = threading.Lock()

    def slow(request: httpx.Request) -> None:
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.05)
        with lock:
            state["now"] -= 1

    llm, _ = make(
        ["x"], cfg=LlmCfg(base_url="https://llm.example.org/v1", max_concurrency=2), on_request=slow
    )
    ts = [threading.Thread(target=llm.complete_text, args=("extract", "s", "u")) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert state["peak"] == 2


def test_usage_recorded_and_sink_errors_swallowed(caplog: pytest.LogCaptureFixture) -> None:
    sink: list[UsageRecord] = []
    llm, _ = make(["a"], sink=sink)
    llm.complete_text("summarize", "s", "u", job_id="job1")
    r = sink[0]
    assert (r.tier, r.prompt_tokens, r.completion_tokens, r.job_id) == ("summarize", 10, 5, "job1")
    assert r.model == LlmCfg().model_summarize

    def bad(rec: UsageRecord) -> None:
        raise RuntimeError("sink down")

    tr = FakeOpenAITransport(["a"])
    llm2 = OpenAICompatLLM(
        LlmCfg(base_url="https://llm.example.org/v1"),
        FAKE_KEY,
        usage_sink=bad,
        http_client=httpx.Client(transport=tr),
    )
    with caplog.at_level(logging.WARNING):
        assert llm2.complete_text("extract", "s", "u") == "a"
    assert "用量" in caplog.text


def test_api_key_never_leaks(caplog: pytest.LogCaptureFixture) -> None:
    scenarios: list[list[Reply | str]] = [
        [Reply(status=401)],
        [Reply(status=400)],
        [Reply(status=500)],
        ["bad", "bad"],
    ]
    with caplog.at_level(logging.DEBUG):
        for replies in scenarios:
            llm, _ = make(replies)
            assert FAKE_KEY not in repr(llm)
            with pytest.raises(PaperNestError) as ei:
                llm.complete_json("extract", "s", "u", Out)
            e = ei.value
            assert FAKE_KEY not in str(e)
            assert FAKE_KEY not in json.dumps(e.details, ensure_ascii=False)
            assert FAKE_KEY not in repr(e)
    assert FAKE_KEY not in caplog.text


def test_null_choices_is_retried_not_typeerror() -> None:
    # 某些兼容端点以 200 返回 choices=null；曾导致 'NoneType' object is not subscriptable
    null_body = Reply(raw_json={"id": "x", "object": "chat.completion", "choices": None})
    llm, tr = make([null_body, GOOD])
    assert llm.complete_json("extract", "s", "u", Out).n == 1
    assert len(tr.bodies) == 2


def test_null_choices_exhausted_is_external_service() -> None:
    null_body = Reply(raw_json={"id": "x", "object": "chat.completion", "choices": None})
    llm, _ = make([null_body])
    with pytest.raises(PaperNestError) as ei:
        llm.complete_text("extract", "s", "u")
    assert ei.value.code == ErrorCode.EXTERNAL_SERVICE


def test_events_report_repair_and_retry_reasons() -> None:
    events: list[str] = []
    null_body = Reply(raw_json={"id": "x", "object": "chat.completion", "choices": None})
    llm, tr = make([Reply(status=429), null_body, "not json", GOOD])
    assert llm.complete_json("extract", "s", "u", Out, on_event=events.append).n == 1
    assert events[0] == "重试 1：HTTP 429"
    assert events[1] == "重试 2：choices 为空"
    assert events[2].startswith("修正轮 1：JSON 解析失败")
    assert len(tr.bodies) == 4


def test_event_callback_failure_is_ignored() -> None:
    def boom(_: str) -> None:
        raise RuntimeError("x")

    llm, _ = make([Reply(status=429), GOOD])
    assert llm.complete_json("extract", "s", "u", Out, on_event=boom).n == 1


def test_backoff_wait_is_sliced_and_cancel_stops_it() -> None:
    """退避等待按 1 秒切片检查取消：取消后最多再睡一片就抛 CANCELLED，不等满 16 秒。"""
    sleeps: list[float] = []
    checks = 0

    def check() -> None:
        nonlocal checks
        checks += 1
        if checks >= 3:  # 第 3 次检查时"用户点了取消"
            raise PaperNestError(ErrorCode.CANCELLED, "已取消")

    llm, tr = make([Reply(status=503)] * 5, sleeps=sleeps)
    token = cancel_check.set(check)
    try:
        with pytest.raises(PaperNestError) as ei:
            llm.complete_json("extract", "s", "u", Out)
    finally:
        cancel_check.reset(token)
    assert ei.value.code == ErrorCode.CANCELLED
    assert sleeps == [1.0, 1.0] and len(tr.bodies) == 1  # 没有发起第二次请求


def test_backoff_without_cancel_hook_sleeps_in_one_piece() -> None:
    sleeps: list[float] = []
    llm, _ = make([Reply(status=503), GOOD], sleeps=sleeps)
    assert llm.complete_json("extract", "s", "u", Out).n == 1
    assert sleeps == [2.0]


def test_thinking_off_only_sent_to_deepseek() -> None:
    # 10g ★ 验收：DeepSeek v4 默认开思考，引文献的判断题关掉后快约 3 倍
    llm, tr = make([GOOD, GOOD], cfg=LlmCfg(base_url="https://api.deepseek.com"))
    llm.complete_json("summarize", "sys", "usr", Out, thinking=False)
    llm.complete_json("summarize", "sys", "usr", Out)
    assert tr.bodies[0]["thinking"] == {"type": "disabled"}
    assert "thinking" not in tr.bodies[1]
    # 别家兼容端点可能不认这个字段：不发
    other, tr2 = make([GOOD])
    other.complete_json("summarize", "sys", "usr", Out, thinking=False)
    assert "thinking" not in tr2.bodies[0]


def test_short_timeout_retries_immediately_without_backoff() -> None:
    # 10g ★ 验收：一批请求卡住要等满超时（30 s 以上）；快速路径给短超时，超时立刻重发
    calls = {"n": 0}

    def stall_once(request: httpx.Request) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("stalled", request=request)

    sleeps: list[float] = []
    llm, tr = make([GOOD], sleeps=sleeps, on_request=stall_once)
    out = llm.complete_json("summarize", "sys", "usr", Out, timeout=5.0)
    assert out.answer == "ok" and calls["n"] == 2 and sleeps == []
