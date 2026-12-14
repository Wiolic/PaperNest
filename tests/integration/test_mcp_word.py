"""Word 引用 MCP 工具（规格 10 第 10 节）：工具清单、`apply` 缺省值、改文档工具的描述与注解。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from papernest.interfaces.mcp.server import build_server
from papernest.services.jobs import JobRunner
from papernest.services.word.port import WordPort
from tests.fakes.word import FakeDoc, FakeWord, Para
from tests.helpers.mcp_env import McpEnv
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

WORD_TOOLS = {
    "word_status",
    "word_styles",
    "word_insert",
    "word_refresh",
    "word_set_style",
    "word_autocite",
    "word_autocite_apply",
    "word_selection_target",
    "word_cite_selection",
    "word_cite_selection_apply",
    "word_plain",
    "word_upgrade_legacy",
}
EDITS_DOCUMENT = {
    "word_insert",
    "word_refresh",
    "word_set_style",
    "word_autocite_apply",
    "word_cite_selection_apply",
    "word_upgrade_legacy",
}


def make_env(root: Path, word: FakeWord | Callable[[], WordPort]) -> McpEnv:
    factory = word_ctx_factory(root, word, make_llm())
    ctx = factory()
    runner = JobRunner(factory)
    return McpEnv(root, ctx, runner, build_server(ctx, runner))


@pytest.fixture
def env(small_lib_path: Path, tmp_path: Path) -> Iterator[tuple[McpEnv, FakeWord, FakeDoc]]:
    prepare_word_library(small_lib_path)
    doc = main_doc(tmp_path / "docs")
    word = FakeWord([doc])
    e = make_env(small_lib_path, word)
    yield e, word, doc
    e.runner.shutdown(wait=False)
    e.ctx.close()


def _tools(e: McpEnv) -> dict[str, Any]:
    async def go(client: Any) -> dict[str, Any]:
        return {t.name: t for t in (await client.list_tools()).tools}

    return e.run(go)  # type: ignore[no-any-return]


def wait(e: McpEnv, job_id: str) -> dict[str, Any]:
    res = e.ok("job_wait", job_id=job_id, timeout_seconds=20)
    assert res["finished"] and not res["timed_out"], res
    return res


def test_tool_list_annotations_and_descriptions(
    env: tuple[McpEnv, FakeWord, FakeDoc],
) -> None:
    e, _, _ = env
    tools = _tools(e)
    assert set(tools) >= WORD_TOOLS
    for name in ("word_status", "word_styles"):
        assert tools[name].annotations.read_only_hint is True, name
    for name in EDITS_DOCUMENT:
        assert "会修改用户已打开的 Word 文档" in tools[name].description, name
        assert "可在 Word 里撤销" in tools[name].description, name
        assert tools[name].annotations.read_only_hint is False, name
    assert tools["word_autocite"].annotations.open_world_hint is True
    assert "bibliography" not in " ".join(tools)  # 表移到光标处不开放给 MCP


def test_apply_defaults_to_false(env: tuple[McpEnv, FakeWord, FakeDoc]) -> None:
    e, _, _ = env
    tools = _tools(e)
    for name in ("word_plain", "word_upgrade_legacy"):
        props = tools[name].input_schema["properties"]
        assert props["apply"]["default"] is False, name
        assert "doc" in props
    assert tools["word_autocite"].input_schema["properties"]["estimate"]["default"] is False


def test_status_styles_insert_refresh_style(env: tuple[McpEnv, FakeWord, FakeDoc]) -> None:
    e, _, doc = env
    res = e.ok("word_status")
    assert [d["name"] for d in res["documents"]] == [doc.info.name]
    assert e.ok("word_status", doc="论文")["document"]["name"] == doc.info.name
    assert "ieee" in {s["id"] for s in e.ok("word_styles")["items"]}
    res = e.ok("word_insert", citekeys=[CK1, CK2])
    assert res["merged"] is False and res["refresh"]["document"] == doc.info.name
    assert e.ok("word_refresh")["changed"] == 0
    assert e.ok("word_set_style", style="ieee", doc=doc.info.key)["style"] == "ieee"
    err = e.err("word_set_style", style="no-such-style")
    assert err["code"] == "invalid_argument" and "ieee" in err["details"]["available"]
    assert e.err("word_insert", citekeys=["2099-No-Such"])["code"] == "citekey_not_found"


def test_not_running_error(small_lib_path: Path) -> None:
    e = make_env(small_lib_path, not_running)
    try:
        err = e.err("word_status")
        assert err["code"] == "word_unavailable" and err["details"]["reason"] == "not_running"
    finally:
        e.runner.shutdown(wait=False)
        e.ctx.close()


def test_autocite_estimate_job_and_apply(env: tuple[McpEnv, FakeWord, FakeDoc]) -> None:
    e, _, doc = env
    est = e.ok("word_autocite", citekeys=[CK1, CK2], estimate=True)
    assert est["chunks"] == 1 and "job_id" not in est
    queued = e.ok("word_autocite", citekeys=[CK1, CK2])
    assert (
        queued["status"] == "queued" and queued["estimated_calls_max"] == est["estimated_calls_max"]
    )
    job = wait(e, queued["job_id"])
    sugg = job["result"]["suggestions"]
    first = next(s for s in sugg if s["default_keys"])
    assert doc.cite_controls() == []  # 提交与等待不写文档
    res = e.ok(
        "word_autocite_apply",
        job_id=queued["job_id"],
        choices=[{"sid": first["sid"], "citekeys": first["default_keys"]}],
    )
    assert res["inserted"] == [first["sid"]] and len(doc.cite_controls()) == 1
    assert e.err("word_autocite_apply", job_id="nope", choices=[])["code"] == "job_not_found"


def test_autocite_needs_confirmation(small_lib_path: Path) -> None:
    prepare_word_library(small_lib_path)
    big = FakeDoc("大文档.docx", [f"{i} " + "word " * 900 for i in range(3)])
    e = make_env(small_lib_path, FakeWord([big]))
    try:
        err = e.err("word_autocite")
        assert err["code"] == "confirmation_required" and err["details"]["estimated_calls"] > 20
    finally:
        e.runner.shutdown(wait=False)
        e.ctx.close()


def _sel_env(small_lib_path: Path, tmp_path: Path) -> tuple[McpEnv, FakeDoc]:
    prepare_word_library(small_lib_path)
    doc = main_doc(tmp_path / "docs")
    doc.set_cursor(1, 0, select=len(S1))
    factory = word_ctx_factory(small_lib_path, FakeWord([doc]), make_sel_llm())
    ctx = factory()
    runner = JobRunner(factory)
    return McpEnv(small_lib_path, ctx, runner, build_server(ctx, runner)), doc


def test_selection_target_cite_selection_and_apply(small_lib_path: Path, tmp_path: Path) -> None:
    e, doc = _sel_env(small_lib_path, tmp_path)
    try:
        tools = _tools(e)
        assert tools["word_selection_target"].annotations.read_only_hint is True
        assert tools["word_cite_selection"].annotations.open_world_hint is True
        assert "target" not in tools["word_cite_selection_apply"].input_schema["properties"]
        t = e.ok("word_selection_target")
        assert t["sentence"] == S1 and t["anchor"] and doc.cite_controls() == []
        queued = e.ok("word_cite_selection", citekeys=[CK1, CK2])
        assert queued["status"] == "queued"
        rec = wait(e, queued["job_id"])
        assert rec["result"]["default_keys"] == [CK1] and doc.cite_controls() == []
        res = e.ok("word_cite_selection_apply", job_id=queued["job_id"], citekeys=[CK1])
        assert res["inserted"] is True and res["at_caret"] is False
        assert len(doc.cite_controls()) == 1 and len(doc.undo_records) == 1
        err = e.err("word_cite_selection_apply", job_id="nope", citekeys=[CK1])
        assert err["code"] == "job_not_found"
        assert e.err("word_cite_selection_apply", job_id=queued["job_id"], citekeys=[])["code"] == (
            "invalid_argument"
        )
        err = e.err("word_cite_selection", max_candidates=200)
        assert err["code"] == "confirmation_required"
        doc.set_cursor(0, 0, select=3)
        assert e.err("word_selection_target")["code"] == "invalid_argument"
    finally:
        e.runner.shutdown(wait=False)
        e.ctx.close()


def test_plain_preview_then_apply(env: tuple[McpEnv, FakeWord, FakeDoc]) -> None:
    e, word, _ = env
    res = e.ok("word_plain")
    assert res["applied"] is False and word.opened_files == []
    copy = Path(res["preview"]["copy_path"])
    assert not copy.exists()
    res = e.ok("word_plain", apply=True)
    assert res["applied"] is True and Path(res["result"]["path"]).is_file()
    assert len(word.opened_files) == 1


def test_upgrade_legacy_preview_then_apply(small_lib_path: Path, tmp_path: Path) -> None:
    doc = FakeDoc(
        "旧稿.docx",
        ["正文引用[1]与[2]。", Para(["References"], "标题 1"), "旧条目一", "旧条目二"],
        path=str(tmp_path / "旧稿.docx"),
    )
    write_citemap(doc, [CK1, CK2])
    e = make_env(small_lib_path, FakeWord([doc]))
    try:
        res = e.ok("word_upgrade_legacy")
        assert res["applied"] is False and len(res["preview"]["markers"]) == 2
        assert doc.cite_controls() == []
        res = e.ok("word_upgrade_legacy", apply=True)
        assert res["applied"] is True and res["result"]["converted"] == 2
        assert len(doc.cite_controls()) == 2
    finally:
        e.runner.shutdown(wait=False)
        e.ctx.close()
