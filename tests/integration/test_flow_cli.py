"""CLI 全流程里取消的两条路径（规格 06 第 6 节第 3 条）。

入库全流程（preview / --apply / review resolve）已由 tests/unit/test_cli_ingest.py 覆盖；
`job cancel` 对"不运行的"任务的基本行为见 tests/unit/test_job_services.py。这里补：
- 前台任务收到 Ctrl+C（调用 ConsoleJob 真正的 SIGINT 处理函数，不向 pytest 进程发信号）：
  退出码 130、任务状态 cancelled、SIGINT 处理器被还原；
- `job cancel <id>` 对后台 JobRunner 里"运行中"和"排队中"的任务生效。
"""

from __future__ import annotations

import json
import signal
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import keyring
import pytest
from typer.testing import CliRunner

from papernest.adapters.pdf_text import PdfiumExtractor
from papernest.core.state import State
from papernest.interfaces.cli.main import app
from papernest.services.context import ServiceContext
from papernest.services.jobs import ConsoleJob, JobRunner
from tests.helpers import step_job
from tests.helpers.ingest_env import Env, make_env
from tests.helpers.ingest_fixture import FixtureLLM, make_crossref
from tests.unit.test_secrets import MemoryKeyring

runner = CliRunner()
TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("PAPERNEST_LLM_API_KEY", raising=False)
    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)
    old = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield
    keyring.set_keyring(old)


def _cli(lib: Path, *args: str) -> tuple[int, str]:
    r = runner.invoke(app, ["--library", str(lib), *args])
    return r.exit_code, r.stdout


def _wait(state: State, job_id: str, want: set[str], timeout: float = 15) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rec = state.job_get(job_id)
        if rec is not None and rec.status in want:
            return rec.status
        time.sleep(0.02)
    raise AssertionError(f"任务 {job_id} 没有在 {timeout} 秒内进入 {want}")


def test_ctrl_c_during_foreground_ingest_exits_130(
    small_lib_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env: Env = make_env(small_lib_path, tmp_path)
    llm = FixtureLLM()

    def fake_install(self: ServiceContext, *, online: bool) -> None:
        self.pdf_text = PdfiumExtractor()
        if online:
            self.crossref = make_crossref()[0]
            self.llm = llm

    monkeypatch.setattr(ServiceContext, "_install_adapters", fake_install)

    # 第一篇处理完、报进度的时候"按下 Ctrl+C"：直接调用 ConsoleJob 装上的 SIGINT 处理函数
    seen: list[int] = []
    original = ConsoleJob.progress

    def progress(self: ConsoleJob, done: int, total: int, message: str = "") -> None:
        original(self, done, total, message)
        if done == 1 and not seen:
            seen.append(total)
            handler = signal.getsignal(signal.SIGINT)
            assert handler == self._on_sigint  # pyright: ignore[reportPrivateUsage]
            self._on_sigint(signal.SIGINT, None)  # pyright: ignore[reportPrivateUsage]

    monkeypatch.setattr(ConsoleJob, "progress", progress)
    before = signal.getsignal(signal.SIGINT)
    folder = str(env.solo("c01", "c02", "c07", name="ctrlc").sources[0])
    total_before = json.loads(_cli(small_lib_path, "paper", "list", "--json")[1])["total"]

    code, out = _cli(small_lib_path, "ingest", folder, "--apply", "--json")

    assert code == 130, out
    payload: dict[str, Any] = json.loads(out)
    assert payload["status"] == "cancelled" and payload["error"] is None
    assert seen == [3]
    assert signal.getsignal(signal.SIGINT) is before
    # 取消是在检查点上停的：第一篇已入库，后面的没做，任务表里状态一致
    code, out = _cli(small_lib_path, "job", "show", payload["job_id"], "--json")
    assert code == 0 and json.loads(out)["status"] == "cancelled"
    total_after = json.loads(_cli(small_lib_path, "paper", "list", "--json")[1])["total"]
    assert total_after == total_before + 1


def test_job_cancel_cli_stops_running_and_queued_background_jobs(
    small_lib_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    step_job.install(monkeypatch)
    runner_ = JobRunner(lambda: ServiceContext.open(small_lib_path), max_workers=1)
    try:
        running = runner_.submit(step_job.KIND, {"hold": True})
        queued = runner_.submit(step_job.KIND, {"hold": True})
        _wait(runner_.state, running, {"running"})
        assert runner_.state.job_get(queued) is not None
        assert runner_.state.job_get(queued).status == "queued"  # type: ignore[union-attr]

        # 另一个"进程"（CLI 自己开的 ServiceContext）对排队中的任务发取消
        code, out = _cli(small_lib_path, "job", "cancel", queued, "--json")
        assert code == 0
        res = json.loads(out)
        assert res["requested"] is True and res["job"]["id"] == queued

        # 再对运行中的任务发取消
        code, out = _cli(small_lib_path, "job", "cancel", running, "--json")
        assert code == 0 and json.loads(out)["requested"] is True

        assert _wait(runner_.state, running, TERMINAL) == "cancelled"
        assert _wait(runner_.state, queued, TERMINAL) == "cancelled"
        queued_rec = runner_.state.job_get(queued)
        assert queued_rec is not None and queued_rec.progress_done == 0

        # 已结束：不报错，requested=False；取消标记已清
        code, out = _cli(small_lib_path, "job", "cancel", running, "--json")
        assert code == 0 and json.loads(out)["requested"] is False
        assert not runner_.state.job_cancel_requested(running)
        code, out = _cli(small_lib_path, "job", "list", "--status", "cancelled", "--json")
        assert {r["id"] for r in json.loads(out)} == {running, queued}
    finally:
        runner_.shutdown(wait=True)
