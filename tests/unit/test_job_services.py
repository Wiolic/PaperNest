"""任务查询与取消服务、跨进程取消、Ctrl+C、inbox 列表与对应 CLI。"""

from __future__ import annotations

import json
import signal
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import BaseModel
from typer.testing import CliRunner

from papernest.core.errors import PaperNestError
from papernest.interfaces.cli.main import app
from papernest.services import jobs
from papernest.services.context import ServiceContext
from papernest.services.ingest import add_to_inbox, list_inbox
from papernest.services.jobs import JobHandle, JobKind, run_foreground

runner = CliRunner()


class P(BaseModel):
    steps: int = 5
    mode: str = "ok"


class R(BaseModel):
    done: int


OTHER_PROCESS: dict[str, ServiceContext] = {}


def svc_fn(ctx: ServiceContext, params: P, job: JobHandle) -> R:
    for i in range(1, params.steps + 1):
        job.check_cancelled()
        job.log(f"step {i}")
        job.progress(i, params.steps, f"第 {i} 步")
        if params.mode == "remote_cancel" and i == 2:
            # 另一个连接（等同另一个进程）里执行 job cancel
            other = OTHER_PROCESS["ctx"]
            assert job.job_id is not None
            jobs.cancel_job(other, job.job_id)
        if params.mode == "sigint" and i == 2:
            signal.raise_signal(signal.SIGINT)
    return R(done=params.steps)


