"""SSE 事件流。

TestClient 会把整个响应读完才返回，没法边读边放行任务；所以分两类：
- 经 HTTP（TestClient）：任务能自己跑完，只验证帧格式、续传、令牌、404；
- 直接驱动 sse.job_events 异步生成器：用 threading.Event 逐步放行测试任务，验证增量推送，
  不依赖睡眠时序。
"""

from __future__ import annotations

import json
import time
from typing import Any

import anyio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from papernest.interfaces.api import sse
from tests.helpers import step_job
from tests.integration.conftest import TOKEN

Event = tuple[str, dict[str, Any], str | None]  # (event, data, id)


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    step_job.install(monkeypatch)
    monkeypatch.setattr(sse, "POLL_INTERVAL", 0.02)


def parse(body: str) -> tuple[list[Event], list[str]]:
    events: list[Event] = []
    comments: list[str] = []
    for frame in body.split("\n\n"):
        if not frame.strip():
            continue
        if frame.startswith(":"):
            comments.append(frame)
            continue
        fields = dict(line.split(": ", 1) for line in frame.split("\n"))
        events.append((fields["event"], json.loads(fields["data"]), fields.get("id")))
    return events, comments


def submit(app: FastAPI, **params: Any) -> str:
    return str(app.state.runner.submit(step_job.KIND, params))


def read_events(client: TestClient, job_id: str, **kw: Any) -> list[Event]:
    with client.stream("GET", f"/api/v1/jobs/{job_id}/events", **kw) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert resp.headers["cache-control"] == "no-cache"
        body = "".join(resp.iter_text())
    return parse(body)[0]


# ---- 经 HTTP ----


def test_events_full_stream_order_and_close(client: TestClient, app: FastAPI) -> None:
    job_id = submit(app, steps=3)
    events = read_events(client, job_id)
    kinds = [e[0] for e in events]
    assert kinds[0] == "progress" and kinds[-1] == "status" and kinds.count("status") == 1
    logs = [(e[1]["seq"], e[1]["text"], e[2]) for e in events if e[0] == "log"]
    assert logs == [(1, "step 1", "1"), (2, "step 2", "2"), (3, "step 3", "3")]
    progress = [e[1] for e in events if e[0] == "progress"]
    dones = [p["done"] for p in progress]
    assert dones == sorted(dones) and {
        k: progress[-1][k] for k in ("done", "total", "message")
    } == {
        "done": 3,
        "total": 3,
        "message": "step 3",
    }
    # 终态之前所有日志都已推完
    assert max(i for i, k in enumerate(kinds) if k == "log") < len(kinds) - 1
    status = events[-1][1]
    assert status == {"status": "succeeded", "result": {"steps": 3}, "error": None}
    assert {"at"} <= set(next(e[1] for e in events if e[0] == "log"))


def test_progress_frames_carry_status_and_status_change_alone_triggers_frame(
    client: TestClient, app: FastAPI
) -> None:
    job_id = submit(app, steps=2)
    progress = [e[1] for e in read_events(client, job_id) if e[0] == "progress"]
    assert progress and all(p["status"] in {"queued", "running", "succeeded"} for p in progress)
    # 进度三项不变、只有状态变化（queued→running）时，比较键也必须不同，才会推新帧
    base = jobs_record_like(app, job_id)
    a = sse._progress(base)  # pyright: ignore[reportPrivateUsage]
    b = sse._progress(base.model_copy(update={"status": "queued"}))  # pyright: ignore[reportPrivateUsage]
    c = sse._progress(base.model_copy(update={"status": "running"}))  # pyright: ignore[reportPrivateUsage]
    assert b != c and a[:3] == b[:3] == c[:3]


def jobs_record_like(app: FastAPI, job_id: str) -> Any:
    from papernest.services import jobs as jobs_service

    return jobs_service.get_job(app.state.ctx, job_id)


def test_events_on_finished_job_replays_everything(client: TestClient, app: FastAPI) -> None:
    job_id = submit(app, steps=2)
    deadline = time.monotonic() + 15
    while client.get(f"/api/v1/jobs/{job_id}").json()["status"] != "succeeded":
        assert time.monotonic() < deadline
        time.sleep(0.02)
    events = read_events(client, job_id)
    assert [e[0] for e in events] == ["progress", "log", "log", "status"]


