"""REST：查新（规格 08 第 9 节）。用回放的 OpenAlex 替身，不触网。"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.discovery_env import FIELD, Q1, TODAY, FakeOpenAlex, default_works
from tests.helpers.entry_env import freeze_today, install_fakes
from tests.integration.conftest import AUTH, BASE

TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}


@pytest.fixture
def fake_oa() -> FakeOpenAlex:
    return FakeOpenAlex(default_works())


@pytest.fixture
def app(
    monkeypatch: pytest.MonkeyPatch,
    fake_oa: FakeOpenAlex,
    make_app: Callable[..., FastAPI],
    web_dist: Path,
) -> FastAPI:
    install_fakes(monkeypatch, openalex=fake_oa)
    freeze_today(monkeypatch, TODAY)
    return make_app()


def _wait(client: TestClient, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        body: dict[str, Any] = client.get(f"/api/v1/jobs/{job_id}").json()
        if body["status"] in TERMINAL:
            return body
        time.sleep(0.02)
    raise AssertionError("任务没有在 20 秒内结束")


def _run_discover(client: TestClient) -> str:
    resp = client.post("/api/v1/discovery/runs", json={"field": FIELD})
    assert resp.status_code == 202, resp.text
    job = _wait(client, resp.json()["job_id"])
    assert job["status"] == "succeeded", job
    return str(job["result"]["run_id"])


def test_fields_and_vocab_discovery(client: TestClient) -> None:
    fields = client.get("/api/v1/discovery/fields").json()
    assert [f["name"] for f in fields] == [FIELD]
    assert fields[0]["last_scanned"] is None and fields[0]["queries"]
    # discovery.yaml 的读写复用 /vocab/{name}
    text = client.get("/api/v1/vocab/discovery").json()
    assert text["text"]
    change = client.put("/api/v1/vocab/discovery", json={"text": text["text"]})
    assert change.status_code == 200


def test_plan_does_not_write(client: TestClient, app: FastAPI) -> None:
    resp = client.post("/api/v1/discovery/plan", json={"field": FIELD})
    assert resp.status_code == 200, resp.text
    plan = resp.json()
    assert plan["mode"] == "backfill" and plan["queries"] and plan["advances_watermark"] is True
    assert client.get("/api/v1/discovery/runs").json() == []
    assert client.get("/api/v1/discovery/watermarks").json()[0]["last_scanned"] is None


def test_plan_validation_and_unknown_field(client: TestClient) -> None:
    assert (
        client.post("/api/v1/discovery/plan", json={"field": FIELD, "mode": "x"}).status_code == 422
    )
    resp = client.post("/api/v1/discovery/plan", json={"field": "没有这个领域"})
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "invalid_argument"


def test_run_returns_202_with_location_then_records(client: TestClient) -> None:
    resp = client.post("/api/v1/discovery/runs", json={"field": FIELD})
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    assert resp.headers["location"] == f"/api/v1/jobs/{job_id}"
    job = _wait(client, job_id)
    assert job["kind"] == "discover" and job["status"] == "succeeded"
    run_id = job["result"]["run_id"]

    runs = client.get("/api/v1/discovery/runs").json()
    assert [r["id"] for r in runs] == [run_id]
    assert client.get("/api/v1/discovery/runs", params={"field": "别的"}).json() == []
    run = client.get(f"/api/v1/discovery/runs/{run_id}").json()
    assert run["field"] == FIELD and run["status"] == "succeeded"
    # 水位在运行后推进
    assert client.get("/api/v1/discovery/watermarks").json()[0]["last_scanned"] == TODAY.isoformat()


def test_hits_filters(client: TestClient) -> None:
    run_id = _run_discover(client)
    url = f"/api/v1/discovery/runs/{run_id}/hits"
    hits = client.get(url).json()
    assert len(hits) >= 5 and {"key", "title", "status"} <= set(hits[0])
    new = client.get(url, params={"status": "new"}).json()
    assert new and all(h["status"] == "new" for h in new)
    multi = client.get(url, params=[("status", "new"), ("status", "wanted")]).json()
    assert len(multi) >= len(new)
    cat = hits[0]["category"]
    by_cat = client.get(url, params={"category": cat}).json()
    assert by_cat and all(h["category"] == cat for h in by_cat)
    bad = client.get(url, params={"status": "nope"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_argument"


def test_unknown_run_is_404(client: TestClient) -> None:
    for method, path in (
        ("get", "/api/v1/discovery/runs/nope"),
        ("get", "/api/v1/discovery/runs/nope/hits"),
        ("post", "/api/v1/discovery/runs/nope/export"),
    ):
        resp = getattr(client, method)(path)
        assert resp.status_code == 404, path
        assert resp.json()["error"]["code"] == "not_found"


def test_export_is_downloadable_through_exports_route(client: TestClient, app: FastAPI) -> None:
    run_id = _run_discover(client)
    resp = client.post(f"/api/v1/discovery/runs/{run_id}/export")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    root: Path = app.state.library_path
    assert body["xlsx_path"].startswith("exports/discovery/") and body["xlsx_path"].endswith(
        ".xlsx"
    )
    assert (root / body["xlsx_path"]).is_file()
    dl = client.get(body["xlsx_url"])
    assert dl.status_code == 200
    assert dl.content == (root / body["xlsx_path"]).read_bytes()
    summary = client.get(body["summary_url"])
    assert summary.status_code == 200 and summary.content.decode("utf-8").strip()
    assert body["summary"].strip() == summary.content.decode("utf-8").strip()


def test_watermark_plan_then_apply(client: TestClient) -> None:
    url = f"/api/v1/discovery/watermarks/{FIELD}"
    plan = client.put(url, json={"last_scanned": "2026-06-01", "note": "手工"}).json()
    assert plan["old"] is None and plan["new"] == "2026-06-01" and plan["changed"] is True
    assert client.get("/api/v1/discovery/watermarks").json()[0]["last_scanned"] is None  # 没写
    done = client.put(url, json={"last_scanned": "2026-06-01", "note": "手工", "apply": True})
    assert done.status_code == 200, done.text
    assert done.json()["last_scanned"] == "2026-06-01"
    assert client.get("/api/v1/discovery/watermarks").json()[0]["last_scanned"] == "2026-06-01"
    bad = client.put(
        "/api/v1/discovery/watermarks/没有这个领域", json={"last_scanned": "2026-06-01"}
    )
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_argument"
    assert client.put(url, json={"last_scanned": "yesterday"}).status_code == 422


def test_requires_token(app: FastAPI) -> None:
    anon = TestClient(app, base_url=BASE)
    assert anon.get("/api/v1/discovery/fields").status_code == 401
    assert anon.post("/api/v1/acquire/plan", json={}).status_code == 401
    ok = TestClient(app, base_url=BASE, headers=AUTH)
    assert ok.get("/api/v1/discovery/fields").status_code == 200


def test_query_subset_passed_to_job(client: TestClient, fake_oa: FakeOpenAlex) -> None:
    resp = client.post("/api/v1/discovery/runs", json={"field": FIELD, "queries": [Q1]})
    job = _wait(client, resp.json()["job_id"])
    assert job["status"] == "succeeded"
    assert {c["search"] for c in fake_oa.calls} == {Q1}
    assert job["result"]["advanced_watermark"] is False
