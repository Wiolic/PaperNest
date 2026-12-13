"""重生成与 note_basis（规格 10e 第 7.1 节）：来源顺序、P12 路径、删 note_basis、空标签补齐。

LLM 与 PDF 抽取全是替身。条目取 library_small 里的 RUTH，按需改成"只有题录"的样子。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from papernest.core.models import Section
from papernest.core.note_io import abstract_text, dump_note, read_note
from papernest.core.state import task_input_hash
from papernest.prompts import abstract_note as P12
from papernest.prompts import ingest_extract as P01
from papernest.services.context import ServiceContext
from papernest.services.jobs import NullJob
from papernest.services.regenerate import RegenParams, plan_regenerate, run_regenerate
from tests.unit.test_regenerate import (
    RUTH,
    SECTION_IDS,
    RecLLM,
    StubPdf,
    good,
    make,
    note_bytes,
    run,
    sel,
)

ABSTRACT = (
    "This fictional abstract describes a ruthenium oxide catalyst whose acid stability is "
    "measured by in situ Raman spectroscopy over one hundred hours of operation."
)
RESEARCH = "我自己的研究笔记，不能丢。"


def abstract_reply(**over: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "entry_type": "article",
        "condensed_title": "Ruthenium-Acid-Stability",
        "type": "experimental",
        "tags": ["battery", "全新标签"],  # 前者经别名归一为"电池"，后者词表里没有
        "keywords": ["k1", "k2", "k3", "k4", "k5"],
        "methods": "据摘要的方法",
        "characterization": [],
        "system": "RuO2",
        "sections": {"summary": "据摘要写的概述", "relevance": "据摘要判断的关联"},
    }
    d.update(over)
    return d


def as_basis_note(
    ctx: ServiceContext,
    basis: str | None = "metadata",
    *,
    abstract: str | None = ABSTRACT,
    tags: list[str] | None = None,
    drop_files: bool = True,
) -> None:
    """把 RUTH 改成只有题录的条目：note_basis、摘要小节、研究笔记，必要时清空 tags 与文件。"""
    lib = ctx.library
    note = read_note(lib.note_path(RUTH), lib.config.note.sections)
    sections = [s for s in note.sections if s.id or s.heading not in ("摘要", "研究笔记")]
    sections = [Section(id=s.id, heading=s.heading, content="") if s.id else s for s in sections]
    if abstract:
        sections.append(Section(id=None, heading="摘要", content=abstract))
    sections.append(Section(id=None, heading="研究笔记", content=RESEARCH))
    paper = note.paper.model_copy(
        update={"note_basis": basis, "tags": [] if tags is None else tags}
    )
    lib.atomic_write(
        lib.note_path(RUTH),
        dump_note(note.model_copy(update={"paper": paper, "sections": sections})),
    )
    if drop_files:
        main = lib.main_file(RUTH)
        if main is not None:
            main.unlink()
        lib.text_path(RUTH).unlink(missing_ok=True)
    ctx.index.sync()


def reload(ctx: ServiceContext) -> Any:
    return read_note(ctx.library.note_path(RUTH), ctx.library.config.note.sections)


def new_ctx(
    lib: Path, replies: list[Any], pdf: StubPdf | None = None
) -> tuple[ServiceContext, RecLLM]:
    llm = RecLLM(replies)
    return make(lib, llm, pdf), llm


# ---- 来源顺序 ----


def test_source_order_text_then_pdf_then_abstract(small_lib_path: Path) -> None:
    ctx, _ = new_ctx(small_lib_path, [good()], StubPdf({}))
    as_basis_note(ctx, drop_files=False)
    ctx.library.atomic_write(ctx.library.text_path(RUTH), "FULL TEXT")
    [t] = plan_regenerate(ctx, RegenParams(selection=sel(RUTH))).targets
    assert t.text_source == "text"

    ctx.library.text_path(RUTH).unlink()
    assert ctx.library.main_file(RUTH) is not None
    [t] = plan_regenerate(ctx, RegenParams(selection=sel(RUTH))).targets
    assert t.text_source == "pdf"

    ctx.library.main_file(RUTH).unlink()  # type: ignore[union-attr]
    ctx.index.sync()
    plan = plan_regenerate(ctx, RegenParams(selection=sel(RUTH)))
    [t] = plan.targets
    assert t.text_source == "abstract" and plan.llm_calls == 1


def test_no_text_when_nothing_to_read(small_lib_path: Path) -> None:
    ctx, llm = new_ctx(small_lib_path, [good()])
    as_basis_note(ctx, basis=None)  # 全文笔记丢了文件：没有摘要路径
    plan = plan_regenerate(ctx, RegenParams(selection=sel(RUTH)))
    assert not plan.targets and plan.skipped[0].reason == "no_text"

    as_basis_note(ctx, basis="abstract", abstract=None)  # 只有题录但没有摘要小节
    plan = plan_regenerate(ctx, RegenParams(selection=sel(RUTH)))
    assert not plan.targets and plan.skipped[0].reason == "no_text"
    res = run(ctx, selection=sel(RUTH))
    assert not res.regenerated and res.skipped[0].reason == "no_text" and not llm.users


def test_scanned_pdf_falls_back_to_abstract(small_lib_path: Path) -> None:
    ctx, llm = new_ctx(small_lib_path, [abstract_reply()], StubPdf({f"{RUTH}.pdf": ""}))
    as_basis_note(ctx, drop_files=False)
    ctx.library.text_path(RUTH).unlink(missing_ok=True)
    res = run(ctx, selection=sel(RUTH))
    assert res.regenerated == [RUTH] and len(llm.users) == 1
    assert "摘要：" in llm.users[0] and "ruthenium oxide" in llm.users[0]


# ---- P12 路径 ----


def test_abstract_path_writes_note_with_p12(small_lib_path: Path) -> None:
    ctx, llm = new_ctx(small_lib_path, [abstract_reply()])
    as_basis_note(ctx)
    before = reload(ctx)
    res = run(ctx, selection=sel(RUTH))
    assert res.regenerated == [RUTH] and not res.errors and res.llm_calls == 1
    assert llm.tiers == ["summarize"]
    assert "没有全文" in llm.users[0] or "摘要" in llm.users[0]  # 喂的是 P12 的用户消息
    assert "以下是一篇论文的题录信息与摘要" in llm.users[0]

    new = reload(ctx)
    assert new.paper.note_basis == "abstract"  # metadata → abstract
    assert new.paper.tags == ["电池", "全新标签"]  # 空标签补齐，经词表归一
    assert new.paper.keywords == ["k1", "k2", "k3", "k4", "k5"]
    assert new.paper.methods == "据摘要的方法" and new.paper.system == "RuO2"
    by_id = {s.id: s.content for s in new.sections if s.id}
    assert by_id["summary"] == "据摘要写的概述" and by_id["relevance"] == "据摘要判断的关联"
    # P12 没给的小节保持原样（这里原来是空）
    assert by_id["key_results"] == "" and by_id["caveats"] == ""
    assert abstract_text(new) == ABSTRACT
    assert [s.content for s in new.sections if s.heading == "研究笔记"] == [RESEARCH]
    # 保护字段不动
    for f in ("citekey", "title", "authors", "year", "journal", "doi", "status", "added"):
        assert getattr(new.paper, f) == getattr(before.paper, f), f
    # 没有 text/ 被凭空写出
    assert not ctx.library.text_path(RUTH).exists()


def test_abstract_path_keeps_basis_abstract_and_vocab_tag_saved(small_lib_path: Path) -> None:
    ctx, _ = new_ctx(small_lib_path, [abstract_reply()])
    as_basis_note(ctx, basis="abstract")
    run(ctx, selection=sel(RUTH))
    assert reload(ctx).paper.note_basis == "abstract"
    tags_yaml = (ctx.library.root / "vocab" / "tags.yaml").read_text(encoding="utf-8")
    assert "全新标签" in tags_yaml  # 新标签以待确认进词表并落盘
    assert any(t.name == "全新标签" and t.unreviewed for t in ctx.vocab.tags)


def test_abstract_path_uses_p12_version_in_input_hash(small_lib_path: Path) -> None:
    ctx, llm = new_ctx(small_lib_path, [abstract_reply()])
    as_basis_note(ctx)
    paper = reload(ctx).paper
    user = P12.render_user(
        title=paper.title,
        authors=paper.authors,
        year=paper.year,
        journal=paper.journal,
        entry_type=paper.entry_type.value,
        abstract=ABSTRACT,
    )
    model = ctx.library.config.llm.model_summarize
    run(ctx, selection=sel(RUTH))
    assert llm.users == [user]
    assert ctx.state.task_mark_should_skip(
        "regenerate", RUTH, task_input_hash(user, P12.PROMPT_VERSION, model)
    )
    assert not ctx.state.task_mark_should_skip(
        "regenerate", RUTH, task_input_hash(user, P01.PROMPT_VERSION, model)
    )
    # 续跑：同一份输入不再调 LLM；force 才重跑
    plan = plan_regenerate(ctx, RegenParams(selection=sel(RUTH)))
    assert not plan.targets and plan.skipped[0].reason == "up_to_date"


def test_abstract_path_llm_failure_keeps_note(small_lib_path: Path) -> None:
    bad = abstract_reply(sections={"nonsense": "x"})  # 三节之外的 id：校验拒收
    ctx, _ = new_ctx(small_lib_path, [bad])
    as_basis_note(ctx)
    before = note_bytes(ctx, RUTH)
    res = run(ctx, selection=sel(RUTH))
    assert not res.regenerated and len(res.errors) == 1
    assert note_bytes(ctx, RUTH) == before


# ---- P01 路径 ----


def test_fulltext_success_removes_note_basis_and_keeps_abstract(small_lib_path: Path) -> None:
    ctx, llm = new_ctx(small_lib_path, [good()])
    as_basis_note(ctx, basis="abstract", drop_files=False)
    ctx.library.atomic_write(ctx.library.text_path(RUTH), "FULL TEXT")
    res = run(ctx, selection=sel(RUTH))
    assert res.regenerated == [RUTH]
    assert "以下是一篇论文的题录信息与摘要" not in llm.users[0]  # 走的是 P01
    new = reload(ctx)
    assert new.paper.note_basis is None
    assert "note_basis" not in ctx.library.note_path(RUTH).read_text(encoding="utf-8")
    assert abstract_text(new) == ABSTRACT
    assert [s.content for s in new.sections if s.heading == "研究笔记"] == [RESEARCH]
    assert [s.content for s in new.sections if s.id] == [f"新内容-{i}" for i in SECTION_IDS]


def test_fulltext_empty_tags_adopt_llm_tags_normalized(small_lib_path: Path) -> None:
    ctx, _ = new_ctx(small_lib_path, [good(tags=["electrocatalysis", "又一个新标签"])])
    as_basis_note(ctx, drop_files=False)
    ctx.library.atomic_write(ctx.library.text_path(RUTH), "FULL TEXT")
    run(ctx, selection=sel(RUTH))
    assert reload(ctx).paper.tags == ["电催化", "又一个新标签"]


def test_nonempty_tags_are_not_touched(small_lib_path: Path) -> None:
    ctx, _ = new_ctx(small_lib_path, [good()])
    as_basis_note(ctx, tags=["电池"], drop_files=False)
    ctx.library.atomic_write(ctx.library.text_path(RUTH), "FULL TEXT")
    run(ctx, selection=sel(RUTH))
    assert reload(ctx).paper.tags == ["电池"]


def test_run_regenerate_direct_job_handle(small_lib_path: Path) -> None:
    """直接调 run_regenerate（不经 job）：P12 的 system 在用到时才拼，没有 P12 目标就不拼。"""
    ctx, llm = new_ctx(small_lib_path, [good()])
    ctx.library.atomic_write(ctx.library.text_path(RUTH), "FULL TEXT")
    res = run_regenerate(ctx, RegenParams(selection=sel(RUTH), force=True), NullJob())
    assert res.regenerated == [RUTH] and len(llm.users) == 1


@pytest.mark.parametrize("basis", ["abstract", "metadata"])
def test_plan_lists_abstract_target_for_both_bases(small_lib_path: Path, basis: str) -> None:
    ctx, _ = new_ctx(small_lib_path, [abstract_reply()])
    as_basis_note(ctx, basis=basis)
    [t] = plan_regenerate(ctx, RegenParams(selection=sel(RUTH))).targets
    assert t.text_source == "abstract"
