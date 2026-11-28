"""全流程（规格 06 第 6 节第 1 条）：上传 -> 入库任务 -> SSE -> 审核 -> 裁决 -> 文献列表。

app 默认是 offline、没有 LLM；这里在 create_app 之后把 app.state 上的运行时换成带替身 LLM 与
Crossref 回放的 ServiceContext 和 JobRunner（不改 src/）。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from papernest.interfaces.api import sse
from papernest.services.jobs import JobRunner
from tests.helpers.flow_env import (
    C01_CITEKEY,
    FLOW_FILES,
    FLOW_NAMES,
    fixture_ctx_factory,
    flow_sources,
)
from tests.helpers.ingest_fixture import FixtureLLM
from tests.integration.conftest import AUTH, BASE

API = "/api/v1"


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sse, "POLL_INTERVAL", 0.05)


@pytest.fixture
def flow(
    make_app: Callable[..., FastAPI], small_lib_path: Path, tmp_path: Path
) -> Iterator[tuple[TestClient, FixtureLLM, dict[str, Path]]]:
    app = make_app()
    llm = FixtureLLM()
    factory = fixture_ctx_factory(small_lib_path, llm)
    old_runner: JobRunner = app.state.runner
    old_ctx = app.state.ctx
    app.state.ctx = factory()
    app.state.runner = JobRunner(factory)
    old_runner.shutdown(wait=False)
    old_ctx.close()  # 生命周期收尾时关闭的是 app.state 上当下的实例（即替身那套）
    yield TestClient(app, base_url=BASE, headers=AUTH), llm, flow_sources(tmp_path / "scratch")


def _events(client: TestClient, job_id: str) -> list[tuple[str, dict[str, Any]]]:
    with client.stream("GET", f"{API}/jobs/{job_id}/events") as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())
    out: list[tuple[str, dict[str, Any]]] = []
    for frame in body.split("\n\n"):
        if not frame.strip() or frame.startswith(":"):
            continue
        fields = dict(line.split(": ", 1) for line in frame.split("\n"))
        out.append((fields["event"], json.loads(fields["data"])))
    return out


def test_upload_ingest_review_resolve_flow(
    flow: tuple[TestClient, FixtureLLM, dict[str, Path]],
) -> None:
    client, llm, files = flow
    base_total = client.get(f"{API}/papers").json()["total"]

    # 1) 上传三个样例
    resp = client.post(
        f"{API}/inbox",
        files=[
            ("files", (files[fid].name, files[fid].read_bytes(), "application/pdf"))
            for fid in FLOW_FILES
        ],
    )
    assert resp.status_code == 201, resp.text
    assert [f["path"] for f in resp.json()["files"]] == [FLOW_NAMES[fid] for fid in FLOW_FILES]
    assert {i["path"] for i in client.get(f"{API}/inbox").json()} == set(FLOW_NAMES.values())

    # 2) 启动入库（预览不调 LLM）；202 + Location
    plan = client.post(f"{API}/ingest/plan", json={})
    assert plan.status_code == 200 and len(plan.json()["files"]) == 3
    assert llm.count() == 0
    resp = client.post(f"{API}/ingest", json={})
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    assert resp.headers["location"] == f"{API}/jobs/{job_id}"

    # 3) SSE 读到终态
    events = _events(client, job_id)
    kinds = [e[0] for e in events]
    assert kinds[-1] == "status" and kinds.count("status") == 1
    assert "progress" in kinds
    status = events[-1][1]
    assert status["status"] == "succeeded" and status["error"] is None
    report = status["result"]
    assert [i["citekey"] for i in report["ingested"]] == [C01_CITEKEY]
    assert len(report["review"]) == 2 and report["errors"] == []

    # 4) 任务详情与 LLM 调用：c01、c14 各一次，c12 扫描件不调
    job = client.get(f"{API}/jobs/{job_id}").json()
    assert job["status"] == "succeeded" and job["kind"] == "ingest"
    assert (llm.count("c01"), llm.count("c14"), llm.count("c12")) == (1, 1, 0)
    assert client.get(f"{API}/papers").json()["total"] == base_total + 1

    # 5) 审核队列：两条，类型与载荷
    items = client.get(f"{API}/reviews").json()
    assert sorted(i["kind"] for i in items) == ["metadata_missing", "needs_ocr"]
    assert {i["id"] for i in items} == set(report["review"])
    assert all(i["status"] == "open" and i["job_id"] == job_id for i in items)
    missing = next(i for i in items if i["kind"] == "metadata_missing")
    ocr = next(i for i in items if i["kind"] == "needs_ocr")
    assert client.get(f"{API}/reviews", params={"kind": "needs_ocr"}).json()[0]["id"] == ocr["id"]
    detail = client.get(f"{API}/reviews/{missing['id']}").json()
    assert detail["actions"] == ["ingest", "skip", "exclude"]

    # 6) 裁决：补年份入库；扫描件 keep（留在库里不入文献表）
    res = client.post(
        f"{API}/reviews/{missing['id']}/resolve", json={"action": "ingest", "year": 2024}
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["item"]["status"] == "resolved" and body["item"]["decided_by"] == "user:web"
    assert body["citekey"].startswith("2024-Joule-")
    res = client.post(f"{API}/reviews/{ocr['id']}/resolve", json={"action": "keep"})
    assert res.status_code == 200 and res.json()["citekey"] is None
    # 已裁决的条目再裁决：冲突
    again = client.post(f"{API}/reviews/{missing['id']}/resolve", json={"action": "skip"})
    assert again.status_code == 409 and again.json()["error"]["code"] == "review_closed"

    # 7) 文献列表：基础篇数 + 2；新入库的两篇都在
    listing = client.get(f"{API}/papers", params={"limit": 200}).json()
    assert listing["total"] == base_total + 2
    keys = {p["citekey"] for p in listing["items"]}
    assert {C01_CITEKEY, body["citekey"]} <= keys
    assert client.get(f"{API}/reviews").json() == []
    shown = client.get(f"{API}/papers/{C01_CITEKEY}")
    assert shown.status_code == 200