def test_last_event_id_and_after_resume(client: TestClient, app: FastAPI) -> None:
    job_id = submit(app, steps=3)
    events = read_events(client, job_id, headers={"Last-Event-ID": "2"})
    assert [e[1]["seq"] for e in events if e[0] == "log"] == [3]
    assert events[-1][0] == "status"
    events = read_events(client, job_id, params={"after": 1})
    assert [e[1]["seq"] for e in events if e[0] == "log"] == [2, 3]
    # after 优先于 Last-Event-ID
    events = read_events(client, job_id, params={"after": 3}, headers={"Last-Event-ID": "0"})
    assert [e for e in events if e[0] == "log"] == []
    resp = client.get(f"/api/v1/jobs/{job_id}/events", headers={"Last-Event-ID": "abc"})
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "invalid_argument"


def test_failed_job_status_carries_error(client: TestClient, app: FastAPI) -> None:
    job_id = submit(app, steps=2, fail=True)
    events = read_events(client, job_id)
    status = events[-1]
    assert status[0] == "status" and status[1]["status"] == "failed"
    assert status[1]["result"] is None
    assert status[1]["error"]["code"] == "external_service"
    assert status[1]["error"]["message"] == "boom"
    assert [e[1]["seq"] for e in events if e[0] == "log"] == [1, 2]


def test_cancelled_job_status(client: TestClient, app: FastAPI) -> None:
    job_id = submit(app, hold=True)
    deadline = time.monotonic() + 15
    while client.get(f"/api/v1/jobs/{job_id}").json()["status"] != "running":
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert client.post(f"/api/v1/jobs/{job_id}/cancel").status_code == 202
    events = read_events(client, job_id)
    assert events[-1][0] == "status" and events[-1][1]["status"] == "cancelled"


def test_events_missing_job_is_plain_json_404(client: TestClient) -> None:
    resp = client.get("/api/v1/jobs/nope/events")
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json()["error"]["code"] == "job_not_found"


def test_events_token_query_only_on_events_path(
    client: TestClient, anon: TestClient, app: FastAPI
) -> None:
    job_id = submit(app, steps=1)
    url = f"/api/v1/jobs/{job_id}/events"
    assert anon.get(url).status_code == 401
    assert anon.get(url, params={"token": "wrong"}).status_code == 401
    ok = anon.get(url, params={"token": TOKEN})
    assert ok.status_code == 200 and "event: status" in ok.text
    # 别的路径不认 ?token=
    assert anon.get("/api/v1/jobs", params={"token": TOKEN}).status_code == 401
    assert anon.get(f"/api/v1/jobs/{job_id}", params={"token": TOKEN}).status_code == 401


# ---- 直接驱动生成器：增量与保活 ----


def frames_of(app: FastAPI, job_id: str, after: int = 0) -> Any:
    return sse.job_events(app.state.ctx, job_id, after)


def test_incremental_push_with_gates(app: FastAPI) -> None:
    gates = step_job.make_gate("inc", 3)
    job_id = submit(app, steps=3, gate="inc")
    seen: list[Event] = []

    async def drive() -> None:
        with anyio.fail_after(30):
            async for frame in frames_of(app, job_id):
                events, _ = parse(frame)
                for ev in events:
                    seen.append(ev)
                    # 只有读到第 i 条日志才放行下一步：证明日志是边产生边推送的
                    if ev[0] == "log":
                        seq = ev[1]["seq"]
                        assert len([e for e in seen if e[0] == "log"]) == seq
                        gates[seq - 1].set()

    anyio.run(drive)
    kinds = [e[0] for e in seen]
    assert kinds[0] == "progress" and kinds[-1] == "status"
    assert [e[1]["seq"] for e in seen if e[0] == "log"] == [1, 2, 3]
    assert seen[-1][1]["status"] == "succeeded"
    # 第 1、2 步的进度与日志在后续步骤开始之前就已出现，所以 progress 与 log 是交错的，
    # 不是"全部 progress 再全部 log"
    first_log_3 = next(i for i, e in enumerate(seen) if e[0] == "log" and e[1]["seq"] == 3)
    assert any(e[0] == "progress" and e[1]["done"] >= 1 for e in seen[:first_log_3])


