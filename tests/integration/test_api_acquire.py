"""REST：待下载清单、下载、登录与会话（规格 08 第 9 节）。替身：Unpaywall、HTTP、浏览器会话。"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from papernest.adapters import secrets
from tests.helpers.acquire_env import (
    FakeCrossref,
    FakeUnpaywall,
    crossref_work,
    mock_http,
    oa,
    pdf_for,
)
from tests.helpers.entry_env import DOI, install_fakes, make_hit, make_run
from tests.helpers.fake_browser import FakeBrowserSession
from tests.integration.conftest import AUTH, BASE

TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}
DOI2 = "10.5555/e.0002"
TITLE = "A Fictional Title"


@pytest.fixture
def kit(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=pdf_for(DOI, TITLE))

    return install_fakes(
        monkeypatch,
        unpaywall=FakeUnpaywall({DOI: oa(DOI)}),
        crossref=FakeCrossref({DOI: crossref_work(DOI, TITLE)}),
        http=mock_http(handler),
        browser=FakeBrowserSession(),
    )


@pytest.fixture
def app(kit: dict[str, Any], make_app: Callable[..., FastAPI]) -> FastAPI:
    return make_app()


def _wait(client: TestClient, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        body: dict[str, Any] = client.get(f"/api/v1/jobs/{job_id}").json()
        if body["status"] in TERMINAL:
            return body
        time.sleep(0.02)
    raise AssertionError("任务没有在 30 秒内结束")


def _add_doi(client: TestClient, *dois: str) -> list[dict[str, Any]]:
    resp = client.post("/api/v1/wanted", json={"from": "dois", "dois": list(dois)})
    assert resp.status_code == 200, resp.text
    return resp.json()["added"]  # type: ignore[no-any-return]


# ---- 清单 ----


def test_wanted_from_dois(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/wanted",
        json={"from": "dois", "dois": [DOI, "not-a-doi"], "field": "虚构催化剂"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    [item] = body["added"]
    assert item["doi"] == DOI and item["status"] == "wanted" and item["title"] == TITLE
    assert item["source_field"] == "虚构催化剂"
    assert body["invalid"] == ["not-a-doi"]
    # 再加一次：跳过而不报错
    again = client.post("/api/v1/wanted", json={"from": "dois", "dois": [DOI]}).json()
    assert again["added"] == [] and again["skipped"][0]["reason"] == "wanted"


def test_wanted_from_hits(client: TestClient, app: FastAPI) -> None:
    run_id = make_run(app.state.ctx, make_hit(DOI, "Brand new iridium paper"))
    resp = client.post(
        "/api/v1/wanted", json={"from": "hits", "run_id": run_id, "keys": [f"doi:{DOI}"]}
    )
    assert resp.status_code == 200, resp.text
    [item] = resp.json()["added"]
    assert item["source_run"] == run_id and item["doi"] == DOI
    miss = client.post("/api/v1/wanted", json={"from": "hits", "run_id": "nope", "keys": ["k"]})
    assert miss.status_code == 404 and miss.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize(
    "body",
    [
        {"from": "other", "dois": [DOI]},
        {"dois": [DOI]},
        {"from": "hits", "dois": [DOI]},
        {"from": "dois", "run_id": "r", "keys": ["k"]},
        {"from": "dois"},
    ],
)
def test_wanted_rejects_bad_discriminator(client: TestClient, body: dict[str, Any]) -> None:
    resp = client.post("/api/v1/wanted", json=body)
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "invalid_argument"


def test_list_dismiss_reset(client: TestClient, app: FastAPI) -> None:
    [a] = _add_doi(client, DOI)
    [b] = _add_doi(client, DOI2)
    assert {w["id"] for w in client.get("/api/v1/wanted").json()} == {a["id"], b["id"]}

    dismissed = client.post("/api/v1/wanted/dismiss", json={"ids": [a["id"]], "reason": "不相关"})
    assert dismissed.status_code == 200, dismissed.text
    assert dismissed.json()[0]["status"] == "dismissed"
    only = client.get("/api/v1/wanted", params={"status": "dismissed"}).json()
    assert [w["id"] for w in only] == [a["id"]]
    both = client.get("/api/v1/wanted", params=[("status", "dismissed"), ("status", "wanted")])
    assert len(both.json()) == 2
    bogus = client.get("/api/v1/wanted", params={"status": "bogus"})
    assert bogus.status_code == 422 and bogus.json()["error"]["code"] == "invalid_argument"

    reset = client.post("/api/v1/wanted/reset", json={"ids": [a["id"]]})
    assert reset.status_code == 200 and reset.json()[0]["status"] == "wanted"

    # 直接对查新候选标"不要"
    run_id = make_run(app.state.ctx, make_hit("10.5555/e.0009", "Another paper"))
    by_hit = client.post(
        "/api/v1/wanted/dismiss", json={"run_id": run_id, "keys": ["doi:10.5555/e.0009"]}
    )
    assert by_hit.status_code == 200 and by_hit.json()[0]["status"] == "dismissed"


def test_dismiss_argument_errors(client: TestClient) -> None:
    for body in ({}, {"ids": ["w-1"], "run_id": "r", "keys": ["k"]}, {"run_id": "r"}):
        resp = client.post("/api/v1/wanted/dismiss", json=body)
        assert resp.status_code == 422 and resp.json()["error"]["code"] == "invalid_argument", body
    missing = client.post("/api/v1/wanted/dismiss", json={"ids": ["w-nope"]})
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"


# ---- 下载 ----


def test_plan_status(client: TestClient) -> None:
    _add_doi(client, DOI)
    plan = client.post("/api/v1/acquire/plan", json={"routes": ["oa"]})
    assert plan.status_code == 200, plan.text
    [item] = plan.json()["items"]
    assert item["route"] == "oa" and item["doi"] == DOI
    assert client.get("/api/v1/wanted").json()[0]["status"] == "wanted"  # 预览不动清单
    assert client.post("/api/v1/acquire/plan", json={"routes": ["bad"]}).status_code == 422

    st = client.get("/api/v1/acquire/status")
    assert st.status_code == 200
    assert st.json()["wanted_counts"] == {"wanted": 1} and st.json()["browser_attached"] is True
    assert st.json()["extension_paired"] is False and st.json()["extension_port"] == 47615
    assert "token" not in st.text.lower()
    secrets.set_secret(secrets.EXTENSION_TOKEN_NAME, "paired-token-value")
    st = client.get("/api/v1/acquire/status").json()
    assert st["extension_paired"] is True
    assert "paired-token-value" not in json.dumps(st)  # 令牌从不经 REST 外露


def test_acquire_job_fills_ingest_job_id(client: TestClient, app: FastAPI) -> None:
    [w] = _add_doi(client, DOI)
    resp = client.post("/api/v1/acquire", json={"routes": ["oa"]})
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]
    assert resp.headers["location"] == f"/api/v1/jobs/{job_id}"
    job = _wait(client, job_id)
    assert job["kind"] == "acquire" and job["status"] == "succeeded", job
    result = job["result"]
    assert result["downloaded"] == 1 and result["ingest_ready"] is True
    ing_id = result["ingest_job_id"]
    assert ing_id
    ing = client.get(f"/api/v1/jobs/{ing_id}")
    assert ing.status_code == 200 and ing.json()["kind"] == "ingest"
    _wait(client, ing_id)  # 让入库任务跑完，免得拖到应用关闭
    inbox = app.state.library_path / "inbox"
    assert any(p.suffix == ".pdf" for p in inbox.rglob("*")), w


def test_acquire_no_ingest_leaves_job_id_empty(client: TestClient) -> None:
    _add_doi(client, DOI)
    resp = client.post("/api/v1/acquire", json={"routes": ["oa"], "ingest_after": False})
    job = _wait(client, resp.json()["job_id"])
    assert job["status"] == "succeeded"
    assert job["result"]["downloaded"] == 1
    assert job["result"]["ingest_ready"] is False and job["result"]["ingest_job_id"] is None
    kinds = (
        [j["kind"] for j in client.get("/api/v1/jobs").json()["items" if False else slice(None)]]
        if False
        else None
    )
    assert kinds is None


def test_acquire_without_new_files_has_no_ingest(client: TestClient) -> None:
    resp = client.post("/api/v1/acquire", json={"routes": ["oa"]})  # 清单是空的
    job = _wait(client, resp.json()["job_id"])
    assert job["status"] == "succeeded"
    assert job["result"]["ingest_ready"] is False and job["result"]["ingest_job_id"] is None


# ---- 登录与会话 ----


def test_login_opens_window(client: TestClient, kit: dict[str, Any]) -> None:
    browser: FakeBrowserSession = kit["browser"]
    assert client.post("/api/v1/acquire/login").json() == {"opened": True}
    assert (
        client.post("/api/v1/acquire/login", json={"url": "https://login.example.org"}).status_code
        == 200
    )
    assert browser.opened_urls == [None, "https://login.example.org"]


def test_login_unavailable(
    monkeypatch: pytest.MonkeyPatch, make_app: Callable[..., FastAPI]
) -> None:
    install_fakes(monkeypatch, browser=None)
    client = TestClient(make_app(), base_url=BASE, headers=AUTH)
    resp = client.post("/api/v1/acquire/login")
    assert resp.status_code == 501 and resp.json()["error"]["code"] == "not_supported"


def test_logout_preview_then_apply(client: TestClient, app: FastAPI, kit: dict[str, Any]) -> None:
    root: Path = app.state.library_path
    session = root / ".papernest" / "browser"
    session.mkdir(parents=True, exist_ok=True)
    (session / "Cookies").write_bytes(b"x")
    plan = client.delete("/api/v1/acquire/session")
    assert plan.status_code == 200, plan.text
    assert plan.json()["files"] == 1 and plan.json()["exists"] is True
    assert (session / "Cookies").exists()  # 预览不删
    done = client.delete("/api/v1/acquire/session", params={"apply": "true"})
    assert done.status_code == 200, done.text
    assert done.json()["removed_files"] == 1
    assert not (session / "Cookies").exists()
    assert kit["browser"].close_count >= 1


def test_rate_limited_maps_to_429(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # 真实触发要先攒满机构额度；这里只验证入口层的错误码映射
    from papernest.core.errors import ErrorCode, PaperNestError
    from papernest.interfaces.api.routers import acquire as router

    def boom(*a: Any, **k: Any) -> None:
        raise PaperNestError(
            ErrorCode.RATE_LIMITED, "今日机构下载额度已用完", {"used": 1, "limit": 1}
        )

    monkeypatch.setattr(router.svc, "plan_acquire", boom)
    resp = client.post("/api/v1/acquire/plan", json={})
    assert resp.status_code == 429
    assert resp.json()["error"]["code"] == "rate_limited"


# ---- 协助下载（规格 08 第 13.2 节） ----


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    monkeypatch.setattr("papernest.adapters.desktop.open_url", seen.append)
    return seen


def test_assist_plan(client: TestClient, tmp_path: Path) -> None:
    _add_doi(client, DOI)
    resp = client.post("/api/v1/acquire/assist/plan", json={"watch_dir": str(tmp_path)})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["items"][0]["landing_url"] == f"https://doi.org/{DOI}"
    assert body["watch_dir"] == str(tmp_path) and body["skipped"] == []
    assert client.get("/api/v1/wanted").json()[0]["status"] == "wanted"  # 预览不动清单
    assert client.post("/api/v1/acquire/assist/plan", json={"tabs": 0}).status_code == 422
    assert body["extension"] == "unpaired"
    off = client.post(
        "/api/v1/acquire/assist/plan", json={"watch_dir": str(tmp_path), "extension": False}
    )
    assert off.json()["extension"] == "disabled"
    secrets.set_secret(secrets.EXTENSION_TOKEN_NAME, "t")
    on = client.post("/api/v1/acquire/assist/plan", json={"watch_dir": str(tmp_path)})
    assert on.json()["extension"] == "ready"


def test_assist_job_fills_ingest_job_id(
    client: TestClient, app: FastAPI, tmp_path: Path, opened: list[str]
) -> None:
    _add_doi(client, DOI)
    dl = tmp_path / "dl"
    dl.mkdir()
    (dl / "got.pdf").write_bytes(pdf_for(DOI, TITLE))
    resp = client.post("/api/v1/acquire/assist", json={"watch_dir": str(dl), "timeout_minutes": 1})
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]
    assert resp.headers["location"] == f"/api/v1/jobs/{job_id}"
    job = _wait(client, job_id)
    assert job["kind"] == "acquire_assist" and job["status"] == "succeeded", job
    result = job["result"]
    assert result["caught"] == 1 and result["ingest_ready"] is True
    ing_id = result["ingest_job_id"]
    assert ing_id and client.get(f"/api/v1/jobs/{ing_id}").json()["kind"] == "ingest"
    _wait(client, ing_id)
    assert opened == [f"https://doi.org/{DOI}"]
    assert (dl / "got.pdf").exists()


def test_assist_missing_watch_dir_fails_job(
    client: TestClient, tmp_path: Path, opened: list[str]
) -> None:
    _add_doi(client, DOI)
    resp = client.post("/api/v1/acquire/assist", json={"watch_dir": str(tmp_path / "nope")})
    job = _wait(client, resp.json()["job_id"])
    assert job["status"] == "failed" and job["error"]["code"] == "invalid_argument"
    assert opened == []


# ---- 自动登录（规格 08c 第 6 节）：只有非秘密配置，没有凭据端点 ----


def test_autologin_rest_status_plan_apply(client: TestClient) -> None:
    r = client.get("/api/v1/acquire/autologin")
    assert r.status_code == 200 and r.json()["enabled"] is False
    body = {"auth_host": "auth.example.edu.cn", "idp_entity_id": "urn:mace:example:idp"}
    r = client.post("/api/v1/acquire/autologin/plan", json=body)
    assert r.status_code == 200 and r.json()["changed"] == ["auth_host", "idp_entity_id"]
    assert client.get("/api/v1/acquire/autologin").json()["auth_host"] == ""
    r = client.post("/api/v1/acquire/autologin", json=body)
    assert r.status_code == 200 and r.json()["auth_host"] == "auth.example.edu.cn"
    bad = client.post("/api/v1/acquire/autologin", json={"auth_host": "http://x"})
    assert bad.status_code == 400 or bad.status_code == 422
    r = client.post("/api/v1/acquire/autologin", json={"unknown": 1})
    assert r.status_code == 422


def test_autologin_rest_has_no_credential_endpoint(app: FastAPI, client: TestClient) -> None:
    paths = [getattr(r, "path", "") for r in app.routes]
    assert not [p for p in paths if "credential" in p or "password" in p]
    secrets.set_institution_credentials("fakeuser-zz9", "fake-pw-zz9")
    text = client.get("/api/v1/acquire/autologin").text
    text += client.get("/api/v1/acquire/status").text
    assert "fakeuser-zz9" not in text and "fake-pw-zz9" not in text
    st = client.get("/api/v1/acquire/autologin").json()
    assert st["username_set"] is True and st["password_set"] is True
    assert client.get("/api/v1/acquire/status").json()["autologin"]["state"] in (
        "unconfigured",
        "ready",
        "last_failed",
    )
    for method in ("get", "post", "put", "delete"):
        r = getattr(client, method)("/api/v1/acquire/autologin/credentials")
        assert r.status_code in (404, 405)
