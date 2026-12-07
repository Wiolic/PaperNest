"""MCP 任务工具：job_list/show/cancel/resume/wait，ingest(apply=true) 提交任务。"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import step_job
from tests.helpers.mcp_env import McpEnv, make_env
from tests.helpers.minipdf import write_pdf

TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}


@pytest.fixture
def env(small_lib_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[McpEnv]:
    step_job.install(monkeypatch)
    e = make_env(small_lib_path)
    yield e
    e.runner.shutdown(wait=False)
    e.ctx.close()


def submit(env: McpEnv, **params: Any) -> str:
    return str(env.runner.submit(step_job.KIND, params))


def test_wait_until_succeeded(env: McpEnv) -> None:
    job_id = submit(env, steps=3)
    res = env.ok("job_wait", job_id=job_id, timeout_seconds=15)
    assert res["finished"] is True and res["timed_out"] is False
    assert res["status"] == "succeeded" and res["result"] == {"steps": 3}
    assert res["progress"] == {"done": 3, "total": 3, "message": "step 3"}
    assert [x["text"] for x in res["logs"]] == ["step 1", "step 2", "step 3"]
    assert res["next_log_after"] == res["logs"][-1]["seq"]
    # 从上次的位置继续：没有新日志，状态不变
    again = env.ok("job_wait", job_id=job_id, log_after=res["next_log_after"])
    assert again["logs"] == [] and again["next_log_after"] == res["next_log_after"]


def test_show_and_wait_carry_live(env: McpEnv) -> None:
    job_id = submit(env, steps=2, live=True)
    res = env.ok("job_wait", job_id=job_id, timeout_seconds=15)
    assert res["live"] == {"kind": step_job.KIND, "step": 2}
    shown = env.ok("job_show", job_id=job_id)
    assert shown["job"]["live"] == {"kind": step_job.KIND, "step": 2}
    plain = submit(env, steps=1)
    assert env.ok("job_wait", job_id=plain, timeout_seconds=15)["live"] is None


def test_wait_terminal_failure(env: McpEnv) -> None:
    job_id = submit(env, steps=1, fail=True)
    res = env.ok("job_wait", job_id=job_id, timeout_seconds=15)
    assert res["status"] == "failed" and res["finished"] is True
    assert res["error"]["code"] == "external_service" and res["result"] is None


def test_wait_timeout_then_cancel(env: McpEnv) -> None:
    job_id = submit(env, hold=True)
    t0 = time.monotonic()
    res = env.ok("job_wait", job_id=job_id, timeout_seconds=0.5)
    assert 0.4 <= time.monotonic() - t0 < 10
    assert res["timed_out"] is True and res["finished"] is False
    assert res["status"] in ("queued", "running") and res["result"] is None

    preview = env.ok("job_cancel", job_id=job_id)
    assert preview["applied"] is False and preview["can_cancel"] is True
    assert env.ok("job_show", job_id=job_id)["job"]["status"] in ("queued", "running")

    done = env.ok("job_cancel", job_id=job_id, apply=True)
    assert done["applied"] is True and done["requested"] is True
    final = env.ok("job_wait", job_id=job_id, timeout_seconds=15)
    assert final["status"] == "cancelled" and final["finished"] is True

    # 已结束：预览说无需取消，apply 也不报错
    assert env.ok("job_cancel", job_id=job_id)["can_cancel"] is False
    assert env.ok("job_cancel", job_id=job_id, apply=True)["requested"] is False


def test_timeout_is_clamped_not_rejected(env: McpEnv) -> None:
    job_id = submit(env, steps=1)
    res = env.ok("job_wait", job_id=job_id, timeout_seconds=-5)
    assert res["job_id"] == job_id  # 负数当 0：立刻返回当前状态，不报错


def test_job_list_show_with_logs(env: McpEnv) -> None:
    ok = submit(env, steps=2)
    env.ok("job_wait", job_id=ok, timeout_seconds=15)
    bad = submit(env, steps=1, fail=True)
    env.ok("job_wait", job_id=bad, timeout_seconds=15)

    assert {j["id"] for j in env.ok("job_list")["items"]} == {ok, bad}
    assert [j["id"] for j in env.ok("job_list", status="failed")["items"]] == [bad]
    assert len(env.ok("job_list", limit=1)["items"]) == 1

    shown = env.ok("job_show", job_id=ok)
    assert shown["job"]["result"] == {"steps": 2} and "logs" not in shown
    with_logs = env.ok("job_show", job_id=ok, log_after=0)
    assert [x["text"] for x in with_logs["logs"]] == ["step 1", "step 2"]
    seq = with_logs["logs"][0]["seq"]
    assert [x["text"] for x in env.ok("job_show", job_id=ok, log_after=seq)["logs"]] == ["step 2"]


def test_resume_failed_job(env: McpEnv) -> None:
    bad = submit(env, steps=1, fail=True)
    env.ok("job_wait", job_id=bad, timeout_seconds=15)
    res = env.ok("job_resume", job_id=bad)
    assert res["status"] == "queued" and res["resumed_from"] == bad and res["job_id"] != bad
    assert env.ok("job_wait", job_id=res["job_id"], timeout_seconds=15)["finished"] is True

    ok = submit(env, steps=1)
    env.ok("job_wait", job_id=ok, timeout_seconds=15)
    assert env.err("job_resume", job_id=ok)["code"] == "invalid_argument"  # 成功的任务不能续
    assert env.err("job_resume", job_id="nope")["code"] == "job_not_found"


def test_ingest_apply_submits_job(env: McpEnv, tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "paper.pdf", ["hello"])
    env.ok("inbox_add", paths=[str(pdf)])
    res = env.ok("ingest", apply=True, limit=1)
    assert res["applied"] is True and res["status"] == "queued"
    final = env.ok("job_wait", job_id=res["job_id"], timeout_seconds=30)
    # offline 上下文没有 LLM：任务应以结构化错误或结果收尾，而不是挂住
    assert final["finished"] is True and final["kind"] == "ingest"
    assert final["status"] in TERMINAL
    assert env.ok("job_show", job_id=res["job_id"])["job"]["params"]["limit"] == 1