def test_ping_when_idle(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sse, "PING_INTERVAL", 0.05)
    gates = step_job.make_gate("ping", 1)
    job_id = submit(app, steps=1, gate="ping")
    got: list[str] = []

    async def drive() -> None:
        with anyio.fail_after(30):
            async for frame in frames_of(app, job_id):
                got.append(frame)
                if frame.startswith(": ping"):
                    gates[0].set()

    anyio.run(drive)
    assert ": ping\n\n" in got
    assert parse("".join(got))[0][-1][0] == "status"


def test_generator_exits_cleanly_on_disconnect(app: FastAPI) -> None:
    gates = step_job.make_gate("dc", 1)
    job_id = submit(app, steps=1, gate="dc")

    async def drive() -> None:
        gen = frames_of(app, job_id)
        first = await gen.__anext__()
        assert first.startswith("event: progress") or first.startswith("id:")
        await gen.aclose()  # 相当于客户端断开

    try:
        anyio.run(drive)
    finally:
        gates[0].set()


# ---- snapshot 事件（规格 09 第 4.2 节） ----


def test_snapshot_event_pushed_and_replayed_on_connect(client: TestClient, app: FastAPI) -> None:
    job_id = submit(app, steps=3, live=True)
    events = read_events(client, job_id)
    snaps = [e[1] for e in events if e[0] == "snapshot"]
    assert snaps and snaps[-1] == {"kind": step_job.KIND, "step": 3}  # 最后一次必写
    assert events[-1][0] == "status"
    # 任务结束后新连接：已有快照先补发一次
    again = read_events(client, job_id)
    assert [e[1] for e in again if e[0] == "snapshot"] == [{"kind": step_job.KIND, "step": 3}]
    # 通用 GET 也带 live
    body = client.get(f"/api/v1/jobs/{job_id}").json()
    assert body["live"] == {"kind": step_job.KIND, "step": 3}


def test_no_snapshot_event_without_live(client: TestClient, app: FastAPI) -> None:
    job_id = submit(app, steps=2)
    events = read_events(client, job_id)
    assert all(e[0] != "snapshot" for e in events)
    assert client.get(f"/api/v1/jobs/{job_id}").json()["live"] is None


def test_snapshot_pushed_when_it_changes(app: FastAPI) -> None:
    gates = step_job.make_gate("snap", 1)  # 只卡第 1 步：之后的快照受 1 秒节流，不能当放行条件
    job_id = submit(app, steps=3, gate="snap", live=True)
    seen: list[Event] = []

    async def drive() -> None:
        with anyio.fail_after(30):
            async for frame in frames_of(app, job_id):
                for ev in parse(frame)[0]:
                    seen.append(ev)
                    if ev[0] == "snapshot":
                        step = ev[1]["step"]
                        if step <= len(gates):
                            gates[step - 1].set()

    anyio.run(drive)
    steps = [e[1]["step"] for e in seen if e[0] == "snapshot"]
    assert steps[0] == 1 and steps[-1] == 3 and steps == sorted(set(steps))
    assert [e[0] for e in seen][-1] == "status"


def test_job_view_returns_assist_live_shape(client: TestClient, app: FastAPI) -> None:
    live = {
        "kind": "acquire_assist",
        "items": [
            {
                "wanted_id": "w1",
                "doi": "10.1/x",
                "title": "T",
                "state": "opened",
                "via": None,
                "outcome": None,
                "citekey": None,
            }
        ],
        "extension": {
            "status": "listening",
            "port": 47615,
            "last_seen_at": None,
            "next_claim_at": None,
        },
        "paused": None,
        "watch_dir": "D:/dl",
        "deadline_at": "2026-12-08T10:00:00",
        "today_used": 1,
        "daily_limit": 10,
    }
    ctx = app.state.ctx
    job = ctx.state.job_create("acquire_assist", {})
    ctx.state.job_update(job.id, status="running")
    ctx.state.job_update(job.id, live=live)
    assert client.get(f"/api/v1/jobs/{job.id}").json()["live"] == live
    listed = client.get("/api/v1/jobs").json()
    assert next(j for j in listed if j["id"] == job.id)["live"] == live
    spec = client.get("/api/v1/openapi.json").json()
    assert "AssistLive" in spec["components"]["schemas"]
