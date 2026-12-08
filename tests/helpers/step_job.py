"""测试用任务种类 `test_steps`：分步推进度与日志，可被测试代码逐步放行、失败或一直等待。"""

from __future__ import annotations

import threading
import time

import pytest
from pydantic import BaseModel

from papernest.adapters.base import cancel_check
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services import jobs
from papernest.services.context import ServiceContext
from papernest.services.jobs import JobHandle, JobKind

KIND = "test_steps"
# 按 gate 名字登记的"放行"事件：第 i 步结束后等 GATES[gate][i-1]；测试里逐个 set()
GATES: dict[str, list[threading.Event]] = {}


class StepParams(BaseModel):
    steps: int = 3
    gate: str | None = None
    fail: bool = False  # 做完全部步骤后失败
    hold: bool = False  # 不做步骤，一直等到被取消（最多 15 秒）
    backoff: bool = False  # 模拟 LLM 退避等待：只通过适配器的 cancel_check 感知取消
    live: bool = False  # 每步写一个 live 快照 {"kind": "test_steps", "step": i}


class StepResult(BaseModel):
    steps: int


def run_steps(ctx: ServiceContext, p: StepParams, job: JobHandle) -> StepResult:
    if p.backoff:
        check = cancel_check.get()
        assert check is not None, "任务执行器没有设置 cancel_check"
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            check()
            time.sleep(0.02)
        return StepResult(steps=0)
    if p.hold:
        job.log("holding")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            job.check_cancelled()
            time.sleep(0.02)
        return StepResult(steps=0)
    gates = GATES.get(p.gate or "", [])
    for i in range(1, p.steps + 1):
        job.check_cancelled()
        job.log(f"step {i}")
        if p.live:
            job.snapshot({"kind": KIND, "step": i})
        job.progress(i, p.steps, f"step {i}")
        if i <= len(gates):
            assert gates[i - 1].wait(15), f"gate {i} never opened"
    if p.fail:
        raise PaperNestError(ErrorCode.EXTERNAL_SERVICE, "boom", {"step": p.steps})
    return StepResult(steps=p.steps)


def install(monkeypatch: pytest.MonkeyPatch) -> None:
    """登记测试任务种类；monkeypatch 结束时自动撤销，不污染别的测试。"""
    monkeypatch.setitem(
        jobs._REGISTRY,  # pyright: ignore[reportPrivateUsage]
        KIND,
        JobKind(name=KIND, params_model=StepParams, fn=run_steps, resumable=True),
    )


def make_gate(name: str, steps: int = 3) -> list[threading.Event]:
    GATES[name] = [threading.Event() for _ in range(steps)]
    return GATES[name]
