"""全流程（规格 06 第 6 节第 2 条）。

SDK 内存客户端走 inbox_add -> ingest -> job_wait -> 审核 -> paper_show。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from papernest.interfaces.mcp.server import build_server
from papernest.services.jobs import JobRunner
from tests.helpers.flow_env import (
    C01_CITEKEY,
    FLOW_FILES,
    FLOW_NAMES,
    fixture_ctx_factory,
    flow_sources,
)
from tests.helpers.ingest_fixture import FixtureLLM
from tests.helpers.mcp_env import McpEnv, library_digest


@pytest.fixture
def env(small_lib_path: Path) -> Iterator[tuple[McpEnv, FixtureLLM]]:
    llm = FixtureLLM()
    factory = fixture_ctx_factory(small_lib_path, llm)
    ctx = factory()
    runner = JobRunner(factory)
    yield McpEnv(small_lib_path, ctx, runner, build_server(ctx, runner)), llm
    runner.shutdown(wait=False)
    ctx.close()


def test_inbox_ingest_review_resolve_flow(env: tuple[McpEnv, FixtureLLM], tmp_path: Path) -> None:
    e, llm = env
    files = flow_sources(tmp_path / "scratch")
    base_total = e.ok("paper_list", limit=200)["total"]

    # 1) inbox_add：三个文件复制进 inbox
    added = e.ok("inbox_add", paths=[str(files[fid]) for fid in FLOW_FILES])
    assert len(added["items"]) == 3
    listed = e.ok("inbox_list")["items"]
    assert {i["path"] for i in listed} == set(FLOW_NAMES.values())

    # 2) ingest(apply=false)：只有预览，库内容与任务表都不变，不调 LLM
    before = library_digest(e.root)
    preview = e.ok("ingest")
    assert preview["applied"] is False
    assert len(preview["preview"]["files"]) == 3
    assert library_digest(e.root) == before
    assert e.ok("job_list")["items"] == [] and llm.count() == 0
    assert e.ok("paper_list", limit=200)["total"] == base_total

    # 3) ingest(apply=true)：提交后台任务，job_wait 等到终态
    started = e.ok("ingest", apply=True)
    assert started["applied"] is True and started["status"] == "queued"
    job_id = started["job_id"]
    done = e.ok("job_wait", job_id=job_id, timeout_seconds=30)
    assert done["finished"] is True and done["status"] == "succeeded"
    assert [i["citekey"] for i in done["result"]["ingested"]] == [C01_CITEKEY]
    assert (llm.count("c01"), llm.count("c14"), llm.count("c12")) == (1, 1, 0)
    assert e.ok("paper_list", limit=200)["total"] == base_total + 1

    # 4) review_list：两条待裁决
    items = e.ok("review_list")["items"]
    assert sorted(i["kind"] for i in items) == ["metadata_missing", "needs_ocr"]
    missing = next(i for i in items if i["kind"] == "metadata_missing")
    assert e.ok("review_list", kind="needs_ocr")["items"][0]["kind"] == "needs_ocr"
    shown = e.ok("review_show", item_id=missing["id"])
    assert shown["actions"] == ["ingest", "skip", "exclude"]

    # 5) review_resolve：预览不改任何东西；apply=true 才入库
    decision = {"action": "ingest", "year": 2024}
    before = library_digest(e.root)
    dry = e.ok("review_resolve", item_id=missing["id"], decision=decision)
    assert dry["applied"] is False
    assert library_digest(e.root) == before
    assert e.ok("review_show", item_id=missing["id"])["status"] == "open"
    res = e.ok("review_resolve", item_id=missing["id"], decision=decision, apply=True)
    assert res["applied"] is True
    citekey = res["result"]["citekey"]
    assert citekey.startswith("2024-Joule-")
    assert res["result"]["item"]["status"] == "resolved"
    assert res["result"]["item"]["decided_by"] == "agent:mcp"

    # 6) paper_show：新文献可读，笔记与元数据都在
    paper = e.ok("paper_show", citekey=citekey)
    assert paper["paper"]["citekey"] == citekey
    assert paper["paper"]["year"] == 2024 and paper["paper"]["journal"] == "Joule"
    assert paper["paper"]["title"] == "Operando mapping of lithium plating in graphite anodes"
    assert paper["sections"] and paper["si_files"] == []
    assert e.ok("paper_list", limit=200)["total"] == base_total + 2
    assert [i["kind"] for i in e.ok("review_list")["items"]] == ["needs_ocr"]
