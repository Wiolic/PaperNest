"""网址入库与网页快照的 REST（规格 10b 第 6 节）：全部替身，不触网。"""

from __future__ import annotations

import time
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from papernest.services.ingest_web import apply_ingest_urls, plan_ingest_urls
from tests.helpers.web_ingest_env import FakeWeb, WebLLM, html_page, make_web_ctx

DOC = "https://docs.example.org/guide"
SHELL = "https://spa.example.net/app"
TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}


def _install_web(app: FastAPI) -> None:
    app.state.ctx.web = FakeWeb(
        {
            DOC: html_page("tech_doc.html", DOC),
            SHELL: html_page("js_shell.html", SHELL),
        }
    )


def test_plan_returns_routes_and_reasons(client: TestClient, app: FastAPI) -> None:
    _install_web(app)
    r = client.post("/api/v1/ingest/urls/plan", json={"urls": [DOC, SHELL, "ftp://x.org/a"]})
    assert r.status_code == 200
    body = r.json()
    routes = {it["url"]: it for it in body["items"]}
    assert routes[DOC]["route"] == "webpage" and routes[DOC]["selectable"] is True
    assert routes[SHELL]["route"] == "too_short" and routes[SHELL]["selectable"] is False
    assert routes[SHELL]["reason"]
    invalid = [it for it in body["items"] if it["route"] == "invalid"]
    assert len(invalid) == 1  # 单条非法网址不让整批失败
    assert body["llm_calls"] == 1


def test_plan_rejects_empty_and_too_many(client: TestClient, app: FastAPI) -> None:
    _install_web(app)
    assert client.post("/api/v1/ingest/urls/plan", json={"urls": []}).status_code == 422
    many = [f"https://a.example.org/{i}" for i in range(21)]
    r = client.post("/api/v1/ingest/urls/plan", json={"urls": many})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "invalid_argument"


def test_plan_requires_token(anon: TestClient) -> None:
    assert anon.post("/api/v1/ingest/urls/plan", json={"urls": [DOC]}).status_code == 401


def test_apply_unknown_plan_is_plan_expired(client: TestClient) -> None:
    r = client.post("/api/v1/ingest/urls/apply", json={"plan_id": "0123456789ab"})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["reason"] == "plan_expired"


def test_apply_returns_202_with_location(client: TestClient, app: FastAPI) -> None:
    _install_web(app)
    plan = client.post("/api/v1/ingest/urls/plan", json={"urls": [DOC]}).json()
    r = client.post("/api/v1/ingest/urls/apply", json={"plan_id": plan["plan_id"], "selected": [0]})
    assert r.status_code == 202
    job_id = r.json()["job_id"]
    assert r.headers["Location"] == f"/api/v1/jobs/{job_id}"
    # 后台执行器没有 LLM 替身，任务会失败；只等它结束，免得线程在测试后还在跑
    status: Any = ""
    for _ in range(100):
        status = client.get(f"/api/v1/jobs/{job_id}").json()["status"]
        if status in TERMINAL:
            break
        time.sleep(0.1)
    assert status in TERMINAL


def test_apply_bad_index_is_422(client: TestClient, app: FastAPI) -> None:
    _install_web(app)
    plan = client.post("/api/v1/ingest/urls/plan", json={"urls": [DOC]}).json()
    r = client.post("/api/v1/ingest/urls/apply", json={"plan_id": plan["plan_id"], "selected": [9]})
    assert r.status_code == 422


def _ingest_webpage(app: FastAPI) -> str:
    """用替身把 DOC 入库成网页条目，返回 citekey。"""
    ctx = make_web_ctx(
        app.state.library_path, FakeWeb({DOC: html_page("tech_doc.html", DOC)}), WebLLM()
    )
    try:
        plan = plan_ingest_urls(ctx, [DOC])
        rec = apply_ingest_urls(ctx, plan.plan_id)
        assert rec.status == "succeeded", rec.error
        assert rec.result is not None
        [res] = rec.result["results"]
        assert res["outcome"] == "ingested"
        return str(res["citekey"])
    finally:
        ctx.close()


def test_snapshot_headers_and_404s(client: TestClient, app: FastAPI) -> None:
    ck = _ingest_webpage(app)
    r = client.get(f"/api/v1/papers/{ck}/snapshot")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["content-security-policy"] == "sandbox"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert b"<html" in r.content.lower()
    # 主文件下载路由取到的同一份 html 也带沙箱头
    f = client.get(f"/api/v1/papers/{ck}/files/{ck}.html")
    assert f.status_code == 200 and f.headers["content-security-policy"] == "sandbox"
    # 非网页条目、不存在的条目都是 404
    existing = client.get("/api/v1/papers", params={"limit": 50}).json()["items"]
    other = next(p["citekey"] for p in existing if p["entry_type"] != "webpage")
    assert client.get(f"/api/v1/papers/{other}/snapshot").status_code == 404
    assert client.get("/api/v1/papers/2020-Nature-Nosuch-Paper/snapshot").status_code == 404


def test_snapshot_requires_token(anon: TestClient) -> None:
    assert anon.get("/api/v1/papers/x/snapshot").status_code == 401