@pytest.fixture(autouse=True)
def _kind(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs.register(JobKind("svc_demo", P, svc_fn, resumable=True))
    monkeypatch.setattr(jobs, "CANCEL_POLL_INTERVAL", 0.0)


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    yield c
    c.close()


def _run(lib: Path, *args: str) -> tuple[int, str]:
    r = runner.invoke(app, ["--library", str(lib), *args])
    return r.exit_code, r.stdout


# ---- 服务 ----


def test_list_get_logs(ctx: ServiceContext) -> None:
    rec = run_foreground(ctx, "svc_demo", {"steps": 3}, console=False)
    assert rec.status == "succeeded"
    assert [r.id for r in jobs.list_jobs(ctx)] == [rec.id]
    assert jobs.list_jobs(ctx, status="failed") == []
    assert jobs.get_job(ctx, rec.id).result == {"done": 3}
    logs = jobs.job_logs(ctx, rec.id)
    assert [x.text for x in logs] == ["step 1", "step 2", "step 3"]
    assert [x.seq for x in jobs.job_logs(ctx, rec.id, after_seq=2)] == [3]
    for fn in (jobs.get_job, jobs.job_logs, jobs.cancel_job):
        with pytest.raises(PaperNestError) as e:
            fn(ctx, "nope")
        assert e.value.code == "job_not_found"


def test_cancel_terminal_is_noop(ctx: ServiceContext) -> None:
    rec = run_foreground(ctx, "svc_demo", {"steps": 1}, console=False)
    res = jobs.cancel_job(ctx, rec.id)
    assert res.requested is False and res.job.status == "succeeded"
    assert not ctx.state.job_cancel_requested(rec.id)


def test_cross_process_cancel_stops_foreground_job(
    ctx: ServiceContext, small_lib_path: Path
) -> None:
    other = ServiceContext.open(small_lib_path)
    OTHER_PROCESS["ctx"] = other
    try:
        rec = run_foreground(ctx, "svc_demo", {"steps": 6, "mode": "remote_cancel"}, console=False)
    finally:
        other.close()
        OTHER_PROCESS.clear()
    assert rec.status == "cancelled" and rec.progress_done == 2
    assert not ctx.state.job_cancel_requested(rec.id)  # 终态时标记已清掉


def test_cancel_request_for_running_job_reports_requested(ctx: ServiceContext) -> None:
    rec = ctx.state.job_create("svc_demo", {})
    ctx.state.job_update(rec.id, status="running")
    res = jobs.cancel_job(ctx, rec.id)
    assert res.requested and res.job.status == "running"
    assert ctx.state.job_cancel_requested(rec.id)


def test_cancel_queued_job_in_runner(small_lib_path: Path) -> None:
    """排队中的任务被跨进程请求取消：开始执行时的第一个检查点就停。"""
    gate = threading.Event()

    def slow(ctx: ServiceContext, params: P, job: JobHandle) -> R:
        gate.wait(10)
        job.check_cancelled()
        return R(done=1)

    jobs.register(JobKind("svc_slow", P, slow, resumable=False))
    r = jobs.JobRunner(lambda: ServiceContext.open(small_lib_path), max_workers=1)
    try:
        j1 = r.submit("svc_slow", {})
        j2 = r.submit("svc_demo", {"steps": 2})
        ctl = ServiceContext.open(small_lib_path)
        try:
            jobs.cancel_job(ctl, j2)
        finally:
            ctl.close()
        gate.set()
        deadline = time.monotonic() + 10
        rec2 = r.state.job_get(j2)
        while time.monotonic() < deadline:
            rec2 = r.state.job_get(j2)
            if rec2 and rec2.status not in ("queued", "running"):
                break
            time.sleep(0.02)
        assert rec2 is not None and rec2.status == "cancelled" and rec2.progress_done == 0
        assert r.state.job_get(j1) is not None
    finally:
        gate.set()
        r.shutdown(wait=True)


def test_sigint_cancels_foreground_job_and_restores_handler(ctx: ServiceContext) -> None:
    before = signal.getsignal(signal.SIGINT)
    rec = run_foreground(ctx, "svc_demo", {"steps": 5, "mode": "sigint"}, console=False)
    assert rec.status == "cancelled" and rec.progress_done == 2 and rec.error is None
    assert signal.getsignal(signal.SIGINT) is before


# ---- inbox ----


def test_list_inbox(ctx: ServiceContext) -> None:
    assert list_inbox(ctx) == []
    inbox = ctx.library.root / "inbox"
    add_to_inbox(ctx, "A Paper.pdf", b"%PDF-a")
    sub = inbox / "sub"
    sub.mkdir()
    (sub / "b.docx").write_bytes(b"docx")
    for name in (".hidden.pdf", "~$tmp.docx", "notes.txt", "empty.pdf"):
        (inbox / name).write_bytes(b"" if name == "empty.pdf" else b"x")
    items = list_inbox(ctx)
    assert [i.path for i in items] == ["A Paper.pdf", "sub/b.docx"]
    assert items[0].size == 6 and len(items[0].modified) == 19


def test_list_inbox_without_dir(ctx: ServiceContext) -> None:
    inbox = ctx.library.root / "inbox"
    if inbox.is_dir():
        inbox.rmdir()
    assert list_inbox(ctx) == []


def test_cli_inbox_list(small_lib_path: Path, tmp_path: Path) -> None:
    code, out = _run(small_lib_path, "inbox", "list", "--json")
    assert code == 0 and json.loads(out) == []
    code, out = _run(small_lib_path, "inbox", "list")
    assert code == 0 and "空" in out
    f = tmp_path / "x.pdf"
    f.write_bytes(b"%PDF-x")
    assert _run(small_lib_path, "inbox", "add", str(f))[0] == 0
    code, out = _run(small_lib_path, "inbox", "list", "--json")
    d = json.loads(out)
    assert code == 0 and [x["path"] for x in d] == ["x.pdf"] and d[0]["size"] == 6
    code, out = _run(small_lib_path, "inbox", "list")
    assert code == 0 and "x.pdf" in out


# ---- CLI job ----


def test_cli_job_show_log_after(small_lib_path: Path) -> None:
    c = ServiceContext.open(small_lib_path)
    try:
        rec = run_foreground(c, "svc_demo", {"steps": 3}, console=False)
    finally:
        c.close()
    code, out = _run(small_lib_path, "job", "show", rec.id, "--log", "--json")
    d = json.loads(out)
    assert code == 0 and [x["seq"] for x in d["logs"]] == [1, 2, 3]
    code, out = _run(small_lib_path, "job", "show", rec.id, "--logs", "--after", "2", "--json")
    assert [x["text"] for x in json.loads(out)["logs"]] == ["step 3"]
    code, out = _run(small_lib_path, "job", "show", rec.id, "--log", "--after", "1")
    assert code == 0 and "step 3" in out and "step 1" not in out
    code, out = _run(small_lib_path, "job", "show", rec.id, "--json")
    assert "logs" not in json.loads(out)
    code, out = _run(small_lib_path, "job", "show", "nope", "--log", "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "job_not_found"


def test_cli_job_show_carries_live(small_lib_path: Path) -> None:
    c = ServiceContext.open(small_lib_path)
    try:
        job = c.state.job_create("svc_demo", {})
        c.state.job_update(job.id, status="running")
        c.state.job_update(job.id, live={"kind": "x", "n": 1})
    finally:
        c.close()
    code, out = _run(small_lib_path, "job", "show", job.id, "--json")
    assert code == 0 and json.loads(out)["live"] == {"kind": "x", "n": 1}


def test_cli_job_list_and_cancel(small_lib_path: Path) -> None:
    c = ServiceContext.open(small_lib_path)
    try:
        done = run_foreground(c, "svc_demo", {"steps": 1}, console=False)
        live = c.state.job_create("svc_demo", {})
        c.state.job_update(live.id, status="running")
    finally:
        c.close()
    code, out = _run(small_lib_path, "job", "list", "--status", "running", "--json")
    assert code == 0 and [x["id"] for x in json.loads(out)] == [live.id]
    code, out = _run(small_lib_path, "job", "cancel", live.id, "--json")
    d = json.loads(out)
    assert code == 0 and d["requested"] is True and d["job"]["id"] == live.id
    code, out = _run(small_lib_path, "job", "cancel", live.id)
    assert code == 0 and "取消" in out
    code, out = _run(small_lib_path, "job", "cancel", done.id, "--json")
    assert code == 0 and json.loads(out)["requested"] is False
    code, out = _run(small_lib_path, "job", "cancel", "nope", "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "job_not_found"
    code, _ = _run(small_lib_path, "job", "cancel", "nope")
    assert code == 1


def test_cli_job_resume_goes_through_service(small_lib_path: Path) -> None:
    c = ServiceContext.open(small_lib_path)
    try:
        ok = run_foreground(c, "svc_demo", {"steps": 1}, console=False)
    finally:
        c.close()
    code, out = _run(small_lib_path, "job", "resume", ok.id, "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "invalid_argument"
    code, out = _run(small_lib_path, "job", "resume", "nope", "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "job_not_found"
