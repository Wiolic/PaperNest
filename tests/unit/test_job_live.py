"""jobs.live_json：快照节流、读回、旧库升级（规格 09 第 4.2 节）。"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from papernest.core.library import Library
from papernest.core.state import SCHEMA_VERSION, State
from papernest.services.context import ServiceContext
from papernest.services.jobs import ConsoleJob, NullJob, StateJob


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    yield c
    c.close()


def _live(ctx: ServiceContext, job_id: str) -> dict[str, object] | None:
    rec = ctx.state.job_get(job_id)
    assert rec is not None
    return rec.live


def test_new_job_has_no_live(ctx: ServiceContext) -> None:
    job = ctx.state.job_create("demo", {})
    assert job.live is None


def test_snapshot_throttled_and_last_always_written(ctx: ServiceContext) -> None:
    job = ctx.state.job_create("demo", {})
    ctx.state.job_update(job.id, status="running")
    clock = FakeClock()
    h = StateJob(ctx.state, job.id, clock=clock)
    h.snapshot({"n": 1})
    assert _live(ctx, job.id) == {"n": 1}  # 第一次一定写
    clock.t += 0.3
    h.snapshot({"n": 2})
    clock.t += 0.3
    h.snapshot({"n": 3})
    assert _live(ctx, job.id) == {"n": 1}  # 1 秒内合并
    clock.t += 0.5
    h.snapshot({"n": 4})
    assert _live(ctx, job.id) == {"n": 4}
    clock.t += 0.1
    h.snapshot({"n": 5})
    assert _live(ctx, job.id) == {"n": 4}
    h.flush()
    assert _live(ctx, job.id) == {"n": 5}  # 最后一次必写
    h.flush()  # 无待写内容：无副作用


def test_snapshot_scrubbed(ctx: ServiceContext) -> None:
    job = ctx.state.job_create("demo", {})
    ctx.state.job_update(job.id, status="running")
    h = StateJob(ctx.state, job.id)
    h.snapshot({"note": "Bearer abcdefghijklmnop1234"})
    live = _live(ctx, job.id)
    assert live is not None and "abcdefghij" not in str(live)


def test_null_and_console_snapshot_are_noops(capsys: pytest.CaptureFixture[str]) -> None:
    NullJob().snapshot({"a": 1})
    ConsoleJob().snapshot({"a": 1})
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""


def test_old_state_db_gets_live_column(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    db = lib.state_dir / "state.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db) as c:
        c.executescript(
            """
            CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE jobs(
                id TEXT PRIMARY KEY, kind TEXT, params_json TEXT, status TEXT,
                progress_done INTEGER, progress_total INTEGER, message TEXT,
                result_json TEXT, error_json TEXT, created_at TEXT, started_at TEXT,
                finished_at TEXT, heartbeat_at TEXT);
            INSERT INTO meta VALUES('schema_version', '4');
            INSERT INTO jobs VALUES('j1','demo','{}','succeeded',1,1,'',NULL,NULL,
                '2026-01-01T00:00:00',NULL,NULL,NULL);
            """
        )
    s = State(lib)
    try:
        assert s.schema_version() == SCHEMA_VERSION
        rec = s.job_get("j1")
        assert rec is not None and rec.live is None
        job = s.job_create("demo", {})
        s.job_update(job.id, status="running")
        s.job_update(job.id, live={"x": 1})
        got = s.job_get(job.id)
        assert got is not None and got.live == {"x": 1}
    finally:
        s.close()


def test_heartbeat_writes_throttled_snapshot_without_new_events(ctx: ServiceContext) -> None:
    """节流留下的快照之后再无新事件：心跳把它写出去（10d ★ 验收：暂停横幅不出现）。"""
    job = ctx.state.job_create("demo", {})
    ctx.state.job_update(job.id, status="running")
    h = StateJob(ctx.state, job.id, heartbeat_interval=0.05, live_min_interval=3600)
    h.snapshot({"n": 1})
    h.snapshot({"paused": True})  # 被节流，留作待写
    assert _live(ctx, job.id) == {"n": 1}
    h.start()
    try:
        deadline = time.monotonic() + 5
        while _live(ctx, job.id) != {"paused": True} and time.monotonic() < deadline:
            time.sleep(0.02)
        assert _live(ctx, job.id) == {"paused": True}
    finally:
        h.stop()
