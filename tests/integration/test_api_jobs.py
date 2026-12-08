from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers import step_job

TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}


@pytest.fixture(autouse=True)
def _kind(monkeypatch: pytest.MonkeyPatch) -> None:
    step_job.install(monkeypatch)


def _err(resp: Any) -> dict[str, Any]:
    return resp.json()["error"]  # type: ignore[no-any-return]


def wait_until(client: TestClient, job_id: str, pred: Callable[[dict[str, Any]], bool]) -> Any:
    deadline = time.monotonic() + 15
    while True:
        rec = client.get(f"/api/v1/jobs/{job_id}").json()
        if pred(rec):
            return rec
        assert time.monotonic() < deadline, rec
        time.sleep(0.02)


def submit(app: FastAPI, **params: Any) -> str:
    return str(app.state.runner.submit(step_job.KIND, params))


def test_list_show_and_filters(client: TestClient, app: FastAPI) -> None:
    ok = submit(app, steps=2)
    wait_until(client, ok, lambda r: r["status"] == "succeeded")
    bad = submit(app, steps=1, fail=True)
    wait_until(client, bad, lambda r: r["status"] == "failed")

    rec = client.get(f"/api/v1/jobs/{ok}").json()
    assert rec["kind"] == step_job.KIND and rec["result"] == {"steps": 2}
    assert rec["progress_done"] == 2 and rec["progress_total"] == 2

    jobs = client.get("/api/v1/jobs").json()
    assert {j["id"] for j in jobs} == {ok, bad}
    assert [j["id"] for j in client.get("/api/v1/jobs", params={"status": "failed"}).json()] == [
        bad
    ]
    assert len(client.get("/api/v1/jobs", params={"kind": step_job.KIND}).json()) == 2
    assert client.get("/api/v1/jobs", params={"kind": "nope"}).json() == []
    assert len(client.get("/api/v1/jobs", params={"limit": 1}).json()) == 1
    for params in ({"status": "weird"}, {"limit": 0}):
        resp = client.get("/api/v1/jobs", params=params)
        assert resp.status_code == 422 and _err(resp)["code"] == "invalid_argument"


def test_list_status_repeatable(client: TestClient, app: FastAPI) -> None:
    ok = submit(app, steps=1)
    wait_until(client, ok, lambda r: r["status"] == "succeeded")
    bad = submit(app, steps=1, fail=True)
    wait_until(client, bad, lambda r: r["status"] == "failed")

    both = client.get("/api/v1/jobs", params=[("status", "failed"), ("status", "succeeded")])
    assert {j["id"] for j in both.json()} == {ok, bad}
    only = client.get("/api/v1/jobs", params=[("status", "failed"), ("status", "running")])
    assert [j["id"] for j in only.json()] == [bad]
    resp = client.get("/api/v1/jobs", params=[("status", "failed"), ("status", "weird")])
    assert resp.status_code == 422


def test_show_missing_404(client: TestClient) -> None:
    for url in ("/api/v1/jobs/nope", "/api/v1/jobs/nope/logs"):
        resp = client.get(url)
        assert resp.status_code == 404 and _err(resp)["code"] == "job_not_found"


def test_logs_after(client: TestClient, app: FastAPI) -> None:
    job_id = submit(app, steps=3)
    wait_until(client, job_id, lambda r: r["status"] == "succeeded")
    logs = client.get(f"/api/v1/jobs/{job_id}/logs").json()
    assert [(x["seq"], x["text"]) for x in logs] == [(1, "step 1"), (2, "step 2"), (3, "step 3")]
    after = client.get(f"/api/v1/jobs/{job_id}/logs", params={"after": 2}).json()
    assert [x["seq"] for x in after] == [3]
    assert client.get(f"/api/v1/jobs/{job_id}/logs", params={"after": -1}).status_code == 422


