"""协助下载的 live 快照（规格 09 第 8.3 节）：状态序列、last_seen_at、暂停、不含令牌与查询串。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from papernest.services.acquire_assist import AssistLive
from papernest.services.jobs import NullJob
from tests.unit.test_acquire_assist_extension import DOIS, HOST, TOKEN, Rig, _pdf


class RecordingJob(NullJob):
    def __init__(self) -> None:
        self.snaps: list[dict[str, Any]] = []

    def snapshot(self, data: dict[str, Any]) -> None:
        self.snaps.append(json.loads(json.dumps(data)))  # 深拷贝，防后续修改


@pytest.fixture
def rig(small_lib_path: Path, tmp_path: Path) -> Rig:
    return Rig(small_lib_path, tmp_path)


def _states(snaps: list[dict[str, Any]], i: int) -> list[str]:
    seq: list[str] = []
    for s in snaps:
        st = s["items"][i]["state"]
        if not seq or seq[-1] != st:
            seq.append(st)
    return seq


def test_claim_deliver_then_failure_sequence(rig: Rig) -> None:
    rig.want(0)
    rig.want(1)

    def first() -> None:
        rig.rcv.session()
        assert rig.rcv.claim(DOIS[0], HOST).go
        rig.rcv.deliver(DOIS[0], _pdf(0))

    def second() -> None:
        assert rig.rcv.claim(DOIS[1], HOST).go
        rig.rcv.report(DOIS[1], "not_pdf", method="meta", host=HOST, detail="x")

    rig.steps = [first, second]
    job = RecordingJob()
    res = rig.run(job=job, timeout_minutes=1)
    assert res.caught == 1 and res.left == 1
    snaps = job.snaps
    for s in snaps:
        AssistLive.model_validate(s)  # 全部合模型
    assert _states(snaps, 0) == ["waiting", "opened", "claimed", "caught"]
    assert _states(snaps, 1) == ["waiting", "opened", "claimed", "failed"]
    last = snaps[-1]
    assert last["items"][0]["via"] == "extension" and last["items"][0]["outcome"] == "ok"
    assert last["items"][1]["outcome"] == "not_pdf"
    assert last["extension"]["status"] == "stopped" and last["extension"]["port"] is None
    assert last["paused"] is None and last["kind"] == "acquire_assist"
    assert last["watch_dir"] == str(rig.dl) and last["daily_limit"] > 0
    assert last["today_used"] == 2
    # 运行中：监听、last_seen_at 在第一次 session 之后有值
    running = [s for s in snaps if s["extension"]["status"] == "listening"]
    assert running and running[0]["extension"]["port"] == 47615
    assert running[0]["extension"]["last_seen_at"] is None  # 启动时尚未见到扩展
    assert any(s["extension"]["last_seen_at"] for s in running)
    assert any(s["extension"]["next_claim_at"] for s in running)  # 放行后闸门有下次时刻


def test_challenge_pauses_and_is_visible(rig: Rig) -> None:
    rig.want(0)
    rig.want(1)

    def step() -> None:
        assert rig.rcv.claim(DOIS[0], HOST).go
        rig.rcv.report(DOIS[0], "challenge", method="meta", host=HOST)

    rig.steps = [step]
    job = RecordingJob()
    rig.run(job=job, timeout_minutes=1)
    paused = [s for s in job.snaps if s["paused"]]
    assert paused and paused[0]["paused"]["reason"] == "challenge"
    assert paused[0]["paused"]["hint"]
    assert paused[0]["items"][0]["state"] == "failed"
    assert paused[0]["items"][0]["outcome"] == "challenge"
    assert job.snaps[-1]["paused"]["reason"] == "challenge"


def test_handoff_then_watch_catch(rig: Rig) -> None:
    rig.want(0)
    sub = rig.dl / "PaperNest"

    def hand_off() -> None:
        assert rig.rcv.claim(DOIS[0], HOST).go
        rig.rcv.report(DOIS[0], "handoff", method="meta", host=HOST)

    def land() -> None:
        sub.mkdir()
        (sub / "a.pdf").write_bytes(_pdf(0))

    rig.steps = [hand_off, land]
    job = RecordingJob()
    res = rig.run(job=job, timeout_minutes=1)
    assert res.caught == 1
    assert _states(job.snaps, 0) == ["waiting", "opened", "claimed", "handoff", "caught"]
    assert job.snaps[-1]["items"][0]["via"] == "extension"


def test_watch_only_and_extension_off_states(rig: Rig) -> None:
    rig.want(0)
    rig.steps = [lambda: (rig.dl / "m.pdf").write_bytes(_pdf(0))]
    job = RecordingJob()
    rig.run(job=job, extension=False)
    assert job.snaps[0]["extension"]["status"] == "disabled"
    assert _states(job.snaps, 0) == ["waiting", "opened", "caught"]
    assert job.snaps[-1]["items"][0]["via"] == "watch"


def test_unpaired_and_port_busy_status(rig: Rig) -> None:
    from tests.helpers.fake_receiver import FakeReceiver

    rig.want(0)
    job = RecordingJob()
    rig.run(job=job, token=None, timeout_minutes=1)
    assert job.snaps[0]["extension"]["status"] == "unpaired"
    job2 = RecordingJob()
    rig.run(job=job2, receiver=FakeReceiver(port_busy=True), timeout_minutes=1)
    assert job2.snaps[0]["extension"]["status"] == "port_busy"
    assert job2.snaps[0]["extension"]["port"] == 47615


def test_left_at_end_when_nothing_caught(rig: Rig) -> None:
    rig.want(0)
    job = RecordingJob()
    rig.run(job=job, timeout_minutes=1)
    assert job.snaps[-1]["items"][0]["state"] == "left"


def test_snapshots_never_contain_token_or_query(rig: Rig) -> None:
    rig.want(0)
    rig.want(1)

    def step() -> None:
        rig.rcv.session()
        assert rig.rcv.claim(DOIS[0], HOST).go
        rig.rcv.report(
            DOIS[0],
            "not_pdf",
            method="meta",
            host=HOST,
            detail=f"https://pubs.example.test/x.pdf?sig=abc&tok={TOKEN} {TOKEN}",
        )

    rig.steps = [step]
    job = RecordingJob()
    rig.run(job=job, timeout_minutes=1)
    blob = json.dumps(job.snaps, ensure_ascii=False)
    assert TOKEN not in blob and "?" not in blob and "sig=abc" not in blob


def test_job_without_snapshot_method_still_works(rig: Rig) -> None:
    class Bare:
        job_id = None

        def progress(self, done: int, total: int, message: str = "") -> None: ...
        def log(self, text: str) -> None: ...
        def check_cancelled(self) -> None: ...

    rig.want(0)
    res = rig.run(job=Bare(), timeout_minutes=1)  # type: ignore[arg-type]
    assert res.left == 1
