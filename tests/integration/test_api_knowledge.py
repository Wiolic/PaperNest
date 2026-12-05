"""知识类 REST 路由：cite、topics、regenerate、performance（规格 07 第 8 节）。LLM 用替身。"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from papernest.services import knowledge_ops
from tests.helpers.knowledge_env import (
    NICKEL,
    RUTH,
    KnowledgeLLM,
    ctx_factory,
    prepare_library,
    swap_runtime,
)
from tests.integration.conftest import AUTH, BASE

API = "/api/v1"
TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}


@pytest.fixture
def env(
    make_app: Callable[..., FastAPI], small_lib_path: Path, web_dist: Path
) -> tuple[TestClient, KnowledgeLLM, Path]:
    prepare_library(small_lib_path)
    llm = KnowledgeLLM()
    app = make_app()
    swap_runtime(app, ctx_factory(small_lib_path, llm))
    return TestClient(app, base_url=BASE, headers=AUTH), llm, small_lib_path


def err(resp: Any) -> dict[str, Any]:
    return resp.json()["error"]  # type: ignore[no-any-return]


def finish(client: TestClient, resp: Any) -> dict[str, Any]:
    """202 + Location，轮询任务到终态，返回任务记录。"""
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]
    assert resp.headers["Location"] == f"{API}/jobs/{job_id}"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        rec = client.get(f"{API}/jobs/{job_id}").json()
        if rec["status"] in TERMINAL:
            return rec  # type: ignore[no-any-return]
        time.sleep(0.02)
    raise AssertionError("任务没有结束")


# ---- cite ----


def test_cite_returns_202_and_job_result(env: tuple[TestClient, KnowledgeLLM, Path]) -> None:
    client, llm, _ = env
    rec = finish(
        client, client.post(f"{API}/cite", json={"text": "一句话。", "keywords": ["zebrafish"]})
    )
    assert rec["kind"] == "cite" and rec["status"] == "succeeded"
    claim = rec["result"]["claims"][0]
    assert claim["needs_citation"] and claim["judged"][0]["verdict"] == "support"
    assert llm.count("segment") == 0


def test_cite_over_20_calls_needs_confirm(env: tuple[TestClient, KnowledgeLLM, Path]) -> None:
    client, llm, _ = env
    body = {"text": "一段文字。" * 5, "mode": "paragraph", "max_candidates": 50}
    resp = client.post(f"{API}/cite", json=body)
    assert resp.status_code == 409
    e = err(resp)
    assert e["code"] == "confirmation_required"
    assert (
        e["details"]["estimated_calls"] > 20
        and str(e["details"]["estimated_calls"]) in e["message"]
    )
    assert llm.count() == 0 and client.get(f"{API}/jobs").json() == []  # 没调 LLM，也没建任务
    rec = finish(client, client.post(f"{API}/cite", json={**body, "confirm": True}))
    assert rec["status"] == "succeeded" and llm.count() > 0


def test_cite_bad_requests(env: tuple[TestClient, KnowledgeLLM, Path]) -> None:
    client, llm, _ = env
    resp = client.post(f"{API}/cite", json={"text": "  "})
    assert resp.status_code == 422 and err(resp)["code"] == "invalid_argument"
    resp = client.post(f"{API}/cite", json={"text": "x", "mode": "bogus"})
    assert resp.status_code == 422
    resp = client.post(f"{API}/cite", json={"text": "x", "selection": {"title_regex": "("}})
    assert resp.status_code == 422 and err(resp)["code"] == "invalid_argument"
    assert llm.count() == 0


def test_knowledge_routes_need_token(env: tuple[TestClient, KnowledgeLLM, Path]) -> None:
    client, _, _ = env
    anon = TestClient(client.app, base_url=BASE)
    assert anon.post(f"{API}/cite", json={"text": "x"}).status_code == 401
    assert anon.get(f"{API}/topics").status_code == 401
    assert anon.get(f"{API}/performance").status_code == 401


# ---- topics ----


def test_topic_digest_and_draft(env: tuple[TestClient, KnowledgeLLM, Path]) -> None:
    client, llm, lib = env
    resp = client.post(f"{API}/topics/digest", json={"tags": ["电催化"]})
    assert resp.status_code == 200
    assert {RUTH, NICKEL} <= {p["citekey"] for p in resp.json()["papers"]}
    assert client.post(f"{API}/topics/digest", json={}).status_code == 422  # 不能取全库

    rec = finish(
        client,
        client.post(
            f"{API}/topics/酸性 OER/draft", json={"selection": {"citekeys": [RUTH, NICKEL]}}
        ),
    )
    assert rec["status"] == "succeeded" and llm.count("draft") == 1
    assert (lib / "exports" / "topics" / "酸性-OER.draft.md").is_file()
    assert not (lib / "topics" / "酸性-OER.md").exists()  # 草稿不进 topics/


def test_topic_draft_validates_before_submitting(
    env: tuple[TestClient, KnowledgeLLM, Path],
) -> None:
    client, llm, _ = env
    resp = client.post(f"{API}/topics/x/draft", json={"selection": {}})
    assert resp.status_code == 422 and err(resp)["code"] == "invalid_argument"
    resp = client.post(f"{API}/topics/.../draft", json={"selection": {"tags": ["电催化"]}})
    assert resp.status_code == 422
    assert client.get(f"{API}/jobs").json() == [] and llm.count() == 0


def test_topic_save_plan_apply_show_list_check(env: tuple[TestClient, KnowledgeLLM, Path]) -> None:
    client, _, lib = env
    md = f"# 综述\n\n引用 [[{RUTH}]] 与 [[no-such-key]]。\n"
    target = lib / "topics" / "我的综述.md"
    plan = client.put(f"{API}/topics/我的综述", json={"markdown": md})
    assert plan.status_code == 200
    body = plan.json()
    assert body["applied"] is False and body["path"] is None and not target.exists()
    assert body["plan"]["exists"] is False and body["plan"]["check"]["missing"] == ["no-such-key"]
    done = client.put(f"{API}/topics/我的综述", json={"markdown": md, "apply": True}).json()
    assert done["applied"] is True and done["path"] == "topics/我的综述.md" and target.is_file()

    over = client.put(f"{API}/topics/我的综述", json={"markdown": "# 新\n"}).json()
    assert over["plan"]["exists"] is True and over["plan"]["removed_lines"] >= 1  # 覆盖给差异

    assert [t["slug"] for t in client.get(f"{API}/topics").json()] == ["我的综述"]
    shown = client.get(f"{API}/topics/我的综述").json()
    assert RUTH in shown["markdown"] and shown["slug"] == "我的综述"
    chk = client.post(f"{API}/topics/check", json={"markdown": md}).json()
    assert chk["missing"] == ["no-such-key"] and chk["ok"] is False


def test_topic_errors(env: tuple[TestClient, KnowledgeLLM, Path]) -> None:
    client, _, _ = env
    resp = client.get(f"{API}/topics/不存在")
    assert resp.status_code == 404 and err(resp)["code"] == "source_missing"
    assert client.post(f"{API}/topics/不存在/docx").status_code == 404
    resp = client.put(f"{API}/topics/x", json={"markdown": "  \n"})
    assert resp.status_code == 422 and err(resp)["code"] == "invalid_argument"
    assert client.put(f"{API}/topics/x", json={}).status_code == 422


def test_topic_docx_download_url_is_fetchable(env: tuple[TestClient, KnowledgeLLM, Path]) -> None:
    client, _, lib = env
    client.put(
        f"{API}/topics/我的综述", json={"markdown": f"# 综述\n\n[[{RUTH}]]\n", "apply": True}
    )
    resp = client.post(f"{API}/topics/我的综述/docx")
    assert resp.status_code == 200
    body = resp.json()
    assert body["export_path"] == "topics/我的综述.docx"
    assert body["download_url"] == f"{API}/exports/topics/我的综述.docx"
    assert Path(body["path"]) == lib / "exports" / "topics" / "我的综述.docx"
    dl = client.get(body["download_url"])  # 地址能被 GET /exports/{path} 取到
    assert dl.status_code == 200 and dl.content[:2] == b"PK"
    assert dl.content == (lib / "exports" / "topics" / "我的综述.docx").read_bytes()
    assert "attachment" in dl.headers["content-disposition"]


# ---- regenerate ----


def test_regenerate_plan_then_run(env: tuple[TestClient, KnowledgeLLM, Path]) -> None:
    client, llm, lib = env
    note = lib / "notes" / f"{RUTH}.md"
    before = note.read_bytes()
    body = {"selection": {"citekeys": [RUTH]}}
    resp = client.post(f"{API}/regenerate/plan", json=body)
    assert resp.status_code == 200
    pv = resp.json()
    assert pv["estimated_calls"] == 1 and pv["many_calls"] is False and pv["notice"] is None
    assert [t["citekey"] for t in pv["plan"]["targets"]] == [RUTH]
    assert note.read_bytes() == before and llm.count() == 0  # plan 不改库、不调 LLM
    rec = finish(client, client.post(f"{API}/regenerate", json=body))
    assert rec["status"] == "succeeded" and rec["result"]["regenerated"] == [RUTH]
    assert note.read_bytes() != before


def test_regenerate_plan_notice_over_threshold(
    env: tuple[TestClient, KnowledgeLLM, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = env
    monkeypatch.setattr(knowledge_ops, "LLM_CALL_NOTICE_THRESHOLD", 0)
    pv = client.post(f"{API}/regenerate/plan", json={"selection": {"citekeys": [RUTH]}}).json()
    assert pv["many_calls"] is True and "预计调用 LLM 1 次" in pv["notice"]


def test_regenerate_errors(env: tuple[TestClient, KnowledgeLLM, Path]) -> None:
    client, llm, _ = env
    bad = {"selection": {"keyword_regex": "("}}
    for path in ("/regenerate/plan", "/regenerate"):
        resp = client.post(f"{API}{path}", json=bad)
        assert resp.status_code == 422 and err(resp)["code"] == "invalid_argument", path
    assert client.post(f"{API}/regenerate", json={"limit": 0}).status_code == 422
    assert client.get(f"{API}/jobs").json() == [] and llm.count() == 0


# ---- performance ----


def test_performance_plan_run_and_query(env: tuple[TestClient, KnowledgeLLM, Path]) -> None:
    client, llm, lib = env
    csv = lib / "data" / "performance.csv"
    before = csv.read_bytes()
    body = {"selection": {"citekeys": [NICKEL]}, "force": True}
    pv = client.post(f"{API}/performance/plan", json=body).json()
    assert pv["estimated_calls"] == 1 and pv["many_calls"] is False
    assert csv.read_bytes() == before and llm.count() == 0
    rec = finish(client, client.post(f"{API}/performance", json=body))
    assert rec["status"] == "succeeded" and rec["result"]["rows_written"] == 1

    rows = client.get(f"{API}/performance", params={"citekey": NICKEL}).json()
    assert [r["citekey"] for r in rows] == [NICKEL] and rows[0]["overpotential_mV"] == 250
    hit = client.get(
        f"{API}/performance", params={"citekey": NICKEL, "range": "overpotential_mV=:300"}
    )
    assert len(hit.json()) == 1
    miss = client.get(
        f"{API}/performance", params={"citekey": NICKEL, "range": "overpotential_mV=300:"}
    )
    assert miss.json() == []
    by_type = client.get(f"{API}/performance", params={"test_type": "half-cell", "reaction": "oer"})
    assert any(r["citekey"] == NICKEL for r in by_type.json())
    limited = client.get(f"{API}/performance", params={"limit": 1})
    assert len(limited.json()) <= 1


def test_performance_plan_notice_over_threshold(
    env: tuple[TestClient, KnowledgeLLM, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = env
    monkeypatch.setattr(knowledge_ops, "LLM_CALL_NOTICE_THRESHOLD", 0)
    pv = client.post(
        f"{API}/performance/plan", json={"selection": {"citekeys": [RUTH]}, "force": True}
    ).json()
    assert pv["many_calls"] is True and "预计调用 LLM 1 次" in pv["notice"]


def test_performance_errors(env: tuple[TestClient, KnowledgeLLM, Path]) -> None:
    client, llm, _ = env
    for rng in ("overpotential_mV", "overpotential_mV=a:2", "no_such_col=1:2"):
        resp = client.get(f"{API}/performance", params={"range": rng})
        assert resp.status_code == 422 and err(resp)["code"] == "invalid_argument", rng
    assert client.get(f"{API}/performance", params={"test_type": "bogus"}).status_code == 422
    resp = client.post(f"{API}/performance", json={"selection": {"title_regex": "("}})
    assert resp.status_code == 422 and err(resp)["code"] == "invalid_argument"
    assert llm.count() == 0
