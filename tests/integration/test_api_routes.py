from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from papernest.adapters.base import WorkMeta
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import load_user_config
from papernest.interfaces.api import app as app_module
from papernest.services.context import ServiceContext
from tests.integration.conftest import AUTH, BASE, MemoryKeyring

NICKEL = "2023-JACS-Nickel-Catalyst-Selective"
SOLID = "2020-NatEnergy-Solid-State-Battery"
ANTHER = "2021-JACS-Ruthenium-Acid-Stability"
SECRET = "sk-test-VERY-SECRET-value-9f8e7d"


def _err(resp: Any) -> dict[str, Any]:
    return resp.json()["error"]  # type: ignore[no-any-return]


# ---- library ----


def test_library_info(client: TestClient) -> None:
    body = client.get("/api/v1/library").json()
    assert body["papers"] == 12
    assert set(body) == {"root", "name", "format_version", "papers", "vocab"}
    assert set(body["vocab"]) == {"tags", "journals", "characterization"}


def test_library_init_and_exists(client: TestClient, tmp_path: Path) -> None:
    target = tmp_path / "newlib"
    resp = client.post("/api/v1/library/init", json={"path": str(target), "name": "新库"})
    assert resp.status_code == 200
    assert resp.json()["name"] == "新库" and resp.json()["papers"] == 0
    assert (target / "papernest.toml").is_file()
    again = client.post("/api/v1/library/init", json={"path": str(target), "name": "x"})
    assert again.status_code == 409 and _err(again)["code"] == "library_exists"


