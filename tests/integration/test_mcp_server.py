"""MCP 服务器：工具白名单、只读工具、apply=false 不改库、错误结构、资源。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from papernest.core.library import sha256_file
from papernest.interfaces.mcp.server import TOOL_NAMES
from tests.helpers.mcp_env import McpEnv, library_digest, make_env
from tests.helpers.minipdf import write_pdf
from tests.unit.test_enrich import SOLID, FakeCrossref, work

CK = "2024-ACSNano-Quantum-Dot-Array"

# 规格 06 第 2 节表格的 MCP 列
SPEC_TOOLS = {
    "library_info", "library_init", "paper_list", "paper_show", "paper_search", "paper_enrich",
    "export", "paper_delete", "paper_rename", "paper_merge", "trash_list", "index_rebuild",
    "doctor", "ingest", "ingest_urls_plan", "ingest_urls_apply", "inbox_add", "inbox_list",
    "review_list",
    "review_show", "review_resolve", "job_list", "job_show", "job_cancel", "job_resume", "job_wait",
    "config_library_show", "profile_show", "vocab_show", "usage",
    "cite", "topic_digest", "topic_draft", "topic_list", "topic_show", "topic_check", "topic_save",
    "topic_docx", "paper_regenerate", "perf_extract", "perf_query",
    "discover_fields", "discover", "discover_runs", "discover_show", "discover_export",
    "discover_watermarks", "wanted_add", "wanted_list", "wanted_dismiss", "wanted_reset",
    "acquire", "acquire_status", "ingest_meta_plan", "ingest_meta_apply", "paper_attach_plan",
    "paper_attach_apply", "paper_clear_basis", "discover_export_refs",
    "word_status", "word_styles", "word_insert", "word_refresh", "word_set_style",
    "word_autocite", "word_autocite_apply", "word_plain", "word_upgrade_legacy",
    "word_selection_target", "word_cite_selection", "word_cite_selection_apply",
}  # fmt: skip


@pytest.fixture
def env(small_lib_path: Path) -> Iterator[McpEnv]:
    e = make_env(small_lib_path)
    yield e
    e.runner.shutdown(wait=False)
    e.ctx.close()


def _review_item(env: McpEnv, kind: str = "needs_ocr", name: str = "scan.pdf") -> str:
    f = env.root / "inbox" / name
    f.parent.mkdir(exist_ok=True)
    f.write_bytes(b"%PDF-1.4 scanned " + name.encode())
    payload: dict[str, Any] = {
        "source": {"path": str(f), "sha256": sha256_file(f), "original_name": name},
        "job_id": None,
        "extract_ref": None,
        "resolved": None,
        "si": [],
        "message": "扫描版",
    }
    return env.ctx.state.review_add(kind, payload).id  # type: ignore[arg-type]


# ---- 工具清单 ----


def test_tool_list_is_exactly_the_whitelist(env: McpEnv) -> None:
    async def names(client: Any) -> list[str]:
        return [t.name for t in (await client.list_tools()).tools]

    listed = env.run(names)
    assert len(listed) == len(set(listed))
    assert set(listed) == SPEC_TOOLS == set(TOOL_NAMES)


def test_no_dangerous_tools(env: McpEnv) -> None:
    async def names(client: Any) -> list[str]:
        return [t.name for t in (await client.list_tools()).tools]

    banned = ("exec", "shell", "command", "library_open", "set_key", "delete_key", "_set")
    for name in env.run(names):
        if name == "word_set_style":  # 换文档的引用样式，不是写配置
            continue
        assert not any(b in name for b in banned), name


def test_tools_have_chinese_descriptions(env: McpEnv) -> None:
    async def tools(client: Any) -> list[Any]:
        return (await client.list_tools()).tools  # type: ignore[no-any-return]

    for t in env.run(tools):
        assert t.description and any("一" <= ch <= "鿿" for ch in t.description), t.name


# ---- 只读工具正常路径 ----


def test_library_info(env: McpEnv) -> None:
    info = env.ok("library_info")
    assert info["papers"] == 12 and info["format_version"] == 3


def test_paper_list_and_show_and_search(env: McpEnv) -> None:
    lst = env.ok("paper_list", limit=3)
    assert lst["library_total"] == 12 and len(lst["items"]) == 3
    filtered = env.ok("paper_list", year_from=2024, year_to=2024)
    assert all(i["citekey"].startswith("2024-") for i in filtered["items"])
    detail = env.ok("paper_show", citekey=CK)
    assert detail["paper"]["citekey"] == CK and detail["body"]
    assert detail["main_file"].endswith(f"{CK}.pdf") and len(detail["si_files"]) == 2
    hit = env.ok("paper_search", query="Quantum")
    assert CK in [i["citekey"] for i in hit["items"]]


def test_doctor_and_inbox_list(env: McpEnv) -> None:
    assert "issues" in env.ok("doctor")
    assert env.ok("inbox_list") == {"items": []}


def test_ingest_urls_plan_and_apply_preview(env: McpEnv) -> None:
    from tests.helpers.web_ingest_env import FakeWeb, html_page

    url = "https://docs.example.org/guide"
    env.ctx.web = FakeWeb({url: html_page("tech_doc.html", url)})
    plan = env.ok("ingest_urls_plan", urls=[url, "ftp://bad.example.org/x"])
    assert [i["route"] for i in plan["items"]] == ["webpage", "invalid"]
    before = library_digest(env.root)
    prev = env.ok("ingest_urls_apply", plan_id=plan["plan_id"])
    assert prev["applied"] is False
    assert [i["url"] for i in prev["preview"]["items"]] == [url]
    assert prev["preview"]["llm_calls"] == 1
    assert library_digest(env.root) == before  # 不带 apply 不改库
    assert env.err("ingest_urls_apply", plan_id="0123456789ab")["code"] == "invalid_argument"
    assert env.err("ingest_urls_plan", urls=[])["code"] == "invalid_argument"


def test_review_list_and_show(env: McpEnv) -> None:
    assert env.ok("review_list") == {"items": []}
    rid = _review_item(env)
    items = env.ok("review_list")["items"]
    assert [i["id"] for i in items] == [rid]
    assert env.ok("review_list", kind="duplicate") == {"items": []}
    shown = env.ok("review_show", item_id=rid)
    assert shown["kind"] == "needs_ocr" and shown["actions"] == ["skip", "keep", "exclude"]
    assert env.err("review_list", status="weird")["code"] == "invalid_argument"


def test_config_profile_vocab_usage(env: McpEnv) -> None:
    cfg = env.ok("config_library_show")
    assert cfg["config"]["library"]["format_version"] == 3
    assert env.ok("profile_show")["name"] == "profile.md"
    assert env.ok("vocab_show", name="tags")["exists"] is True
    assert env.err("vocab_show", name="bogus")["code"] == "invalid_argument"
    assert env.ok("usage") == {"items": []}
    assert env.err("usage", since="昨天")["code"] == "invalid_argument"


# ---- apply=false 不改库 ----


def test_previews_do_not_modify_library(env: McpEnv, tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "paper.pdf", ["hello"])
    env.ok("inbox_add", paths=[str(pdf)])
    rid = _review_item(env)
    before = library_digest(env.root)
    new_lib = tmp_path / "other-lib"

    prev = env.ok("ingest")
    assert prev["applied"] is False and len(prev["preview"]["files"]) >= 1
    prev = env.ok("review_resolve", item_id=rid, decision={"action": "skip"})
    assert prev["applied"] is False and prev["preview"]["valid"] is True
    prev = env.ok("index_rebuild")
    assert prev["applied"] is False and prev["preview"]["papers"] == 12
    prev = env.ok("library_init", path=str(new_lib))
    assert prev["applied"] is False and not new_lib.exists()
    env.ctx.crossref = FakeCrossref()
    env.ctx.crossref.by["10.1000/fix.0009"] = work(  # type: ignore[attr-defined]
        "Solid-state battery interfaces", "10.1000/fix.0009", volume="7", issue="2", pages="1-9"
    )
    prev = env.ok("paper_enrich", citekeys=[SOLID])
    assert prev["applied"] is False and len(prev["preview"]["changes"]) == 1
    assert env.ok("job_list") == {"items": []}  # ingest 预览没有提交任务

    assert library_digest(env.root) == before
    assert env.ctx.state.review_get(rid).status == "open"  # type: ignore[union-attr]


def test_apply_true_does_change(env: McpEnv, tmp_path: Path) -> None:
    rid = _review_item(env)
    src = env.root / "inbox" / "scan.pdf"
    res = env.ok("review_resolve", item_id=rid, decision={"action": "skip"}, apply=True)
    assert res["applied"] is True and res["result"]["item"]["status"] == "resolved"
    assert res["result"]["item"]["decided_by"] == "agent:mcp"
    assert not src.exists()

    rebuilt = env.ok("index_rebuild", apply=True)
    assert rebuilt["applied"] is True

    new_lib = tmp_path / "other-lib"
    made = env.ok("library_init", path=str(new_lib), name="新库", apply=True)
    assert made["result"]["name"] == "新库" and (new_lib / "papernest.toml").is_file()
    assert env.err("library_init", path=str(new_lib))["code"] == "library_exists"


def test_inbox_add(env: McpEnv, tmp_path: Path) -> None:
    a = write_pdf(tmp_path / "a.pdf", ["alpha"])
    res = env.ok("inbox_add", paths=[str(a)])
    assert res["items"][0]["inbox"] == "a.pdf"
    assert [i["path"] for i in env.ok("inbox_list")["items"]] == ["a.pdf"]
    txt = tmp_path / "x.txt"
    txt.write_text("x", encoding="utf-8")
    err = env.err("inbox_add", paths=[str(txt)])
    assert err["code"] == "invalid_argument"
    assert env.err("inbox_add", paths=[str(tmp_path / "none.pdf")])["code"] == "source_missing"


def test_paper_enrich_apply(env: McpEnv) -> None:
    env.ctx.crossref = FakeCrossref()
    env.ctx.crossref.by["10.1000/fix.0009"] = work(  # type: ignore[attr-defined]
        "Solid-state battery interfaces", "10.1000/fix.0009", volume="7", issue="2", pages="1-9"
    )
    res = env.ok("paper_enrich", citekeys=[SOLID], apply=True)
    assert res["applied"] is True and res["result"]["result"]["written"] == [SOLID]
    assert env.ok("paper_show", citekey=SOLID)["paper"]["volume"] == "7"


def test_paper_enrich_offline_is_structured_error(env: McpEnv) -> None:
    assert env.err("paper_enrich", all=True)["code"] == "not_supported"


# ---- 错误结构 ----


def test_error_results_are_structured(env: McpEnv) -> None:
    err = env.err("paper_show", citekey="2099-No-Such-Paper")
    assert err["code"] == "citekey_not_found" and err["details"] == {
        "citekey": "2099-No-Such-Paper"
    }
    assert env.err("paper_show", citekey="nope")["code"] == "citekey_invalid"
    assert env.err("review_show", item_id="nope")["code"] == "review_not_found"
    assert env.err("job_show", job_id="nope")["code"] == "job_not_found"
    assert env.err("job_wait", job_id="nope", timeout_seconds=1)["code"] == "job_not_found"
    assert env.err("paper_enrich")["code"] == "invalid_argument"  # citekeys 与 all 都没给
    assert env.err("ingest", limit="abc")["code"] == "invalid_argument"  # SDK 参数校验也同构
    assert env.err("no_such_tool")["code"] == "invalid_argument"
    bad = env.err("paper_list", limit=0)
    assert bad["details"]["errors"][0]["field"] == "limit"


def test_review_resolve_errors(env: McpEnv) -> None:
    rid = _review_item(env)
    for apply in (False, True):
        err = env.err("review_resolve", item_id=rid, decision={"action": "bind", "citekey": CK},
                      apply=apply)  # fmt: skip
        assert err["code"] == "invalid_argument" and "actions" in err["details"]
        assert env.err("review_resolve", item_id=rid, decision={"nope": 1}, apply=apply)[
            "code"
        ] == ("invalid_argument")
    assert env.ctx.state.review_get(rid).status == "open"  # type: ignore[union-attr]


def test_secret_like_text_is_scrubbed_from_errors(env: McpEnv) -> None:
    from papernest.interfaces.mcp.results import error_result

    res = error_result("x", "boom", {"api_key": "sk-abcdefghijklmnop1234"})
    assert res.structured_content is not None
    assert "sk-abcdefghijklmnop1234" not in str(res.structured_content)


# ---- 资源 ----


def test_resources(env: McpEnv) -> None:
    async def read(client: Any) -> tuple[str, str, Any]:
        note = await client.read_resource(f"papernest://note/{CK}")
        prof = await client.read_resource("papernest://profile")
        try:
            await client.read_resource("papernest://note/2099-No-Such-Paper")
        except Exception as e:  # noqa: BLE001 - 只关心确实出错
            return note.contents[0].text, prof.contents[0].text, e
        return note.contents[0].text, prof.contents[0].text, None

    note, prof, missing = env.run(read)
    assert note.startswith("---") and CK in note
    assert prof == (env.root / "profile.md").read_text(encoding="utf-8")
    assert missing is not None
