"""审核 fulltext_rewrite 的裁决与 duplicate 的 attach 决定（规格 10e 第 6.1、6.4 节）。全部替身。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.note_io import dump_note, read_note
from papernest.core.state import ReviewItem
from papernest.services import attach, review
from papernest.services.context import ServiceContext
from papernest.services.review_preview import preview_resolve
from tests.helpers.ingest_fixture import FIXTURE_DIR, FixtureLLM, make_ctx
from tests.helpers.minipdf import write_pdf
from tests.unit.test_attach import (
    CK,
    DOI,
    PAGE1,
    PAGE2,
    _drop_main,
    _edit_note,
    _inbox_pdf,
    _ingest,
)
from tests.unit.test_regenerate import RUTH, RecLLM, good


def decide(ctx: ServiceContext, item: ReviewItem, **decision: Any) -> review.ResolveResult:
    return review.resolve(ctx, item.id, decision, "user:gui")


@pytest.fixture
def ctx(small_lib_path: Path) -> ServiceContext:
    return make_ctx(small_lib_path, llm=FixtureLLM({}))


# ---- fulltext_rewrite ----


def rewrite_item(ctx: ServiceContext, ck: str = RUTH) -> ReviewItem:
    return ctx.state.review_add(
        "fulltext_rewrite",
        {"citekey": ck, "pdf_name": "x.pdf", "note_basis": "abstract", "pages": 2, "char_count": 9},
    )


def test_actions_and_models(ctx: ServiceContext) -> None:
    item = rewrite_item(ctx)
    assert review.parse_decision(item, {"action": "rewrite"}).model_dump() == {"action": "rewrite"}
    for bad in ({"action": "ingest"}, {"action": "rewrite", "force": True}, {"action": "attach"}):
        with pytest.raises(PaperNestError) as ei:
            review.parse_decision(item, bad)
        assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert not hasattr(review, "NOT_YET_RESOLVABLE")


def test_rewrite_submits_regenerate_job_and_resolves(ctx: ServiceContext) -> None:
    ctx.llm = RecLLM([good()])  # type: ignore[assignment]
    ctx.library.atomic_write(ctx.library.text_path(RUTH), "FULL TEXT")
    # 已精读的条目 + 输入没变：include_read 与 force 才会真的重写
    _edit_note(ctx, RUTH, note_basis="abstract", status="read")
    item = rewrite_item(ctx)
    res = decide(ctx, item, action="rewrite")

    assert res.job_id and res.citekey == RUTH and res.item.status == "resolved"
    job = ctx.state.job_get(res.job_id)
    assert job is not None and job.kind == "regenerate" and job.status == "succeeded"
    assert job.params["force"] is True and job.params["include_read"] is True
    assert job.params["selection"]["citekeys"] == [RUTH]
    assert job.result is not None and job.result["regenerated"] == [RUTH]
    note = read_note(ctx.library.note_path(RUTH), ctx.library.config.note.sections)
    assert note.paper.note_basis is None  # 按全文写成功，标记删掉


def test_rewrite_job_failure_does_not_roll_back_review(ctx: ServiceContext) -> None:
    ctx.llm = None
    ctx.library.atomic_write(ctx.library.text_path(RUTH), "FULL TEXT")
    item = rewrite_item(ctx)
    res = decide(ctx, item, action="rewrite")
    job = ctx.state.job_get(res.job_id or "")
    assert job is not None and job.status == "failed"
    assert ctx.state.review_get(item.id).status == "resolved"  # type: ignore[union-attr]


def test_rewrite_unknown_citekey(ctx: ServiceContext) -> None:
    item = rewrite_item(ctx, "9999-Nope-None")
    with pytest.raises(PaperNestError) as ei:
        decide(ctx, item, action="rewrite")
    assert ei.value.code == ErrorCode.CITEKEY_NOT_FOUND
    assert ctx.state.review_get(item.id).status == "open"  # type: ignore[union-attr]


@pytest.mark.parametrize(("action", "status"), [("keep", "resolved"), ("skip", "dismissed")])
def test_keep_and_dismiss_leave_note_alone(ctx: ServiceContext, action: str, status: str) -> None:
    before = ctx.library.note_path(RUTH).read_bytes()
    item = rewrite_item(ctx)
    res = decide(ctx, item, action=action)
    assert res.job_id is None and res.item.status == status
    assert ctx.library.note_path(RUTH).read_bytes() == before
    assert not ctx.state.job_list()


def test_closed_item_cannot_be_decided_again(ctx: ServiceContext) -> None:
    item = rewrite_item(ctx)
    decide(ctx, item, action="keep")
    with pytest.raises(PaperNestError) as ei:
        decide(ctx, item, action="rewrite")
    assert ei.value.code == ErrorCode.REVIEW_CLOSED


def test_preview_describes_rewrite_and_keep(ctx: ServiceContext) -> None:
    item = rewrite_item(ctx)
    p = preview_resolve(ctx, item.id, {"action": "rewrite"})
    assert p.valid and p.action == "rewrite" and "重生成" in p.description
    k = preview_resolve(ctx, item.id, {"action": "keep"})
    assert "笔记不动" in k.description
    assert ctx.state.review_get(item.id).status == "open"  # type: ignore[union-attr]
    assert not ctx.state.job_list()


# ---- duplicate 的 attach ----


def ambiguous_duplicate(ctx: ServiceContext) -> tuple[ReviewItem, str, Path]:
    """同 DOI 两篇都没有主文件：自动挂回不做，开 duplicate 审核（layer=doi，crossref 为空）。"""
    _drop_main(ctx)
    lib = ctx.library
    twin = "2023-JACS-Nickel-Catalyst-Selective-2"
    note = read_note(lib.note_path(CK), lib.config.note.sections)
    lib.atomic_write(
        lib.note_path(twin),
        dump_note(
            note.model_copy(update={"paper": note.paper.model_copy(update={"citekey": twin})})
        ),
    )
    ctx.index.sync()
    resp = json.loads((FIXTURE_DIR / "llm" / "c01.json").read_text(encoding="utf-8"))
    resp["doi"] = DOI
    ctx.llm = FixtureLLM({"amb": resp})  # type: ignore[assignment]
    src = _inbox_pdf(ctx, "nickel.pdf", [PAGE1 + "\n[fx:amb]", PAGE2])
    _ingest(ctx, src.parent)
    [item] = [i for i in ctx.state.review_list(status="open") if i.kind == "duplicate"]
    assert item.payload["layer"] == "doi" and item.payload["crossref"] == {}
    return item, str(item.payload["match"]), src


def test_duplicate_attach_moves_pdf_to_match(ctx: ServiceContext) -> None:
    item, match, src = ambiguous_duplicate(ctx)
    assert "attach" in review.ACTIONS["duplicate"]
    pdf_bytes = src.read_bytes()
    prev = preview_resolve(ctx, item.id, {"action": "attach"})
    assert prev.valid and prev.will_ingest and match in ctx.library.note_path(match).name
    assert ctx.library.main_file(match) is None  # 预览不动库

    res = decide(ctx, item, action="attach")
    assert res.citekey == match and res.ledger_outcome == "attached"
    assert res.item.status == "resolved"
    main = ctx.library.main_file(match)
    assert main is not None and main.read_bytes() == pdf_bytes
    assert not src.exists()  # 源在 inbox 内：移动
    assert "toward selective" in ctx.library.text_path(match).read_text(encoding="utf-8")
    assert ctx.state.ledger_get(item.payload["source"]["sha256"]).outcome == "attached"  # type: ignore[union-attr]
    assert not [i for i in ctx.state.review_list(status="open") if i.kind == "fulltext_rewrite"]


def test_duplicate_attach_opens_fulltext_rewrite_for_abstract_note(ctx: ServiceContext) -> None:
    item, match, _ = ambiguous_duplicate(ctx)
    _edit_note(ctx, match, note_basis="metadata")
    res = decide(ctx, item, action="attach")
    [rw] = [i for i in ctx.state.review_list(status="open") if i.kind == "fulltext_rewrite"]
    assert rw.payload["citekey"] == match and rw.payload["note_basis"] == "metadata"
    assert any(rw.id in w for w in res.warnings)


def test_duplicate_attach_rejected_when_match_has_main(ctx: ServiceContext, tmp_path: Path) -> None:
    item, match, src = ambiguous_duplicate(ctx)
    other = write_pdf(tmp_path / "o.pdf", [PAGE1, PAGE2])
    attach.apply_attach_pdf(ctx, attach.plan_attach_pdf(ctx, match, other))
    for call in (
        lambda: decide(ctx, item, action="attach"),
        lambda: preview_resolve(ctx, item.id, {"action": "attach"}),
    ):
        with pytest.raises(PaperNestError) as ei:
            call()
        assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert src.exists() and ctx.state.review_get(item.id).status == "open"  # type: ignore[union-attr]


def test_duplicate_attach_rejected_for_webpage_match(ctx: ServiceContext) -> None:
    item, match, _ = ambiguous_duplicate(ctx)
    _edit_note(ctx, match, entry_type="webpage")
    with pytest.raises(PaperNestError) as ei:
        decide(ctx, item, action="attach")
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT and "网页" in ei.value.message


def test_attach_not_offered_for_other_kinds(ctx: ServiceContext) -> None:
    item = ctx.state.review_add(
        "needs_ocr", {"source": {"path": "x", "sha256": "s", "original_name": "x"}}
    )
    with pytest.raises(PaperNestError) as ei:
        review.parse_decision(item, {"action": "attach"})
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
