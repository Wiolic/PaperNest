"""阶段 9 前端补口的 REST 路由（规格 09 第 4、7 节）。"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from papernest.adapters import secrets
from papernest.core.library import load_user_config
from papernest.services import acquire as acquire_service
from papernest.services import acquire_extension
from tests.integration.conftest import MemoryKeyring

CK = "2024-ACSNano-Quantum-Dot-Array"  # 有主文件与两个 SI
CK_NO_FILE = "unknown-unknown-Sparse-Record"


def _err(resp: Any) -> dict[str, Any]:
    return resp.json()["error"]  # type: ignore[no-any-return]


@pytest.fixture
def opened(app: FastAPI) -> list[Path]:
    got: list[Path] = []
    app.state.ctx.opener = got.append
    return got


# ---- overview ----


def test_overview_fields(client: TestClient, app: FastAPI, mem_keyring: MemoryKeyring) -> None:
    body = client.get("/api/v1/overview").json()
    lib = client.get("/api/v1/library").json()
    assert body["library"] == lib
    assert body["papers_total"] == lib["papers"] == 12
    want_pdf = client.get("/api/v1/papers", params={"has_pdf": True, "limit": 1}).json()["total"]
    assert body["papers_with_pdf"] == want_pdf and want_pdf > 0
    assert body["inbox_files"] == len(client.get("/api/v1/inbox").json())
    assert body["reviews_open"] == len(client.get("/api/v1/reviews").json())
    assert body["keywords_total"] > 0
    recent = client.get("/api/v1/papers", params={"sort": "added_desc", "limit": 5}).json()
    assert [r["citekey"] for r in body["recent"]] == [r["citekey"] for r in recent["items"]]
    assert len(body["recent"]) == 5
    assert body["wanted_counts"] == client.get("/api/v1/acquire/status").json()["wanted_counts"]
    assert body["jobs_running"] == 0
    assert body["llm_key_set"] is False
    assert body["usage_7d"] == []


def test_overview_counts_follow_state(
    client: TestClient, app: FastAPI, mem_keyring: MemoryKeyring
) -> None:
    ctx = app.state.ctx
    ctx.state.usage_add(
        at=datetime.now(),
        job_id=None,
        tier="extract",
        model="m",
        prompt_tokens=5,
        completion_tokens=7,
    )
    ctx.state.job_create("x", {})  # queued
    secrets.set_secret(secrets.LLM_KEY_NAME, "sk-fake-for-test")
    body = client.get("/api/v1/overview").json()
    assert body["jobs_running"] == 1 and body["llm_key_set"] is True
    assert body["usage_7d"][0]["prompt_tokens"] == 5


def test_overview_requires_token(anon: TestClient) -> None:
    assert anon.get("/api/v1/overview").status_code == 401


# ---- facets ----


def test_facets_unfiltered_matches_index(client: TestClient, app: FastAPI) -> None:
    body = client.get("/api/v1/papers/facets").json()
    assert set(body) == {"tags", "journals", "years", "types", "status"}
    assert sum(f["count"] for f in body["status"]) == 12
    assert body == app.state.ctx.index.facets().model_dump(mode="json")


def test_facets_follow_filter(client: TestClient) -> None:
    allp = client.get("/api/v1/papers/facets").json()
    year = allp["years"][0]["value"]
    body = client.get("/api/v1/papers/facets", params={"year_from": year, "year_to": year}).json()
    assert [f["value"] for f in body["years"]] == [year]
    assert body["years"][0]["count"] == allp["years"][0]["count"]
    listing = client.get("/api/v1/papers", params={"year_from": year, "year_to": year}).json()
    assert sum(f["count"] for f in body["status"]) == listing["total"]
    # 含文本检索的筛选也走同一套条件
    q = client.get("/api/v1/papers/facets", params={"text": "Quantum"}).json()
    hit = client.get("/api/v1/papers", params={"text": "Quantum"}).json()
    assert sum(f["count"] for f in q["status"]) == hit["total"] >= 1
    none = client.get("/api/v1/papers/facets", params={"text": "zzzznotthere"}).json()
    assert none["tags"] == [] and none["status"] == []


def test_facets_is_not_shadowed_by_citekey_route(client: TestClient) -> None:
    assert client.get("/api/v1/papers/facets").status_code == 200


# ---- open ----


def test_open_pdf_note_si(client: TestClient, app: FastAPI, opened: list[Path]) -> None:
    r = client.post(f"/api/v1/papers/{CK}/open", json={"which": "pdf"})
    assert r.status_code == 200 and r.json() == {"opened": f"{CK}.pdf"}
    r = client.post(f"/api/v1/papers/{CK}/open", json={"which": "si", "si": 2})
    assert r.json() == {"opened": f"{CK}_SI2.docx"}
    r = client.post(f"/api/v1/papers/{CK}/open", json={"which": "note"})
    assert r.json() == {"opened": f"{CK}.md"}
    lib = app.state.ctx.library
    assert opened == [lib.main_file(CK), lib.si_files(CK)[1], lib.note_path(CK)]
    assert str(lib.root) not in json.dumps(r.json())  # 不返回绝对路径


def test_open_errors(client: TestClient, opened: list[Path]) -> None:
    r = client.post("/api/v1/papers/2099-No-Such/open", json={"which": "pdf"})
    assert r.status_code == 404 and _err(r)["code"] == "citekey_not_found"
    r = client.post(f"/api/v1/papers/{CK}/open", json={"which": "si", "si": 9})
    assert r.status_code == 404 and _err(r)["code"] == "source_missing"
    r = client.post(f"/api/v1/papers/{CK_NO_FILE}/open", json={"which": "pdf"})
    assert r.status_code == 404
    r = client.post(f"/api/v1/papers/{CK}/open", json={"which": "si"})
    assert r.status_code == 422 and _err(r)["code"] == "invalid_argument"
    r = client.post(f"/api/v1/papers/{CK}/open", json={"which": "../../etc/passwd"})
    assert r.status_code == 422
    assert opened == []  # 出错时不打开任何东西


# ---- library/recent ----


def test_library_recent(client: TestClient, tmp_path: Path) -> None:
    assert client.get("/api/v1/library/recent").json() == []
    ghost = tmp_path / "gone"
    from papernest.core.library import save_user_config

    cfg = load_user_config()
    here = str(Path(client.get("/api/v1/library").json()["root"]))
    cfg.recent_libraries = [here, str(ghost)]
    save_user_config(cfg)
    body = client.get("/api/v1/library/recent").json()
    assert body == [{"path": here, "exists": True}, {"path": str(ghost), "exists": False}]


def test_library_info_has_fields(client: TestClient) -> None:
    body = client.get("/api/v1/library").json()
    assert {"root", "name", "format_version", "papers"} <= set(body)


# ---- 扩展配对 ----


@pytest.fixture
def pair_env(mem_keyring: MemoryKeyring) -> MemoryKeyring:
    return mem_keyring


def test_pair_plan_three_cases(client: TestClient, pair_env: MemoryKeyring) -> None:
    url = "/api/v1/acquire/extension/pair/plan"
    assert client.post(url, json={"reset": False}).json()["action"] == "create"
    secrets.set_secret(secrets.EXTENSION_TOKEN_NAME, "old")
    assert client.post(url, json={"reset": False}).json()["action"] == "keep"
    assert client.post(url, json={"reset": True}).json()["action"] == "reset"
    assert client.post(url).json()["action"] == "keep"  # 没有请求体按 reset=false


def test_pair_apply_create_keep_reset(client: TestClient, pair_env: MemoryKeyring) -> None:
    url = "/api/v1/acquire/extension/pair/apply"
    r = client.post(url, json={"reset": False})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["paired"] is True and body["port"] == 47615 and len(body["token"]) >= 32
    assert secrets.get_extension_token() == body["token"]
    # 已配对且 reset=false：409，旧令牌不动，响应里没有令牌
    r2 = client.post(url, json={"reset": False})
    assert r2.status_code == 409 and _err(r2)["code"] == "confirmation_required"
    assert _err(r2)["details"] == {"paired": True}
    assert body["token"] not in r2.text
    assert secrets.get_extension_token() == body["token"]
    # reset=true：换新令牌，旧令牌失效
    r3 = client.post(url, json={"reset": True})
    assert r3.status_code == 200 and r3.json()["token"] != body["token"]
    assert secrets.get_extension_token() == r3.json()["token"]


def test_pair_apply_locked_while_assist_running(
    client: TestClient, app: FastAPI, pair_env: MemoryKeyring
) -> None:
    ctx = app.state.ctx
    job = ctx.state.job_create("acquire_assist", {})
    ctx.state.job_update(job.id, status="running")
    for reset in (False, True):
        r = client.post("/api/v1/acquire/extension/pair/apply", json={"reset": reset})
        assert r.status_code == 423 and _err(r)["code"] == "locked", r.text
    assert secrets.get_extension_token() is None
    ctx.state.job_update(job.id, status="cancelled")
    assert client.post("/api/v1/acquire/extension/pair/apply", json={}).status_code == 200


def test_other_running_job_does_not_lock_pairing(
    client: TestClient, app: FastAPI, pair_env: MemoryKeyring
) -> None:
    ctx = app.state.ctx
    job = ctx.state.job_create("ingest", {})
    ctx.state.job_update(job.id, status="running")
    assert client.post("/api/v1/acquire/extension/pair/apply", json={}).status_code == 200


def test_token_appears_nowhere_else(
    client: TestClient,
    app: FastAPI,
    pair_env: MemoryKeyring,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    token = client.post("/api/v1/acquire/extension/pair/apply", json={}).json()["token"]
    # 其余 REST 响应
    st = client.get("/api/v1/acquire/status")
    assert st.json()["extension_paired"] is True and "token" not in st.text.lower()
    assert token not in st.text
    assert token not in client.get("/api/v1/jobs").text
    assert token not in client.get("/api/v1/openapi.json").text
    # 日志
    assert token not in caplog.text
    # 库目录（含 state.db、日志文件、任务记录）里搜不到
    ctx = app.state.ctx
    ctx.state.close()
    needle = token.encode()
    for p in ctx.library.root.rglob("*"):
        if p.is_file():
            assert needle not in p.read_bytes(), f"令牌出现在 {p}"
    # 响应里的令牌键只此一处：OpenAPI 中带 token 属性的模型只有 PairApplied
    spec = client.get("/api/v1/openapi.json").json()
    carriers = [
        name
        for name, schema in spec["components"]["schemas"].items()
        if "token" in schema.get("properties", {})
    ]
    assert carriers == ["PairApplied"]


def test_pair_requires_token(anon: TestClient, pair_env: MemoryKeyring) -> None:
    r = anon.post("/api/v1/acquire/extension/pair/apply", json={})
    assert r.status_code == 401
    assert secrets.get_extension_token() is None


def test_mcp_has_no_pairing_tool() -> None:
    from tests.integration.test_interface_parity import PARITY

    for name, _cli, _rest, mcp in PARITY:
        if "pair" in name or "extension" in name:
            assert mcp == []


# ---- reveal 与 extension_dir ----


def test_status_extension_dir_and_reveal(client: TestClient, opened: list[Path]) -> None:
    d = acquire_extension.extension_dir()
    assert d is not None  # 开发环境：仓库根的 extension/
    st = client.get("/api/v1/acquire/status").json()
    assert st["extension_dir"] == str(d)
    r = client.post("/api/v1/acquire/extension/reveal")
    assert r.status_code == 200 and r.json() == {"opened": True}
    assert opened == [d]


def test_reveal_not_found(
    client: TestClient, opened: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(acquire_extension, "extension_dir", lambda candidates=None: None)
    monkeypatch.setattr(acquire_service, "extension_dir", lambda candidates=None: None)
    r = client.post("/api/v1/acquire/extension/reveal")
    assert r.status_code == 404 and _err(r)["code"] == "not_found"
    assert opened == []
    assert client.get("/api/v1/acquire/status").json()["extension_dir"] is None
