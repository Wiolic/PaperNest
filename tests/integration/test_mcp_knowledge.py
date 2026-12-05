"""知识类 MCP 工具：cite、topic_*、paper_regenerate、perf_*（规格 07 第 8 节）。LLM 用替身。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from papernest.interfaces.mcp.server import build_server
from papernest.services import knowledge_ops
from papernest.services.jobs import JobRunner
from tests.helpers.knowledge_env import (
    NICKEL,
    RUTH,
    KnowledgeLLM,
    ctx_factory,
    prepare_library,
)
from tests.helpers.mcp_env import McpEnv, library_digest


@pytest.fixture
def env(small_lib_path: Path) -> Iterator[tuple[McpEnv, KnowledgeLLM]]:
    prepare_library(small_lib_path)
    llm = KnowledgeLLM()
    factory = ctx_factory(small_lib_path, llm)
    ctx = factory()
    runner = JobRunner(factory)
    yield McpEnv(small_lib_path, ctx, runner, build_server(ctx, runner)), llm
    runner.shutdown(wait=False)
    ctx.close()


def wait(e: McpEnv, job_id: str) -> dict[str, Any]:
    res = e.ok("job_wait", job_id=job_id, timeout_seconds=20)
    assert res["finished"] and not res["timed_out"], res
    return res


# ---- 工具注解 ----


def test_annotations_follow_semantics(env: tuple[McpEnv, KnowledgeLLM]) -> None:
    e, _ = env

    async def tools(client: Any) -> dict[str, Any]:
        return {t.name: t.annotations for t in (await client.list_tools()).tools}

    ann = e.run(tools)
    for name in ("topic_digest", "topic_list", "topic_show", "topic_check", "perf_query"):
        assert ann[name].read_only_hint is True, name
    for name in ("paper_regenerate", "perf_extract", "topic_save"):
        assert ann[name].read_only_hint is False and ann[name].destructive_hint is True, name
    for name in ("cite", "topic_draft"):  # 调 LLM、不改笔记
        assert ann[name].read_only_hint is False and ann[name].destructive_hint is False, name
        assert ann[name].open_world_hint is True


# ---- cite ----


def test_cite_submits_job_and_returns_claims(env: tuple[McpEnv, KnowledgeLLM]) -> None:
    e, llm = env
    res = e.ok("cite", text="一句话。", keywords=["zebrafish"], citekeys=[RUTH])
    assert res["status"] == "queued" and res["estimated_calls_max"] >= 1
    done = wait(e, res["job_id"])
    assert done["status"] == "succeeded"
    judged = done["result"]["claims"][0]["judged"]
    assert [j["citekey"] for j in judged] == [RUTH] and judged[0]["verdict"] == "support"
    assert llm.count("segment") == 0


def test_cite_over_20_calls_needs_confirm_true(env: tuple[McpEnv, KnowledgeLLM]) -> None:
    e, llm = env
    args: dict[str, Any] = {"text": "一段文字。" * 5, "mode": "paragraph", "max_candidates": 50}
    d = e.err("cite", **args)
    assert d["code"] == "confirmation_required"
    assert (
        d["details"]["estimated_calls"] > 20
        and str(d["details"]["estimated_calls"]) in d["message"]
    )
    assert llm.count() == 0 and e.ok("job_list")["items"] == []
    res = e.ok("cite", **args, confirm=True)
    assert wait(e, res["job_id"])["status"] == "succeeded" and llm.count() > 0


def test_cite_errors(env: tuple[McpEnv, KnowledgeLLM]) -> None:
    e, llm = env
    assert e.err("cite", text="   ")["code"] == "invalid_argument"
    assert e.err("cite", text="x", title_regex="(")["code"] == "invalid_argument"
    assert e.err("cite", text="x", mode="bogus")["code"] == "invalid_argument"  # 不符 schema
    assert llm.count() == 0


# ---- topic ----


def test_topic_digest_and_draft(env: tuple[McpEnv, KnowledgeLLM]) -> None:
    e, llm = env
    dg = e.ok("topic_digest", tags=["电催化"])
    assert {RUTH, NICKEL} <= {p["citekey"] for p in dg["papers"]}
    assert e.err("topic_digest")["code"] == "invalid_argument"
    before = library_digest(e.root)
    res = e.ok("topic_draft", name="酸性 OER", citekeys=[RUTH, NICKEL])
    assert res["status"] == "queued"
    assert wait(e, res["job_id"])["status"] == "succeeded" and llm.count("draft") == 1
    after = library_digest(e.root)
    new = set(after) - set(before)
    assert new == {"exports/topics/酸性-OER.draft.md"}  # 只写 exports/
    assert {k for k in before if before[k] != after[k]} == set()


def test_topic_draft_validates_before_submitting(env: tuple[McpEnv, KnowledgeLLM]) -> None:
    e, llm = env
    assert e.err("topic_draft", name="x")["code"] == "invalid_argument"  # 无条件
    assert e.err("topic_draft", name="...", tags=["电催化"])["code"] == "invalid_argument"
    assert e.ok("job_list")["items"] == [] and llm.count() == 0


def test_topic_save_defaults_to_preview(env: tuple[McpEnv, KnowledgeLLM]) -> None:
    e, _ = env
    md = f"# 综述\n\n引用 [[{RUTH}]] 与 [[no-such-key]]。\n"
    target = e.root / "topics" / "我的综述.md"
    pv = e.ok("topic_save", name="我的综述", markdown=md)
    assert pv["applied"] is False and not target.exists()  # apply 缺省 false
    assert pv["preview"]["plan"]["check"]["missing"] == ["no-such-key"]
    done = e.ok("topic_save", name="我的综述", markdown=md, apply=True)
    assert done["applied"] is True and done["result"]["path"] == "topics/我的综述.md"
    assert target.read_text(encoding="utf-8").startswith("# 综述")
    ov = e.ok("topic_save", name="我的综述", markdown="# 新\n")
    assert ov["applied"] is False and ov["preview"]["plan"]["exists"] is True
    assert target.read_text(encoding="utf-8").startswith("# 综述")  # 覆盖预览不写


def test_topic_show_list_check_docx(env: tuple[McpEnv, KnowledgeLLM]) -> None:
    e, _ = env
    assert e.ok("topic_list")["items"] == []
    md = f"# 综述\n\n[[{RUTH}]] [[no-such-key]]\n"
    e.ok("topic_save", name="我的综述", markdown=md, apply=True)
    assert [t["slug"] for t in e.ok("topic_list")["items"]] == ["我的综述"]
    assert RUTH in e.ok("topic_show", name="我的综述")["markdown"]
    assert e.ok("topic_check", name="我的综述")["missing"] == ["no-such-key"]
    assert e.ok("topic_check", markdown="[[" + RUTH + "]]")["ok"] is True
    res = e.ok("topic_docx", name="我的综述")
    assert Path(res["path"]) == e.root / "exports" / "topics" / "我的综述.docx"
    assert Path(res["path"]).is_file() and res["missing_citekeys"] == ["no-such-key"]
    assert res["export_path"] == "topics/我的综述.docx"


def test_topic_errors(env: tuple[McpEnv, KnowledgeLLM]) -> None:
    e, _ = env
    assert e.err("topic_show", name="不存在")["code"] == "source_missing"
    assert e.err("topic_docx", name="不存在")["code"] == "source_missing"
    assert e.err("topic_check")["code"] == "invalid_argument"
    assert e.err("topic_check", name="a", markdown="b")["code"] == "invalid_argument"
    assert e.err("topic_save", name="x", markdown="  ")["code"] == "invalid_argument"


# ---- paper_regenerate ----


def test_regenerate_defaults_to_preview_with_call_count(env: tuple[McpEnv, KnowledgeLLM]) -> None:
    e, llm = env
    before = library_digest(e.root)
    pv = e.ok("paper_regenerate", citekeys=[RUTH])
    assert pv["applied"] is False and pv["estimated_llm_calls"] == 1 and pv["notice"] is None
    assert pv["preview"]["estimated_calls"] == 1
    assert library_digest(e.root) == before and llm.count() == 0
    res = e.ok("paper_regenerate", citekeys=[RUTH], apply=True)
    assert res["applied"] is True and res["status"] == "queued"
    done = wait(e, res["job_id"])
    assert done["status"] == "succeeded" and done["result"]["regenerated"] == [RUTH]


def test_regenerate_preview_notice_over_threshold(
    env: tuple[McpEnv, KnowledgeLLM], monkeypatch: pytest.MonkeyPatch
) -> None:
    e, _ = env
    monkeypatch.setattr(knowledge_ops, "LLM_CALL_NOTICE_THRESHOLD", 0)
    pv = e.ok("paper_regenerate", citekeys=[RUTH])
    assert "预计调用 LLM 1 次" in pv["notice"] and pv["preview"]["many_calls"] is True


def test_regenerate_errors(env: tuple[McpEnv, KnowledgeLLM]) -> None:
    e, llm = env
    assert e.err("paper_regenerate", keyword_regex="(")["code"] == "invalid_argument"
    assert e.err("paper_regenerate", keyword_regex="(", apply=True)["code"] == "invalid_argument"
    assert e.err("paper_regenerate", limit=0)["code"] == "invalid_argument"
    assert e.ok("job_list")["items"] == [] and llm.count() == 0


# ---- perf ----


def test_perf_extract_preview_apply_and_query(env: tuple[McpEnv, KnowledgeLLM]) -> None:
    e, llm = env
    csv = e.root / "data" / "performance.csv"
    before = csv.read_bytes()
    pv = e.ok("perf_extract", citekeys=[NICKEL], force=True)
    assert pv["applied"] is False and pv["estimated_llm_calls"] == 1
    assert csv.read_bytes() == before and llm.count() == 0
    res = e.ok("perf_extract", citekeys=[NICKEL], force=True, apply=True)
    assert wait(e, res["job_id"])["result"]["rows_written"] == 1 and llm.count("perf") == 1

    rows = e.ok("perf_query", citekeys=[NICKEL])["items"]
    assert [r["citekey"] for r in rows] == [NICKEL] and rows[0]["overpotential_mV"] == 250
    hit = e.ok("perf_query", citekeys=[NICKEL], ranges={"overpotential_mV": [None, 300]})
    assert len(hit["items"]) == 1
    miss = e.ok("perf_query", citekeys=[NICKEL], ranges={"overpotential_mV": [300, None]})
    assert miss["items"] == []
    assert len(e.ok("perf_query", test_types=["half-cell"], limit=1)["items"]) <= 1


def test_perf_extract_preview_notice_over_threshold(
    env: tuple[McpEnv, KnowledgeLLM], monkeypatch: pytest.MonkeyPatch
) -> None:
    e, _ = env
    monkeypatch.setattr(knowledge_ops, "LLM_CALL_NOTICE_THRESHOLD", 0)
    pv = e.ok("perf_extract", citekeys=[RUTH], force=True)
    assert "预计调用 LLM 1 次" in pv["notice"]


def test_perf_errors(env: tuple[McpEnv, KnowledgeLLM]) -> None:
    e, llm = env
    assert e.err("perf_query", ranges={"no_such_col": [1, 2]})["code"] == "invalid_argument"
    assert e.err("perf_query", ranges={"overpotential_mV": [1]})["code"] == "invalid_argument"
    assert e.err("perf_query", test_types=["bogus"])["code"] == "invalid_argument"
    assert e.err("perf_extract", title_regex="(", apply=True)["code"] == "invalid_argument"
    assert e.ok("job_list")["items"] == [] and llm.count() == 0