def test_cancel_reaches_adapter_backoff_via_cancel_check(client: TestClient, app: FastAPI) -> None:
    """任务执行器给适配器层设了 cancel_check：长等待里取消能生效，终态为 cancelled 而非 failed。"""
    job_id = submit(app, backoff=True)
    wait_until(client, job_id, lambda r: r["status"] == "running")
    client.post(f"/api/v1/jobs/{job_id}/cancel")
    rec = wait_until(client, job_id, lambda r: r["status"] in TERMINAL)
    assert rec["status"] == "cancelled"


def test_cancel_running_job_and_clear_marker(client: TestClient, app: FastAPI) -> None:
    job_id = submit(app, hold=True)
    wait_until(client, job_id, lambda r: r["status"] == "running")
    resp = client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert resp.status_code == 202
    assert resp.json()["requested"] is True
    rec = wait_until(client, job_id, lambda r: r["status"] in TERMINAL)
    assert rec["status"] == "cancelled"
    assert app.state.ctx.state.job_cancel_requested(job_id) is False
    # 已结束的任务再取消：不报错，requested=false
    again = client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert again.status_code == 202 and again.json()["requested"] is False
    assert again.json()["job"]["status"] == "cancelled"
    assert app.state.ctx.state.job_cancel_requested(job_id) is False


def test_cancel_missing_404(client: TestClient) -> None:
    resp = client.post("/api/v1/jobs/nope/cancel")
    assert resp.status_code == 404 and _err(resp)["code"] == "job_not_found"


def test_resume_cancelled_job(client: TestClient, app: FastAPI) -> None:
    job_id = submit(app, hold=True)
    wait_until(client, job_id, lambda r: r["status"] == "running")
    client.post(f"/api/v1/jobs/{job_id}/cancel")
    wait_until(client, job_id, lambda r: r["status"] == "cancelled")

    # 续跑沿用原参数（hold），所以新任务也要取消掉才会结束
    resp = client.post(f"/api/v1/jobs/{job_id}/resume")
    assert resp.status_code == 202
    new_id = resp.json()["job_id"]
    assert new_id != job_id and resp.headers["location"] == f"/api/v1/jobs/{new_id}"
    new = client.get(f"/api/v1/jobs/{new_id}").json()
    assert new["params"]["resumed_from"] == job_id
    client.post(f"/api/v1/jobs/{new_id}/cancel")
    wait_until(client, new_id, lambda r: r["status"] in TERMINAL)


def test_resume_errors(client: TestClient, app: FastAPI) -> None:
    done = submit(app, steps=1)
    wait_until(client, done, lambda r: r["status"] == "succeeded")
    resp = client.post(f"/api/v1/jobs/{done}/resume")  # 成功的任务不能续
    assert resp.status_code == 422 and _err(resp)["code"] == "invalid_argument"
    resp = client.post("/api/v1/jobs/nope/resume")
    assert resp.status_code == 404 and _err(resp)["code"] == "job_not_found"


def test_jobs_require_token(anon: TestClient) -> None:
    assert anon.get("/api/v1/jobs").status_code == 401
    assert anon.post("/api/v1/jobs/x/cancel").status_code == 401


# ---- library/open 与运行中任务 ----


def test_library_open_locked_while_job_running(
    client: TestClient, app: FastAPI, tmp_path: Path
) -> None:
    target = tmp_path / "other"
    assert client.post("/api/v1/library/init", json={"path": str(target), "name": "o"}).is_success
    job_id = submit(app, hold=True)
    wait_until(client, job_id, lambda r: r["status"] == "running")

    resp = client.post("/api/v1/library/open", json={"path": str(target)})
    assert resp.status_code == 423 and _err(resp)["code"] == "locked"
    assert _err(resp)["details"]["active_jobs"] == [job_id]
    assert client.get("/api/v1/library").json()["name"] != "o"

    resp = client.post("/api/v1/library/open", json={"path": str(target), "force": True})
    assert resp.status_code == 200 and resp.json()["name"] == "o"
    assert client.get("/api/v1/library").json()["name"] == "o"
