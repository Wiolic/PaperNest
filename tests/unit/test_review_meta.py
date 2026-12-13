"""审核 meta_check 的裁决与预览（规格 10e 第 5.4 节）。全部替身，不触网。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.note_io import abstract_text
from papernest.core.state import ReviewItem
from papernest.services import review
from papernest.services.context import ServiceContext
from papernest.services.ingest_meta import (
    DoiSource,
    MetaIngestReport,
    apply_ingest_meta,
    plan_ingest_meta,
)
from papernest.services.review_preview import preview_resolve
from tests.unit.test_ingest_meta import (
    ABSTRACT,
    D1,
    FakeCrossref,
    FakeOpenAlex,
    MetaLLM,
    bibfile,
    cr,
    entry,
    llm,
    note_of,
    wk,
)

OTHER_TITLE = "A Completely Different Paper About Batteries"
FILE_TITLE = "Fictional Study of Oxide Stability"


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    c.crossref = FakeCrossref()  # type: ignore[assignment]
    c.openalex = FakeOpenAlex()  # type: ignore[assignment]
    c.llm = MetaLLM()  # type: ignore[assignment]
    yield c
    c.close()


def mismatch_item(ctx: ServiceContext, tmp_path: Path, *, write_notes: bool = False) -> ReviewItem:
    cr(ctx).works[D1] = wk(D1, OTHER_TITLE, abstract=ABSTRACT)
    src = bibfile(tmp_path, entry("a", FILE_TITLE, doi=D1, abstract=ABSTRACT))
    plan = plan_ingest_meta(ctx, src, write_notes=write_notes)
    rec = apply_ingest_meta(ctx, plan.plan_id, write_notes=write_notes)
    rep = MetaIngestReport.model_validate(rec.result)
    item = ctx.state.review_get(rep.reviews[0].item_id)
    assert item is not None
    cr(ctx).calls.clear()
    return item


def suspect_item(ctx: ServiceContext, *, write_notes: bool = False) -> ReviewItem:
    cr(ctx).works[D1] = wk(D1, "Hybrid membrane design for ion transport in aqueous systems")
    plan = plan_ingest_meta(ctx, DoiSource(kind="doi", dois=[D1]), write_notes=write_notes)
    rec = apply_ingest_meta(ctx, plan.plan_id, write_notes=write_notes)
    rep = MetaIngestReport.model_validate(rec.result)
    item = ctx.state.review_get(rep.reviews[0].item_id)
    assert item is not None and item.payload["reason"] == "suspect_duplicate"
    return item


def decide(ctx: ServiceContext, item: ReviewItem, **d: Any) -> review.ResolveResult:
    return review.resolve(ctx, item.id, d, "user:gui")


def n_notes(ctx: ServiceContext) -> int:
    return len(list(ctx.library.notes_dir.glob("*.md")))


# ---- 注册与解析 ----


def test_meta_check_is_resolvable_but_fulltext_rewrite_still_placeholder(
    ctx: ServiceContext,
) -> None:
    assert "meta_check" not in review.NOT_YET_RESOLVABLE
    assert set(review.NOT_YET_RESOLVABLE) == {"fulltext_rewrite"}
    assert review.ACTIONS["meta_check"] == ["ingest", "skip"]
    ft = ctx.state.review_add("fulltext_rewrite", {"citekey": "x"})
    with pytest.raises(PaperNestError) as ei:
        decide(ctx, ft, action="keep")
    assert ei.value.code == ErrorCode.NOT_SUPPORTED


def test_decision_models(ctx: ServiceContext, tmp_path: Path) -> None:
    item = mismatch_item(ctx, tmp_path)
    ok = review.parse_decision(item, {"action": "ingest", "use": "found"})
    assert ok.model_dump(exclude_none=True) == {"action": "ingest", "use": "found"}
    for bad in (
        {"action": "exclude"},
        {"action": "keep"},
        {"action": "ingest", "use": "other"},
        {"action": "ingest", "year": 2020},
        {"action": "use_doi", "doi": D1},
    ):
        with pytest.raises(PaperNestError) as ei:
            review.parse_decision(item, bad)
        assert ei.value.code == ErrorCode.INVALID_ARGUMENT
        assert ei.value.details["actions"] == ["ingest", "skip"]


def test_rest_union_accepts_use() -> None:
    dec = TypeAdapter(review.AnyDecision).validate_python({"action": "ingest", "use": "found"})
    assert dec.model_dump(exclude_unset=True) == {"action": "ingest", "use": "found"}


# ---- doi_mismatch ----


def test_doi_mismatch_skip(ctx: ServiceContext, tmp_path: Path) -> None:
    item = mismatch_item(ctx, tmp_path)
    before = n_notes(ctx)
    res = decide(ctx, item, action="skip")
    assert res.item.status == "resolved" and res.item.decision == {"action": "skip"}
    assert res.citekey is None and n_notes(ctx) == before
    assert cr(ctx).calls == []
    with pytest.raises(PaperNestError) as ei:
        decide(ctx, item, action="skip")
    assert ei.value.code == ErrorCode.REVIEW_CLOSED


def test_doi_mismatch_needs_use_and_stays_open(ctx: ServiceContext, tmp_path: Path) -> None:
    item = mismatch_item(ctx, tmp_path)
    with pytest.raises(PaperNestError) as ei:
        decide(ctx, item, action="ingest")
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert review.get_item(ctx, item.id).status == "open"


def test_doi_mismatch_use_found(ctx: ServiceContext, tmp_path: Path) -> None:
    item = mismatch_item(ctx, tmp_path)
    res = decide(ctx, item, action="ingest", use="found")
    assert res.citekey and res.item.status == "resolved"
    assert res.item.decision == {"action": "ingest", "use": "found"}
    p = note_of(ctx, res.citekey).paper
    assert p.title == OTHER_TITLE and p.doi == D1 and p.note_basis == "metadata"
    assert abstract_text(note_of(ctx, res.citekey)) == ABSTRACT
    assert llm(ctx).calls == []  # write_notes 没勾，不调 LLM
    assert res.citekey in {t.citekey for t in ctx.state.triage_list()}


def test_doi_mismatch_use_candidate_drops_doi(ctx: ServiceContext, tmp_path: Path) -> None:
    item = mismatch_item(ctx, tmp_path)
    res = decide(ctx, item, action="ingest", use="candidate")
    p = note_of(ctx, res.citekey or "").paper
    assert p.title == FILE_TITLE and p.doi is None
    assert any("不使用文件里的 DOI" in w for w in res.warnings)


def test_doi_mismatch_with_notes_calls_p12_once(ctx: ServiceContext, tmp_path: Path) -> None:
    item = mismatch_item(ctx, tmp_path, write_notes=True)
    assert item.payload["write_notes"] is True and llm(ctx).calls == []
    res = decide(ctx, item, action="ingest", use="found")
    assert len(llm(ctx).calls) == 1 and ABSTRACT in llm(ctx).calls[0][1]
    note = note_of(ctx, res.citekey or "")
    assert note.paper.note_basis == "abstract" and note.section("summary") == "虚构总结。"


def test_llm_failure_keeps_review_open_and_creates_nothing(
    ctx: ServiceContext, tmp_path: Path
) -> None:
    item = mismatch_item(ctx, tmp_path, write_notes=True)
    ctx.llm = MetaLLM(fail=PaperNestError(ErrorCode.EXTERNAL_SERVICE, "LLM 超时"))  # type: ignore[assignment]
    before = n_notes(ctx)
    with pytest.raises(PaperNestError):
        decide(ctx, item, action="ingest", use="found")
    assert review.get_item(ctx, item.id).status == "open" and n_notes(ctx) == before


def test_found_doi_already_in_library_is_reported_not_created(
    ctx: ServiceContext, tmp_path: Path
) -> None:
    # Crossref 把文件的 DOI 解析成库里已有的那一篇，标题却对不上
    cr(ctx).works[D1] = wk("10.1000/fix.0001", OTHER_TITLE)
    src = bibfile(tmp_path, entry("a", FILE_TITLE, doi=D1))
    plan = plan_ingest_meta(ctx, src)
    rep = MetaIngestReport.model_validate(apply_ingest_meta(ctx, plan.plan_id).result)
    item = ctx.state.review_get(rep.reviews[0].item_id)
    assert item is not None
    before = n_notes(ctx)
    res = decide(ctx, item, action="ingest", use="found")
    assert res.citekey == "2023-JACS-Nickel-Catalyst-Selective"
    assert any("已在库中" in w for w in res.warnings) and n_notes(ctx) == before
    assert res.item.status == "resolved"


# ---- suspect_duplicate ----


def test_suspect_ingest_creates_entry_without_rechecking(ctx: ServiceContext) -> None:
    item = suspect_item(ctx)
    res = decide(ctx, item, action="ingest")
    assert res.citekey and res.citekey != "2022-Nature-Hybrid-Membrane-Design"
    assert note_of(ctx, res.citekey).paper.doi == D1
    assert len(ctx.index.find_by_doi(D1)) == 1


def test_suspect_ingest_with_notes_and_use_is_ignored_with_warning(ctx: ServiceContext) -> None:
    ctx.crossref = FakeCrossref()  # type: ignore[assignment]
    item = suspect_item(ctx, write_notes=True)
    res = decide(ctx, item, action="ingest", use="found")
    assert any("use" in w and "忽略" in w for w in res.warnings)
    assert len(llm(ctx).calls) == 1  # 只在裁决时调一次


def test_suspect_skip(ctx: ServiceContext) -> None:
    item = suspect_item(ctx)
    before = n_notes(ctx)
    res = decide(ctx, item, action="skip")
    assert res.item.status == "resolved" and n_notes(ctx) == before
    assert ctx.index.find_by_doi(D1) == []


def test_list_items_by_kind(ctx: ServiceContext, tmp_path: Path) -> None:
    item = mismatch_item(ctx, tmp_path)
    assert [i.id for i in review.list_items(ctx, kind="meta_check")] == [item.id]


# ---- 预览 ----


def test_preview_meta_check(ctx: ServiceContext, tmp_path: Path) -> None:
    item = mismatch_item(ctx, tmp_path, write_notes=True)
    before = n_notes(ctx)
    p = preview_resolve(ctx, item.id, {"action": "ingest", "use": "found"})
    assert p.valid and p.will_ingest and "按查到的题录建条目" in p.description
    assert "调用一次 LLM" in p.description
    p2 = preview_resolve(ctx, item.id, {"action": "ingest", "use": "candidate"})
    assert "去掉文件里的 DOI" in p2.description
    s = preview_resolve(ctx, item.id, {"action": "skip"})
    assert s.valid and not s.will_ingest and "不建条目" in s.description
    with pytest.raises(PaperNestError) as ei:
        preview_resolve(ctx, item.id, {"action": "ingest"})
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError):
        preview_resolve(ctx, item.id, {"action": "exclude"})
    assert n_notes(ctx) == before and llm(ctx).calls == []
    assert review.get_item(ctx, item.id).status == "open"


def test_preview_suspect_and_fulltext_rewrite(ctx: ServiceContext) -> None:
    item = suspect_item(ctx)
    p = preview_resolve(ctx, item.id, {"action": "ingest"})
    assert p.valid and p.will_ingest and "仍然入库" in p.description
    assert "LLM" not in p.description
    ft = ctx.state.review_add("fulltext_rewrite", {"citekey": "x"})
    with pytest.raises(PaperNestError) as ei:
        preview_resolve(ctx, ft.id, {"action": "keep"})
    assert ei.value.code == ErrorCode.NOT_SUPPORTED
