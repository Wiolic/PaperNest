"""Word 引用 REST 路由（规格 10 第 10 节）：假端口注入 ServiceContext，不连 Word、不触网。"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from papernest.core.errors import ErrorCode, PaperNestError
from tests.fakes.word import FakeDoc, FakeWord, Para
from tests.helpers.knowledge_env import swap_runtime
from tests.helpers.word_env import (
    CK1,
    CK2,
    S1,
    main_doc,
    make_llm,
    make_sel_llm,
    not_running,
    prepare_word_library,
    word_ctx_factory,
    write_citemap,
)
from tests.integration.conftest import AUTH, BASE

API = "/api/v1/word"
TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}

Env = tuple[TestClient, FakeWord, FakeDoc]


def _client(
    make_app: Callable[..., FastAPI], lib: Path, word: Any, *, llm: bool = True
) -> TestClient:
    app = make_app()
    swap_runtime(app, word_ctx_factory(lib, word, make_llm() if llm else None))
    return TestClient(app, base_url=BASE, headers=AUTH)


@pytest.fixture
def env(make_app: Callable[..., FastAPI], small_lib_path: Path, tmp_path: Path) -> Env:
    prepare_word_library(small_lib_path)
    doc = main_doc(tmp_path / "docs")
    word = FakeWord([doc])
    return _client(make_app, small_lib_path, word), word, doc


def err(resp: Any) -> dict[str, Any]:
    return resp.json()["error"]  # type: ignore[no-any-return]


def finish(client: TestClient, resp: Any) -> dict[str, Any]:
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]
    assert resp.headers["Location"] == f"/api/v1/jobs/{job_id}"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        rec = client.get(f"/api/v1/jobs/{job_id}").json()
        if rec["status"] in TERMINAL:
            return rec  # type: ignore[no-any-return]
        time.sleep(0.02)
    raise AssertionError("任务没有结束")


# ---- 只读与错误映射 ----


def test_status_lists_documents_and_document_status(env: Env) -> None:
    client, _, doc = env
    r = client.get(f"{API}/status")
    assert r.status_code == 200
    (d,) = r.json()["documents"]
    assert d["name"] == doc.info.name and d["active"] is True
    r = client.get(f"{API}/document", params={"doc": "论文"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["document"]["name"] == doc.info.name
    assert body["citations"] == 0 and body["style"] is None


def test_styles_listed_without_word(make_app: Callable[..., FastAPI], small_lib_path: Path) -> None:
    client = _client(make_app, small_lib_path, not_running)
    r = client.get(f"{API}/styles")
    assert r.status_code == 200
    assert "american-chemical-society" in {s["id"] for s in r.json()}


def test_word_not_running_is_409(make_app: Callable[..., FastAPI], small_lib_path: Path) -> None:
    client = _client(make_app, small_lib_path, not_running)
    for resp in (client.get(f"{API}/status"), client.post(f"{API}/refresh", json={})):
        assert resp.status_code == 409
        assert err(resp)["code"] == "word_unavailable"
        assert err(resp)["details"]["reason"] == "not_running"


def test_no_document_is_409(make_app: Callable[..., FastAPI], small_lib_path: Path) -> None:
    client = _client(make_app, small_lib_path, FakeWord())
    r = client.get(f"{API}/document")
    assert r.status_code == 409 and err(r)["details"]["reason"] == "no_document"


def test_ambiguous_is_409_with_documents_and_unknown_is_404(
    make_app: Callable[..., FastAPI], small_lib_path: Path, tmp_path: Path
) -> None:
    word = FakeWord(
        [main_doc(tmp_path / "a", "论文A.docx"), main_doc(tmp_path / "b", "论文B.docx")]
    )
    client = _client(make_app, small_lib_path, word)
    r = client.get(f"{API}/document", params={"doc": "论文"})
    assert r.status_code == 409
    e = err(r)
    assert e["details"]["reason"] == "ambiguous"
    assert {d["name"] for d in e["details"]["documents"]} == {"论文A.docx", "论文B.docx"}
    r = client.get(f"{API}/document", params={"doc": "不存在"})
    assert r.status_code == 404 and err(r)["code"] == "not_found"


def test_not_supported_is_501(make_app: Callable[..., FastAPI], small_lib_path: Path) -> None:
    def unsupported() -> Any:
        raise PaperNestError(ErrorCode.NOT_SUPPORTED, "Word 集成只支持 Windows")

    client = _client(make_app, small_lib_path, unsupported)
    r = client.get(f"{API}/status")
    assert r.status_code == 501 and err(r)["code"] == "not_supported"


def test_protected_document_is_409(env: Env) -> None:
    client, _, doc = env
    doc.info.read_only = True
    r = client.post(f"{API}/refresh", json={})
    assert r.status_code == 409 and err(r)["details"]["reason"] == "protected"


# ---- 插入、刷新、换样式、移表 ----


def test_insert_refresh_style_and_bibliography_here(env: Env) -> None:
    client, _, doc = env
    r = client.post(f"{API}/insert", json={"citekeys": [CK1, CK2]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["merged"] is False and body["rendered_text"]
    assert body["refresh"]["document"] == doc.info.name and body["refresh"]["citations"] == 1
    assert len(doc.undo_records) == 1

    r = client.post(f"{API}/refresh", json={"doc": doc.info.key})
    assert r.status_code == 200 and r.json()["changed"] == 0  # 幂等

    r = client.post(f"{API}/style", json={"style": "ieee"})
    assert r.status_code == 200 and r.json()["style"] == "ieee"

    r = client.post(f"{API}/bibliography/here", json={})
    assert r.status_code == 200 and r.json()["references"] == 2


def test_insert_errors(env: Env) -> None:
    client, _, _ = env
    r = client.post(f"{API}/insert", json={"citekeys": ["2099-No-Such-Key"]})
    assert r.status_code == 404
    assert err(r)["code"] == "citekey_not_found"
    assert err(r)["details"]["missing"] == ["2099-No-Such-Key"]
    r = client.post(f"{API}/insert", json={"citekeys": []})
    assert r.status_code == 422 and err(r)["code"] == "invalid_argument"
    r = client.post(f"{API}/insert", json={"citekeys": [f"k{i}" for i in range(21)]})
    assert r.status_code == 422 and err(r)["details"]["max"] == 20
    r = client.post(f"{API}/insert", json={})  # 缺必填字段：请求体校验
    assert r.status_code == 422 and err(r)["code"] == "invalid_argument"


def test_unknown_style_is_422_with_available(env: Env) -> None:
    client, _, _ = env
    r = client.post(f"{API}/style", json={"style": "no-such-style"})
    assert r.status_code == 422
    assert "ieee" in err(r)["details"]["available"]


# ---- 自动建议 ----


def test_autocite_estimate_job_and_apply(env: Env) -> None:
    client, _, doc = env
    body = {"selection": {"citekeys": [CK1, CK2]}}
    r = client.post(f"{API}/autocite/estimate", json=body)
    assert r.status_code == 200
    est = r.json()
    assert est["chunks"] == 1 and est["needs_confirmation"] is False

    rec = finish(client, client.post(f"{API}/autocite", json=body))
    assert rec["kind"] == "word_autocite" and rec["status"] == "succeeded"
    sugg = rec["result"]["suggestions"]
    first = next(s for s in sugg if s["sentence"] == S1)
    assert first["default_keys"] == [CK1] and first["located"]

    r = client.post(
        f"{API}/autocite/apply",
        json={
            "job_id": rec["id"],
            "choices": [{"sid": first["sid"], "citekeys": first["default_keys"]}],
        },
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["inserted"] == [first["sid"]] and res["not_located"] == []
    assert len(doc.cite_controls()) == 1


def test_autocite_needs_confirmation(
    make_app: Callable[..., FastAPI], small_lib_path: Path
) -> None:
    prepare_word_library(small_lib_path)
    doc = FakeDoc("大文档.docx", [f"{i} " + "word " * 900 for i in range(3)])
    client = _client(make_app, small_lib_path, FakeWord([doc]))
    r = client.post(f"{API}/autocite", json={})
    assert r.status_code == 409
    e = err(r)
    assert e["code"] == "confirmation_required" and e["details"]["estimated_calls"] > 20
    assert client.post(f"{API}/autocite/estimate", json={}).json()["needs_confirmation"] is True


def test_autocite_apply_bad_job_and_unknown_sid(env: Env) -> None:
    client, _, _ = env
    r = client.post(f"{API}/autocite/apply", json={"job_id": "nope", "choices": []})
    assert r.status_code == 404 and err(r)["code"] == "job_not_found"
    body = {"selection": {"citekeys": [CK1]}}
    rec = finish(client, client.post(f"{API}/autocite", json=body))
    r = client.post(
        f"{API}/autocite/apply",
        json={"job_id": rec["id"], "choices": [{"sid": "s999", "citekeys": [CK1]}]},
    )
    assert r.status_code == 422 and err(r)["code"] == "invalid_argument"


# ---- 选中文字引文献（10g） ----


@pytest.fixture
def sel_env(make_app: Callable[..., FastAPI], small_lib_path: Path, tmp_path: Path) -> Env:
    prepare_word_library(small_lib_path)
    doc = main_doc(tmp_path / "docs")
    doc.set_cursor(1, 0, select=len(S1))
    word = FakeWord([doc])
    app = make_app()
    swap_runtime(app, word_ctx_factory(small_lib_path, word, make_sel_llm()))
    return TestClient(app, base_url=BASE, headers=AUTH), word, doc


def test_selection_target_route(sel_env: Env) -> None:
    client, _, doc = sel_env
    r = client.get(f"{API}/selection-target")
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["sentence"] == S1 and t["document"] == doc.info.name and t["anchor"]
    assert client.get(f"{API}/selection-target", params={"doc": "论文"}).status_code == 200
    doc.set_cursor(0, 0, select=3)  # 太短
    r = client.get(f"{API}/selection-target")
    assert r.status_code == 422 and err(r)["code"] == "invalid_argument"
    assert doc.cite_controls() == []


def test_cite_selection_job_then_apply(sel_env: Env) -> None:
    client, _, doc = sel_env
    rec = finish(
        client,
        client.post(f"{API}/cite-selection", json={"selection": {"citekeys": [CK1, CK2]}}),
    )
    assert rec["kind"] == "word_cite_selection" and rec["status"] == "succeeded"
    res = rec["result"]
    assert res["default_keys"] == [CK1] and res["target"]["sentence"] == S1
    assert doc.cite_controls() == []  # 找文献不写文档

    r = client.post(
        f"{API}/cite-selection/apply",
        json={"target": res["target"], "citekeys": res["default_keys"]},
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["inserted"] is True and out["at_caret"] is False and not out["not_located"]
    assert len(doc.cite_controls()) == 1 and len(doc.undo_records) == 1
    r = client.post(f"{API}/cite-selection/apply", json={"target": res["target"], "citekeys": []})
    assert r.status_code == 422 and err(r)["code"] == "invalid_argument"
    r = client.post(
        f"{API}/cite-selection/apply",
        json={"target": res["target"], "citekeys": ["2099-No-Such"]},
    )
    assert r.status_code == 404 and err(r)["code"] == "citekey_not_found"


def test_cite_selection_rejects_before_queueing(sel_env: Env) -> None:
    client, _, doc = sel_env
    r = client.post(f"{API}/cite-selection", json={"max_candidates": 200})
    assert r.status_code == 409 and err(r)["code"] == "confirmation_required"
    doc.set_cursor(0, 0, select=3)
    r = client.post(f"{API}/cite-selection", json={})
    assert r.status_code == 422 and err(r)["code"] == "invalid_argument"


# ---- 纯文本副本 ----


def test_plain_plan_apply_and_plan_expired(env: Env) -> None:
    client, word, doc = env
    r = client.post(f"{API}/plain/plan", json={})
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["doc_name"] == doc.info.name and plan["copy_path"] != plan["source_path"]

    r = client.post(f"{API}/plain/apply", json=plan)
    assert r.status_code == 200, r.text
    res = r.json()
    assert Path(res["path"]).is_file() and len(word.opened_files) == 1

    plan2 = client.post(f"{API}/plain/plan", json={}).json()
    Path(plan2["source_path"]).write_bytes(b"changed after the plan")
    r = client.post(f"{API}/plain/apply", json=plan2)
    assert r.status_code == 422
    assert err(r)["code"] == "invalid_argument" and err(r)["details"]["reason"] == "plan_expired"


def test_plain_unsaved_is_409(
    make_app: Callable[..., FastAPI], small_lib_path: Path, tmp_path: Path
) -> None:
    doc = main_doc(tmp_path / "docs", "新文档.docx", on_disk=False)
    client = _client(make_app, small_lib_path, FakeWord([doc]))
    r = client.post(f"{API}/plain/plan", json={})
    assert r.status_code == 409 and err(r)["details"]["reason"] == "unsaved"


# ---- 旧文档升级 ----


def test_legacy_plan_apply_and_missing_citemap(
    make_app: Callable[..., FastAPI], small_lib_path: Path, tmp_path: Path
) -> None:
    doc = FakeDoc(
        "旧稿.docx",
        [
            "正文引用[1]与[2]。",
            Para(["References"], "标题 1"),
            "旧条目一",
            "旧条目二",
        ],
        path=str(tmp_path / "旧稿.docx"),
    )
    client = _client(make_app, small_lib_path, FakeWord([doc]))
    r = client.post(f"{API}/legacy/plan", json={})
    assert r.status_code == 404 and err(r)["code"] == "not_found"  # 旁边没有 citemap

    write_citemap(doc, [CK1, CK2])
    r = client.post(f"{API}/legacy/plan", json={})
    assert r.status_code == 200, r.text
    plan = r.json()
    assert len(plan["markers"]) == 2 and plan["unknown_markers"] == []
    r = client.post(f"{API}/legacy/apply", json=plan)
    assert r.status_code == 200, r.text
    assert r.json()["converted"] == 2 and len(doc.cite_controls()) == 2


# ---- 打开所在文件夹 ----


def test_reveal_calls_opener_with_document_folder(
    make_app: Callable[..., FastAPI], small_lib_path: Path, tmp_path: Path
) -> None:
    doc = main_doc(tmp_path / "docs")
    opened: list[Path] = []
    app = make_app()
    base = word_ctx_factory(small_lib_path, FakeWord([doc]), None)

    def factory() -> Any:
        ctx = base()
        ctx.opener = opened.append
        return ctx

    swap_runtime(app, factory)
    client = TestClient(app, base_url=BASE, headers=AUTH)
    r = client.post(f"{API}/reveal", json={"doc": doc.info.key})
    assert r.status_code == 200, r.text
    assert Path(r.json()["folder"]) == tmp_path / "docs" and opened == [tmp_path / "docs"]
    assert client.post(f"{API}/reveal", json={}).status_code == 200  # 缺省取活动文档
    r = client.post(f"{API}/reveal", json={"doc": "不存在"})
    assert r.status_code == 404 and err(r)["code"] == "not_found"


def test_reveal_unsaved_is_409(
    make_app: Callable[..., FastAPI], small_lib_path: Path, tmp_path: Path
) -> None:
    doc = main_doc(tmp_path / "docs", "新文档.docx", on_disk=False)
    client = _client(make_app, small_lib_path, FakeWord([doc]))
    r = client.post(f"{API}/reveal", json={})
    assert r.status_code == 409 and err(r)["details"]["reason"] == "unsaved"