def test_library_init_plan(client: TestClient, tmp_path: Path) -> None:
    target = tmp_path / "planlib"
    resp = client.post("/api/v1/library/init/plan", json={"path": str(target), "name": "预览"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "预览" and "papernest.toml" in body["will_create"]
    assert not target.exists()  # 只预览，不写盘
    client.post("/api/v1/library/init", json={"path": str(target), "name": "预览"})
    again = client.post("/api/v1/library/init/plan", json={"path": str(target), "name": "预览"})
    assert again.status_code == 409 and _err(again)["code"] == "library_exists"


def test_library_open_switches_runtime(client: TestClient, app: FastAPI, tmp_path: Path) -> None:
    target = tmp_path / "other"
    client.post("/api/v1/library/init", json={"path": str(target), "name": "另一个"})
    old_ctx, old_runner = app.state.ctx, app.state.runner
    resp = client.post("/api/v1/library/open", json={"path": str(target)})
    assert resp.status_code == 200 and resp.json()["name"] == "另一个"
    assert app.state.ctx is not old_ctx and app.state.runner is not old_runner
    assert client.get("/api/v1/library").json()["name"] == "另一个"
    assert load_user_config().recent_libraries[0] == str(target.resolve())


def test_library_open_missing_404(client: TestClient, tmp_path: Path) -> None:
    resp = client.post("/api/v1/library/open", json={"path": str(tmp_path / "nothing")})
    assert resp.status_code == 404 and _err(resp)["code"] == "library_not_found"
    assert client.get("/api/v1/library").status_code == 200  # 旧运行时没被动过


def test_library_open_locked_with_active_job(
    client: TestClient, app: FastAPI, tmp_path: Path
) -> None:
    target = tmp_path / "other"
    client.post("/api/v1/library/init", json={"path": str(target), "name": "另一个"})
    app.state.runner.state.job_create("noop", {})  # 一个排队中的任务
    resp = client.post("/api/v1/library/open", json={"path": str(target)})
    assert resp.status_code == 423 and _err(resp)["code"] == "locked"
    assert client.get("/api/v1/library").json()["name"] != "另一个"
    forced = client.post("/api/v1/library/open", json={"path": str(target), "force": True})
    assert forced.status_code == 200 and forced.json()["name"] == "另一个"


# ---- papers ----


def test_papers_list_and_filters(client: TestClient) -> None:
    allp = client.get("/api/v1/papers").json()
    assert allp["library_total"] == 12 and allp["total"] == 12
    one = client.get("/api/v1/papers", params={"year_from": 2024}).json()
    assert {r["citekey"] for r in one["items"]} == {"2024-ACSNano-Quantum-Dot-Array"}
    both = client.get("/api/v1/papers", params=[("journal", "JACS"), ("limit", 1)]).json()
    assert len(both["items"]) <= 1
    many = client.get("/api/v1/papers", params=[("status", "skimmed"), ("status", "read")]).json()
    assert many["total"] >= 1


def test_papers_list_bad_param_422(client: TestClient) -> None:
    resp = client.get("/api/v1/papers", params={"sort": "nonsense"})
    assert resp.status_code == 422 and _err(resp)["code"] == "invalid_argument"
    assert client.get("/api/v1/papers", params={"limit": 0}).status_code == 422


def test_paper_show(client: TestClient) -> None:
    body = client.get(f"/api/v1/papers/{ANTHER}").json()
    assert body["paper"]["citekey"] == ANTHER
    assert body["main_file"].endswith(f"{ANTHER}.pdf")
    resp = client.get("/api/v1/papers/2099-JACS-Not-Here")
    assert resp.status_code == 404 and _err(resp)["code"] == "citekey_not_found"


def test_search(client: TestClient) -> None:
    resp = client.get("/api/v1/search", params={"q": "ruthenium"})
    assert resp.status_code == 200
    assert ANTHER in {r["citekey"] for r in resp.json()["items"]}
    assert client.get("/api/v1/search").status_code == 422  # q 必填
    assert client.get("/api/v1/search", params={"q": "x", "fulltext": True}).status_code == 200


def test_file_download(client: TestClient, small_lib_path: Path) -> None:
    resp = client.get(f"/api/v1/papers/{ANTHER}/files/{ANTHER}.pdf")
    assert resp.status_code == 200
    assert resp.content == (small_lib_path / "papers" / f"{ANTHER}.pdf").read_bytes()
    assert resp.headers["content-type"] == "application/pdf"
    si = client.get(
        "/api/v1/papers/2024-ACSNano-Quantum-Dot-Array/files/2024-ACSNano-Quantum-Dot-Array_SI.pdf"
    )
    assert si.status_code == 200


@pytest.mark.parametrize(
    "name",
    [
        "..%2F..%2Fpapernest.toml",
        "..%2Fpapers%2F2020-NatEnergy-Solid-State-Battery.pdf",
        "%2E%2E%2Fpapernest.toml",
        "..%5C..%5Cpapernest.toml",
        "C%3A%5CWindows%5Cwin.ini",
        "%2Fetc%2Fpasswd",
        "2020-NatEnergy-Solid-State-Battery.pdf",  # 别篇的文件
        "nothing.pdf",
    ],
)
def test_file_download_rejects_escapes(client: TestClient, name: str) -> None:
    resp = client.get(f"/api/v1/papers/{ANTHER}/files/{name}")
    assert resp.status_code == 404, name
    assert _err(resp)["code"] in {"citekey_not_found", "source_missing"}


def test_file_download_other_paper_in_url_dotdot(client: TestClient) -> None:
    resp = client.get(f"/api/v1/papers/..%2Fpapers/files/{ANTHER}.pdf")
    assert resp.status_code == 404


def test_enrich_plan_and_apply(app: FastAPI, client: TestClient) -> None:
    ctx: ServiceContext = app.state.ctx

    class FakeCrossref:
        def by_doi(self, doi: str) -> WorkMeta | None:
            return WorkMeta(
                source="crossref",
                title="Solid-state battery interfaces",
                doi=doi,
                work_type="journal-article",
                volume="7",
                issue="2",
                pages="1-9",
            )

        def search_title(self, title: str, *, threshold: float) -> None:
            return None

    ctx.crossref = FakeCrossref()  # type: ignore[assignment]
    plan = client.post("/api/v1/papers/enrich/plan", json={"citekeys": [SOLID]})
    assert plan.status_code == 200
    assert plan.json()["changes"][0]["fields"]["volume"] == [None, "7"]
    note = (ctx.library.note_path(SOLID)).read_text(encoding="utf-8")
    assert "volume: '7'" not in note and 'volume: "7"' not in note  # 预览不写
    done = client.post("/api/v1/papers/enrich/apply", json={"citekeys": [SOLID]})
    assert done.status_code == 200
    assert done.json()["result"]["written"] == [SOLID]
    assert "7" in ctx.library.note_path(SOLID).read_text(encoding="utf-8")


def test_enrich_needs_exactly_one_target(client: TestClient) -> None:
    resp = client.post("/api/v1/papers/enrich/plan", json={})
    assert resp.status_code == 422 and _err(resp)["code"] == "invalid_argument"
    both = client.post("/api/v1/papers/enrich/plan", json={"citekeys": ["a"], "all": True})
    assert both.status_code == 422


def test_enrich_without_crossref_501(client: TestClient) -> None:
    resp = client.post("/api/v1/papers/enrich/plan", json={"all": True})
    assert resp.status_code == 501 and _err(resp)["code"] == "not_supported"


# ---- doctor / usage ----


def test_index_rebuild(client: TestClient) -> None:
    resp = client.post("/api/v1/index/rebuild")
    assert resp.status_code == 200
    body = resp.json()
    assert body["errors"] == []
    assert len(body["added"]) > 0
    assert client.get("/api/v1/papers").status_code == 200


def test_doctor(client: TestClient) -> None:
    body = client.get("/api/v1/doctor").json()
    assert {"ok", "issues", "summary"} <= set(body)


def test_usage(app: FastAPI, client: TestClient) -> None:
    assert client.get("/api/v1/usage").json() == []
    ctx: ServiceContext = app.state.ctx
    ctx.state.usage_add(
        at=datetime(2024, 5, 1, 10, 0, 0),
        job_id=None,
        tier="extract",
        model="m",
        prompt_tokens=5,
        completion_tokens=7,
    )
    rows = client.get("/api/v1/usage").json()
    assert rows == [
        {"tier": "extract", "model": "m", "calls": 1, "prompt_tokens": 5, "completion_tokens": 7}
    ]
    assert client.get("/api/v1/usage", params={"since": "2030-01-01"}).json() == []
    assert client.get("/api/v1/usage", params={"since": "garbage"}).status_code == 422


# ---- config ----


def test_key_status_set_delete(client: TestClient, mem_keyring: MemoryKeyring) -> None:
    assert client.get("/api/v1/config/key").json() == {"source": "none"}
    resp = client.put("/api/v1/config/key", json={"key": SECRET})
    assert resp.status_code == 200 and resp.json() == {"source": "keyring"}
    assert SECRET not in resp.text
    assert client.get("/api/v1/config/key").json() == {"source": "keyring"}
    assert client.delete("/api/v1/config/key").json() == {"source": "none"}
    assert client.delete("/api/v1/config/key").json() == {"source": "none"}  # 重复删除不报错


def test_key_blank_rejected_and_not_echoed(client: TestClient, mem_keyring: MemoryKeyring) -> None:
    assert client.put("/api/v1/config/key", json={"key": "   "}).status_code == 422
    bad = client.put("/api/v1/config/key", json={"key": 123, "extra": SECRET})
    assert bad.status_code == 422
    assert "123" not in bad.text and SECRET not in bad.text  # 校验错误不回显请求体


def test_key_reassembles_llm(make_app: Callable[..., FastAPI], mem_keyring: MemoryKeyring) -> None:
    app = make_app("online")  # 只装配对象，不发请求
    c = TestClient(app, base_url=BASE, headers=AUTH)
    assert app.state.ctx.llm is None
    c.put("/api/v1/config/key", json={"key": SECRET})
    assert app.state.ctx.llm is not None
    c.delete("/api/v1/config/key")
    assert app.state.ctx.llm is None


def test_secrets_never_written_plaintext(
    client: TestClient,
    app: FastAPI,
    small_lib_path: Path,
    mem_keyring: MemoryKeyring,
    tmp_path: Path,
) -> None:
    resp = client.put("/api/v1/config/key", json={"key": SECRET})
    assert resp.status_code == 200
    # 再触发一些写库与日志活动
    client.get("/api/v1/doctor")
    client.patch(
        "/api/v1/config/library", json={"key": "llm.model_extract", "value": "m2", "apply": True}
    )
    client.put("/api/v1/config/profile", json={"text": "课题\n", "apply": True})
    ctx: ServiceContext = app.state.ctx
    ctx.state.job_create("noop", {})
    needle = SECRET.encode()
    hits = [
        p
        for p in small_lib_path.rglob("*")
        if p.is_file() and needle in p.read_bytes()  # 含 .papernest/logs 与 state 数据库
    ]
    assert hits == []
    assert (small_lib_path / ".papernest").is_dir()
    for p in tmp_path.rglob("*"):  # 含用户级配置目录
        if p.is_file() and p.suffix != ".pyc":
            assert needle not in p.read_bytes(), p
    assert mem_keyring.store  # 值确实只在 keyring 里


def test_config_library_get_and_patch(client: TestClient, small_lib_path: Path) -> None:
    info = client.get("/api/v1/config/library").json()
    assert "llm" in info["config"] and info["path"].endswith("papernest.toml")
    before = (small_lib_path / "papernest.toml").read_bytes()
    plan = client.patch("/api/v1/config/library", json={"key": "llm.model_extract", "value": "m2"})
    assert plan.status_code == 200
    body = plan.json()
    assert body["changed"] is True and body["applied"] is False and body["new_value"] == "m2"
    assert (small_lib_path / "papernest.toml").read_bytes() == before  # 默认只预览
    done = client.patch(
        "/api/v1/config/library", json={"key": "llm.model_extract", "value": "m2", "apply": True}
    )
    assert done.json()["applied"] is True
    assert client.get("/api/v1/config/library").json()["config"]["llm"]["model_extract"] == "m2"


def test_config_library_patch_non_string_value(client: TestClient) -> None:
    resp = client.patch("/api/v1/config/library", json={"key": "llm.max_retries", "value": 3})
    assert resp.status_code in (200, 422)
    # 不可改的节与不存在的键
    bad = client.patch("/api/v1/config/library", json={"key": "library.format_version", "value": 2})
    assert bad.status_code == 422 and _err(bad)["code"] == "invalid_argument"
    bad2 = client.patch("/api/v1/config/library", json={"key": "nosection", "value": "x"})
    assert bad2.status_code == 422
    bad3 = client.patch("/api/v1/config/library", json={"key": "llm.nosuchkey", "value": "x"})
    assert bad3.status_code == 422


def test_config_profile(client: TestClient, small_lib_path: Path) -> None:
    got = client.get("/api/v1/config/profile").json()
    assert got["name"] == "profile.md"
    preview = client.put("/api/v1/config/profile", json={"text": "新的课题背景\n"}).json()
    assert preview["changed"] is True and preview["applied"] is False
    assert (small_lib_path / "profile.md").read_text(encoding="utf-8") != "新的课题背景\n"
    done = client.put("/api/v1/config/profile", json={"text": "新的课题背景\n", "apply": True})
    assert done.json()["applied"] is True
    assert client.get("/api/v1/config/profile").json()["text"] == "新的课题背景\n"


# ---- vocab ----


def test_vocab(client: TestClient, small_lib_path: Path) -> None:
    got = client.get("/api/v1/vocab/tags")
    assert got.status_code == 200 and got.json()["name"] == "tags.yaml"
    text = got.json()["text"]
    new_text = text + "\n" if not text.endswith("\n") else text
    preview = client.put("/api/v1/vocab/tags", json={"text": new_text + "# 注释\n"}).json()
    assert preview["applied"] is False
    done = client.put("/api/v1/vocab/tags", json={"text": new_text + "# 注释\n", "apply": True})
    assert done.status_code == 200 and done.json()["applied"] is True
    assert "# 注释" in (small_lib_path / "vocab" / "tags.yaml").read_text(encoding="utf-8")


def test_vocab_errors(client: TestClient) -> None:
    assert client.get("/api/v1/vocab/bogus").status_code == 422
    bad = client.put("/api/v1/vocab/tags", json={"text": "tags: [unclosed", "apply": True})
    assert bad.status_code == 422 and _err(bad)["code"] == "config_invalid"
    unknown = client.put("/api/v1/vocab/tags", json={"text": "bogus: 1\n"})
    assert unknown.status_code == 422


# ---- 错误码映射 ----


@pytest.fixture
def bare(make_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch, tmp_path: Path):  # type: ignore[no-untyped-def]
    """不挂静态目录的应用，才能再加测试路由。"""
    monkeypatch.setattr(app_module, "WEB_DIST", tmp_path / "missing")
    app = make_app()

    @app.get("/api/v1/_raise/{code}")
    def _raise(code: str) -> None:
        raise PaperNestError(code, "测试", {"c": code})

    @app.get("/api/v1/_crash")
    def _crash() -> None:
        raise RuntimeError("secret internal detail")

    return TestClient(app, base_url=BASE, headers=AUTH, raise_server_exceptions=False)


@pytest.mark.parametrize("code", list(ErrorCode))
def test_error_status_mapping(bare: TestClient, code: ErrorCode) -> None:
    expected = app_module._STATUS.get(code, 500)
    resp = bare.get(f"/api/v1/_raise/{code.value}")
    assert resp.status_code == expected
    assert resp.json() == {
        "error": {"code": code.value, "message": "测试", "details": {"c": code.value}}
    }


def test_error_mapping_covers_documented_statuses() -> None:
    assert app_module._STATUS[ErrorCode.CREDENTIALS_MISSING] == 400
    assert app_module._STATUS[ErrorCode.UNAUTHORIZED] == 401
    assert app_module._STATUS[ErrorCode.BAD_HOST] == 421
    assert app_module._STATUS[ErrorCode.LOCKED] == 423
    assert app_module._STATUS[ErrorCode.NOT_SUPPORTED] == 501


def test_unexpected_exception_is_500_without_details(bare: TestClient) -> None:
    resp = bare.get("/api/v1/_crash")
    assert resp.status_code == 500
    assert resp.json()["error"]["code"] == "internal"
    assert "secret internal detail" not in resp.text


def test_http_errors_use_error_envelope(client: TestClient) -> None:
    resp = client.post("/api/v1/doctor")  # 方法不允许
    assert resp.status_code == 405
    assert set(resp.json()) == {"error"}


def test_all_routes_have_response_model(client: TestClient) -> None:
    spec = client.get("/api/v1/openapi.json").json()
    assert all(p.startswith("/api/v1/") for p in spec["paths"])
    for path, ops in spec["paths"].items():
        if (
            path == "/api/v1/health"
            or path.endswith(("/files/{name}", "/snapshot"))
            or path.endswith("/events")
        ):
            continue  # health 无需模型；文件下载、网页快照与事件流不是 JSON
        for method, op in ops.items():
            if method == "get" and path == "/api/v1/exports/{path}":
                continue  # 导出文件下载
            ok = next(code for code in op["responses"] if code.startswith("2"))
            content = op["responses"][ok].get("content", {})
            assert content["application/json"]["schema"], (method, path)
    assert "/api/v1/papers/enrich/plan" in spec["paths"]
