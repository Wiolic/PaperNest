"""收件"待过目"（10c 第 2.3 节）与收件汇总（第 2.4 节）。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import DiscoveryHit
from papernest.services import inbox_feed, review, triage
from papernest.services import maintenance as mt
from papernest.services.context import ServiceContext
from papernest.services.ingest_web import IngestUrlReport, apply_ingest_urls, plan_ingest_urls
from papernest.services.jobs import run_foreground
from tests.helpers.ingest_env import Env, make_env
from tests.helpers.web_ingest_env import FakeWeb, WebLLM, html_page, make_web_ctx

C01 = "2024-JACS-Cobalt-Ketone-Transfer-Hydrogenation"
DOC = "https://docs.example.org/guide"


@pytest.fixture
def env(small_lib_path: Path, tmp_path: Path) -> Env:
    return make_env(small_lib_path, tmp_path)


def ingest(env: Env, *ids: str, name: str = "solo") -> None:
    rec = run_foreground(
        env.ctx, "ingest", env.solo(*ids, name=name).model_dump(mode="json"), console=False
    )
    assert rec.status == "succeeded", rec.error


def triage_keys(ctx: ServiceContext) -> list[str]:
    return [t.citekey for t in triage.list_triage(ctx)]


# ---- 插入时机 ----


def test_old_library_papers_are_not_in_triage(env: Env) -> None:
    env.ctx.index.sync()
    assert len(env.ctx.library.list_citekeys()) == 12
    assert triage.list_triage(env.ctx) == []  # 旧库已有的文献不插
    assert env.ctx.state.triage_list(include_cleared=True) == []


def test_ingest_commit_records_triage(env: Env) -> None:
    ingest(env, "c01")
    assert triage_keys(env.ctx) == [C01]
    (item,) = triage.list_triage(env.ctx)
    assert item.title and item.added_at


def test_review_ingest_anyway_records_triage(env: Env) -> None:
    ingest(env, "c10")  # c10 判为疑似重复，进审核
    assert triage_keys(env.ctx) == []
    (item,) = review.list_items(env.ctx, kind="duplicate")
    res = review.resolve(env.ctx, item.id, {"action": "ingest"}, "user:cli")
    assert res.citekey and triage_keys(env.ctx) == [res.citekey]


def test_metadata_missing_ingest_records_triage(env: Env) -> None:
    ingest(env, "c14")
    (item,) = review.list_items(env.ctx, kind="metadata_missing")
    assert triage_keys(env.ctx) == []
    res = review.resolve(env.ctx, item.id, {"action": "ingest", "year": 2020}, "user:cli")
    assert triage_keys(env.ctx) == [res.citekey]


def test_skipped_or_excluded_review_is_not_triaged(env: Env) -> None:
    ingest(env, "c10")
    (item,) = review.list_items(env.ctx, kind="duplicate")
    review.resolve(env.ctx, item.id, {"action": "skip"}, "user:cli")
    assert triage_keys(env.ctx) == []


def test_web_ingest_records_triage(small_lib_path: Path) -> None:
    web = FakeWeb({DOC: html_page("tech_doc.html", DOC)})
    ctx = make_web_ctx(small_lib_path, web, WebLLM())
    now = datetime(2026, 12, 10, 10, 0)
    plan = plan_ingest_urls(ctx, [DOC], now=lambda: now)
    rec = apply_ingest_urls(ctx, plan.plan_id, None, now=lambda: now)
    assert rec.status == "succeeded" and rec.result is not None
    (res,) = IngestUrlReport.model_validate(rec.result).results
    assert res.citekey and triage_keys(ctx) == [res.citekey]
    ctx.close()


# ---- 通过 / 撤销 / 连带删除 ----


def test_clear_and_restore(env: Env) -> None:
    ingest(env, "c01")
    triage.clear_triage(env.ctx, C01)
    assert triage_keys(env.ctx) == []
    assert [r.citekey for r in env.ctx.state.triage_list(include_cleared=True)] == [C01]
    triage.restore_triage(env.ctx, C01)
    assert triage_keys(env.ctx) == [C01]


def test_clear_unknown_raises(env: Env) -> None:
    with pytest.raises(PaperNestError) as e:
        triage.clear_triage(env.ctx, "2000-X-Nope")
    assert e.value.code == ErrorCode.NOT_FOUND


def test_delete_paper_removes_triage_row(env: Env) -> None:
    ingest(env, "c01")
    env.ctx.state.research_meta_touch(C01)
    mt.apply_delete(env.ctx, mt.plan_delete(env.ctx, [C01]))
    assert env.ctx.state.triage_list(include_cleared=True) == []
    assert C01 not in env.ctx.state.research_meta()


def test_rename_paper_moves_triage_row(env: Env) -> None:
    ingest(env, "c01")
    new = "2024-JACS-Cobalt-Ketone-Renamed"
    mt.apply_rename(env.ctx, mt.plan_rename(env.ctx, C01, new))
    assert triage_keys(env.ctx) == [new]


# ---- 收件汇总 ----


def test_list_inbox_merges_five_sources_newest_first(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    ctx.index.sync()
    ck = "2021-JACS-Ruthenium-Acid-Stability"
    # new：只有登记了的才算
    ctx.state.triage_add(ck)
    # review
    item = ctx.state.review_add(
        "duplicate", {"source": {"original_name": "dup.pdf"}, "message": "疑似重复"}, None
    )
    # hit：最近一次运行里状态为 new 的；其他状态不出现
    run = ctx.state.discovery_run_create("电催化", "incremental", None, None, {})
    ctx.state.discovery_hits_put(
        run.id,
        [
            DiscoveryHit(run_id=run.id, key="doi:10.1/a", title="候选甲", status="new", year=2026),
            DiscoveryHit(run_id=run.id, key="doi:10.1/b", title="候选乙", status="dismissed"),
        ],
    )
    # want
    w = ctx.state.wanted_add(title="想要的文献", doi="10.1/w")
    ctx.state.wanted_add(title="已入库的", doi="10.1/x", status="ingested")
    # error
    ctx.state.ledger_put("f" * 64, "broken.pdf", "error", None, "internal")

    entries = inbox_feed.list_inbox(ctx)
    by_kind = {e.kind: e for e in entries}
    assert set(by_kind) == {"new", "review", "hit", "want", "error"} and len(entries) == 5
    assert by_kind["new"].key == ck and by_kind["new"].title
    assert by_kind["review"].key == item.id and by_kind["review"].sub_kind == "疑似重复"
    assert by_kind["review"].title == "dup.pdf"
    assert by_kind["hit"].key == f"{run.id}|doi:10.1/a" and by_kind["hit"].title == "候选甲"
    assert by_kind["want"].key == w.id and by_kind["want"].title == "想要的文献"
    assert by_kind["error"].title == "broken.pdf" and by_kind["error"].subtitle == "internal"
    # 按时间倒序（字符串 ISO 时间）
    whens = [e.when for e in entries]
    assert whens == sorted(whens, reverse=True)
    # 只取某几类
    only = inbox_feed.list_inbox(ctx, {"review", "error"})
    assert {e.kind for e in only} == {"review", "error"}
    counts = inbox_feed.inbox_counts(ctx)
    assert counts.total == 5 and counts.by_kind == {
        "new": 1,
        "review": 1,
        "hit": 1,
        "want": 1,
        "error": 1,
    }
    ctx.close()


def test_list_inbox_empty_and_hits_use_latest_run_only(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    assert inbox_feed.list_inbox(ctx) == []
    old = ctx.state.discovery_run_create("电催化", "incremental", None, None, {})
    ctx.state.discovery_hits_put(
        old.id, [DiscoveryHit(run_id=old.id, key="doi:10.1/o", status="new")]
    )
    new = ctx.state.discovery_run_create("电催化", "incremental", None, None, {})
    ctx.state.discovery_hits_put(
        new.id, [DiscoveryHit(run_id=new.id, key="doi:10.1/n", status="new")]
    )
    keys = [e.key for e in inbox_feed.list_inbox(ctx, {"hit"})]
    assert keys == [f"{new.id}|doi:10.1/n"]
    ctx.close()


def test_list_inbox_hides_hits_ingested_after_the_run(small_lib_path: Path) -> None:
    # 查新时还不在库、之后才入库的候选，状态仍是 new；收件里不再列出（10c 第 7 段验收发现）
    ctx = ServiceContext.open(small_lib_path)
    ctx.index.sync()
    run = ctx.state.discovery_run_create("电催化", "incremental", None, None, {})
    ctx.state.discovery_hits_put(
        run.id,
        [
            DiscoveryHit(
                run_id=run.id,
                key="doi:10.1000/fix.0012",
                doi="10.1000/FIX.0012",
                title="已入库",
                status="new",
            ),
            DiscoveryHit(
                run_id=run.id, key="doi:10.1/new", doi="10.1/new", title="新的", status="new"
            ),
        ],
    )
    assert [e.title for e in inbox_feed.list_inbox(ctx, {"hit"})] == ["新的"]
    assert inbox_feed.inbox_counts(ctx).by_kind["hit"] == 1
    ctx.close()
