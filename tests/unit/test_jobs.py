"""任务框架：StateJob、执行器、run_foreground、中断恢复（规格 05 第 2 节）。"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from pydantic import BaseModel

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import JobRecord
from papernest.services.context import ServiceContext
from papernest.services.jobs import (
    ConsoleJob,
    JobHandle,
    JobKind,
    JobRunner,
    StateJob,
    get_kind,
    register,
    run_foreground,
    scrub,
    scrub_text,
)

FAKE_KEY = "sk-TESTSECRET1234567890abcdef"


class DemoParams(BaseModel):
    n: int = 3
    mode: str = "ok"


class DemoResult(BaseModel):
    total: int


class Gate:
    """让测试控制任务函数的推进。"""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()


GATE = Gate()


def demo_fn(ctx: ServiceContext, params: DemoParams, job: JobHandle) -> DemoResult:
    if params.mode == "ok":
        for i in range(1, params.n + 1):
            job.check_cancelled()
            job.progress(i, params.n, f"第 {i} 项")
        job.log("完成")
        return DemoResult(total=params.n)
    if params.mode == "fail":
        raise PaperNestError(
            ErrorCode.EXTERNAL_SERVICE,
            f"上游失败 api_key={FAKE_KEY}",
            {"url": "http://x/?k=1", "key": FAKE_KEY, "path": Path("a/b")},
        )
    if params.mode == "boom":
        raise RuntimeError(f"炸了 Authorization: Bearer {FAKE_KEY}")
    if params.mode == "wait":
        GATE.started.set()
        while True:
            job.check_cancelled()
            if GATE.release.wait(0.02):
                return DemoResult(total=-1)
    if params.mode == "block":
        GATE.started.set()
        GATE.release.wait(10)
        return DemoResult(total=0)
    raise AssertionError(params.mode)


@pytest.fixture(autouse=True)
def _kinds() -> Iterator[None]:
    GATE.started.clear()
    GATE.release.clear()
    register(JobKind("demo", DemoParams, demo_fn, resumable=True))
    register(JobKind("demo_once", DemoParams, demo_fn, resumable=False))
    yield
    GATE.release.set()


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    yield c
    c.close()


@pytest.fixture
def runner(small_lib_path: Path) -> Iterator[JobRunner]:
    r = JobRunner(lambda: ServiceContext.open(small_lib_path), max_workers=2)
    yield r
    GATE.release.set()
    r.shutdown(wait=True)


def wait_terminal(runner: JobRunner, job_id: str, timeout: float = 10) -> JobRecord:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rec = runner.state.job_get(job_id)
        assert rec is not None
        if rec.status not in ("queued", "running"):
            return rec
        time.sleep(0.02)
    raise AssertionError(f"任务未在 {timeout}s 内结束：{rec}")


def wait_until(pred, timeout: float = 10) -> None:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError("等待条件超时")


# ---- 注册 ----


def test_get_kind_unknown() -> None:
    assert get_kind("demo").resumable is True
    with pytest.raises(PaperNestError) as ei:
        get_kind("no-such-kind")
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


# ---- run_foreground ----


def test_foreground_success_result_readable(ctx: ServiceContext) -> None:
    rec = run_foreground(ctx, "demo", {"n": 4}, console=False)
    assert rec.status == "succeeded"
    assert rec.result == {"total": 4}
    assert DemoResult.model_validate(rec.result).total == 4
    assert (rec.progress_done, rec.progress_total) == (4, 4)
    assert rec.started_at and rec.finished_at and rec.error is None
    assert [line.text for line in ctx.state.job_logs(rec.id)] == ["完成"]
    assert rec.params == {"n": 4, "mode": "ok"}


def test_foreground_prints_progress_to_stderr(
    ctx: ServiceContext, capsys: pytest.CaptureFixture[str]
) -> None:
    run_foreground(ctx, "demo", {"n": 2}, console=True)
    err = capsys.readouterr().err
    assert "[2/2] 第 2 项" in err and "完成" in err
    run_foreground(ctx, "demo", {"n": 2}, console=False)
    assert capsys.readouterr().err == ""


def test_foreground_invalid_params_creates_no_job(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as ei:
        run_foreground(ctx, "demo", {"n": "不是数字"}, console=False)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError):
        run_foreground(ctx, "nope", {}, console=False)
    assert ctx.state.job_list() == []


def test_foreground_paper_nest_error_structure_and_scrubbing(ctx: ServiceContext) -> None:
    rec = run_foreground(ctx, "demo", {"mode": "fail"}, console=False)
    assert rec.status == "failed" and rec.result is None
    assert rec.error is not None
    assert rec.error["code"] == "external_service"
    assert set(rec.error) == {"code", "message", "details"}
    assert rec.error["details"]["path"] == str(Path("a/b"))
    assert FAKE_KEY not in repr(rec.error) and FAKE_KEY not in rec.model_dump_json()


def test_foreground_unexpected_exception_is_internal_and_logs_scrubbed_traceback(
    ctx: ServiceContext,
) -> None:
    rec = run_foreground(ctx, "demo", {"mode": "boom"}, console=False)
    assert rec.status == "failed" and rec.error is not None
    assert rec.error["code"] == "internal"
    assert "RuntimeError" in rec.error["message"]
    logs = "\n".join(line.text for line in ctx.state.job_logs(rec.id))
    assert "Traceback" in logs and "RuntimeError" in logs
    assert FAKE_KEY not in logs and FAKE_KEY not in rec.model_dump_json()


def test_foreground_cancel_via_console_job(
    ctx: ServiceContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 模拟 Ctrl+C：在第二次进度之后把 ConsoleJob 的取消标志置位
    original = ConsoleJob.progress

    def progress(self: ConsoleJob, done: int, total: int, message: str = "") -> None:
        original(self, done, total, message)
        if done == 2:
            self.cancel()

    monkeypatch.setattr(ConsoleJob, "progress", progress)
    rec = run_foreground(ctx, "demo", {"n": 10}, console=False)
    assert rec.status == "cancelled" and rec.error is None and rec.result is None
    assert rec.progress_done == 2


def test_foreground_marks_stale_jobs(ctx: ServiceContext) -> None:
    ghost = ctx.state.job_create("demo", {})
    ctx.state.job_update(ghost.id, status="running")
    ctx.state.job_update(
        ghost.id, heartbeat_at=(datetime.now() - timedelta(seconds=300)).isoformat()
    )
    run_foreground(ctx, "demo", {"n": 1}, console=False)
    got = ctx.state.job_get(ghost.id)
    assert got is not None and got.status == "interrupted"


# ---- StateJob：节流、心跳、取消 ----


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def test_progress_is_throttled_and_last_always_written(ctx: ServiceContext) -> None:
    job = ctx.state.job_create("demo", {})
    ctx.state.job_update(job.id, status="running")
    clock = FakeClock()
    h = StateJob(ctx.state, job.id, clock=clock)

    def seen() -> tuple[int, str]:
        rec = ctx.state.job_get(job.id)
        assert rec is not None
        return rec.progress_done, rec.message

    h.progress(1, 10, "a")
    assert seen() == (1, "a")  # 第一次一定写
    clock.t += 0.1
    h.progress(2, 10, "b")
    clock.t += 0.1
    h.progress(3, 10, "c")
    assert seen() == (1, "a")  # 0.5 s 内合并
    clock.t += 0.5
    h.progress(4, 10, "d")
    assert seen() == (4, "d")
    clock.t += 0.1
    h.progress(5, 10, "e")
    assert seen() == (4, "d")
    h.flush()
    assert seen() == (5, "e")  # 最后一次一定写
    h.flush()  # 无待写内容时无副作用
    clock.t += 0.1
    h.progress(10, 10, "end")
    assert seen() == (10, "end")  # 完成时不等间隔


def test_progress_thread_safe(ctx: ServiceContext) -> None:
    job = ctx.state.job_create("demo", {})
    ctx.state.job_update(job.id, status="running")
    h = StateJob(ctx.state, job.id, min_interval=0)
    errors: list[BaseException] = []

    def work(k: int) -> None:
        try:
            for i in range(20):
                h.progress(i, 20, f"t{k}")
                h.log(f"t{k}-{i}")
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=work, args=(k,)) for k in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    assert sorted(line.seq for line in ctx.state.job_logs(job.id)) == list(range(1, 81))


def test_state_job_cancel_flag_and_log_scrubbing(ctx: ServiceContext) -> None:
    job = ctx.state.job_create("demo", {})
    ctx.state.job_update(job.id, status="running")
    ev = threading.Event()
    h = StateJob(ctx.state, job.id, cancel_event=ev)
    h.check_cancelled()
    h.log(f"请求头 Authorization: Bearer {FAKE_KEY}")
    ev.set()
    with pytest.raises(PaperNestError) as ei:
        h.check_cancelled()
    assert ei.value.code == ErrorCode.CANCELLED
    assert FAKE_KEY not in ctx.state.job_logs(job.id)[0].text


def test_heartbeat_thread_refreshes_running_job(ctx: ServiceContext) -> None:
    job = ctx.state.job_create("demo", {})
    ctx.state.job_update(job.id, status="running")
    old = (datetime.now() - timedelta(seconds=300)).replace(microsecond=0).isoformat()
    ctx.state.job_update(job.id, heartbeat_at=old)
    h = StateJob(ctx.state, job.id, heartbeat_interval=0.05)
    h.start()
    try:

        def refreshed() -> bool:
            rec = ctx.state.job_get(job.id)
            return rec is not None and rec.heartbeat_at is not None and rec.heartbeat_at > old

        wait_until(refreshed, 5)
    finally:
        h.stop()


# ---- 清洗 ----


def test_scrub_removes_secrets_but_keeps_plain_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAPERNEST_LLM_API_KEY", "plainsecretvalue99")
    s = scrub_text(f"key=plainsecretvalue99 and {FAKE_KEY} and Bearer abcdefgh12345678 ok")
    assert "plainsecretvalue99" not in s and FAKE_KEY not in s and "abcdefgh12345678" not in s
    assert s.endswith(" ok")
    assert scrub_text("DOI 10.5555/abc 失败") == "DOI 10.5555/abc 失败"
    out = scrub({"a": [FAKE_KEY, {"b": f"token: {FAKE_KEY}"}], "n": 3})
    assert FAKE_KEY not in repr(out) and out["n"] == 3


# ---- JobRunner ----


def test_runner_runs_job_with_own_context(runner: JobRunner) -> None:
    jid = runner.submit("demo", {"n": 3})
    rec = wait_terminal(runner, jid)
    assert rec.status == "succeeded" and rec.result == {"total": 3}
    assert rec.heartbeat_at is not None


def test_runner_submit_validates(runner: JobRunner) -> None:
    with pytest.raises(PaperNestError) as ei:
        runner.submit("demo", {"n": "x"})
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError):
        runner.submit("nope", {})
    assert runner.state.job_list() == []


def test_runner_failure_records_error(runner: JobRunner) -> None:
    rec = wait_terminal(runner, runner.submit("demo", {"mode": "fail"}))
    assert rec.status == "failed" and rec.error is not None
    assert rec.error["code"] == "external_service"
    assert FAKE_KEY not in rec.model_dump_json()


def test_runner_cancel_running_job(runner: JobRunner) -> None:
    jid = runner.submit("demo", {"mode": "wait"})
    assert GATE.started.wait(5)
    runner.cancel(jid)
    rec = wait_terminal(runner, jid)
    assert rec.status == "cancelled"
    runner.cancel(jid)  # 已结束：无副作用


def test_runner_cancel_queued_job_never_starts(small_lib_path: Path) -> None:
    r = JobRunner(lambda: ServiceContext.open(small_lib_path), max_workers=1)
    try:
        first = r.submit("demo", {"mode": "block"})
        assert GATE.started.wait(5)
        second = r.submit("demo", {"n": 1})
        rec = r.state.job_get(second)
        assert rec is not None and rec.status == "queued"
        r.cancel(second)
        cancelled = r.state.job_get(second)
        assert cancelled is not None and cancelled.status == "cancelled"
        GATE.release.set()
        assert wait_terminal(r, first).status == "succeeded"
        time.sleep(0.2)
        final = r.state.job_get(second)
        assert final is not None and final.status == "cancelled" and final.started_at is None
    finally:
        GATE.release.set()
        r.shutdown(wait=True)


def test_runner_cancel_unknown_job(runner: JobRunner) -> None:
    with pytest.raises(PaperNestError) as ei:
        runner.cancel("missing")
    assert ei.value.code == ErrorCode.JOB_NOT_FOUND


def test_runner_resume_creates_new_job_with_resumed_from(runner: JobRunner) -> None:
    first = wait_terminal(runner, runner.submit("demo", {"mode": "fail"}))
    new_id = runner.resume(first.id)
    assert new_id != first.id
    rec = runner.state.job_get(new_id)
    assert rec is not None
    assert rec.params["resumed_from"] == first.id and rec.params["mode"] == "fail"
    assert wait_terminal(runner, new_id).status == "failed"
    # 续跑的续跑：resumed_from 指向最近一次
    third = runner.resume(new_id)
    wait_terminal(runner, third)
    again = runner.state.job_get(third)
    assert again is not None and again.params["resumed_from"] == new_id


def test_runner_resume_rules(runner: JobRunner) -> None:
    ok = wait_terminal(runner, runner.submit("demo", {"n": 1}))
    for bad in (ok.id,):
        with pytest.raises(PaperNestError) as ei:
            runner.resume(bad)
        assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    once = wait_terminal(runner, runner.submit("demo_once", {"mode": "fail"}))
    with pytest.raises(PaperNestError) as ei2:
        runner.resume(once.id)
    assert ei2.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError) as ei3:
        runner.resume("missing")
    assert ei3.value.code == ErrorCode.JOB_NOT_FOUND


def test_runner_runs_two_jobs_concurrently(runner: JobRunner) -> None:
    a = runner.submit("demo", {"mode": "block"})
    assert GATE.started.wait(5)
    b = runner.submit("demo", {"n": 2})
    assert wait_terminal(runner, b).status == "succeeded"  # a 仍在占着一个线程
    rec_a = runner.state.job_get(a)
    assert rec_a is not None and rec_a.status == "running"
    GATE.release.set()
    assert wait_terminal(runner, a).status == "succeeded"


# ---- 中断恢复 ----


def test_runner_construction_marks_stale_jobs_interrupted(small_lib_path: Path) -> None:
    c = ServiceContext.open(small_lib_path)
    try:
        ghost = c.state.job_create("demo", {"n": 1})
        c.state.job_update(ghost.id, status="running")
        c.state.job_update(
            ghost.id, heartbeat_at=(datetime.now() - timedelta(seconds=120)).isoformat()
        )
        live = c.state.job_create("demo", {"n": 1})
        c.state.job_update(live.id, status="running")
    finally:
        c.close()
    r = JobRunner(lambda: ServiceContext.open(small_lib_path))
    try:
        g = r.state.job_get(ghost.id)
        assert g is not None and g.status == "interrupted"
        lv = r.state.job_get(live.id)
        assert lv is not None and lv.status == "running"
        # interrupted 的任务可以续跑
        assert wait_terminal(r, r.resume(ghost.id)).status == "succeeded"
    finally:
        r.shutdown(wait=True)


def test_interrupted_job_releases_its_ledger_claim(ctx: ServiceContext) -> None:
    sha = "d" * 64
    ghost = ctx.state.job_create("ingest", {})
    ctx.state.job_update(ghost.id, status="running")
    assert ctx.state.ledger_claim(sha, "x.pdf", ghost.id)
    new = ctx.state.job_create("ingest", {})
    ctx.state.job_update(new.id, status="running")
    assert ctx.state.ledger_claim(sha, "x.pdf", new.id) is False  # 占用仍有效
    ctx.state.job_update(
        ghost.id, heartbeat_at=(datetime.now() - timedelta(seconds=120)).isoformat()
    )
    assert ctx.state.mark_stale_jobs_interrupted() == [ghost.id]
    assert ctx.state.ledger_claim(sha, "x.pdf", new.id) is True  # 失效后可被新任务处理
