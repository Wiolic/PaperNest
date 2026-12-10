"""单篇编辑：打星、改标签、研究笔记（10c 第 2.1 节）。样例来自 library_small 的副本。"""

from __future__ import annotations

from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.index import SearchQuery
from papernest.core.note_io import (
    RESEARCH_NOTE_HEADING,
    dump_note,
    parse_note,
    read_note,
    research_note_text,
)
from papernest.services.context import ServiceContext
from papernest.services.paper_edit import UNSET, PaperEdit, apply_edit_paper, plan_edit_paper

CK = "2021-JACS-Ruthenium-Acid-Stability"
OTHER = "2023-JACS-Nickel-Catalyst-Selective"


@pytest.fixture
def ctx(small_lib_path: Path) -> ServiceContext:
    c = ServiceContext.open(small_lib_path)
    c.index.sync()
    return c


def note_of(ctx: ServiceContext, ck: str = CK):  # noqa: ANN201
    return read_note(ctx.library.note_path(ck), ctx.library.config.note.sections)


def test_rating_roundtrip_and_clear(ctx: ServiceContext) -> None:
    res = apply_edit_paper(ctx, CK, PaperEdit(rating=4))
    assert res.changed == ["rating"]
    assert note_of(ctx).paper.rating == 4
    row = ctx.index.get(CK)
    assert row is not None and row.rating == 4  # 索引行与文件一致
    apply_edit_paper(ctx, CK, PaperEdit(rating=0))
    assert note_of(ctx).paper.rating is None
    row = ctx.index.get(CK)
    assert row is not None and row.rating is None
    apply_edit_paper(ctx, CK, PaperEdit(rating=3))
    apply_edit_paper(ctx, CK, PaperEdit(rating=None))
    assert note_of(ctx).paper.rating is None


@pytest.mark.parametrize("bad", [6, -1])
def test_rating_out_of_range_rejected(ctx: ServiceContext, bad: int) -> None:
    before = ctx.library.note_path(CK).read_bytes()
    with pytest.raises(PaperNestError) as e:
        apply_edit_paper(ctx, CK, PaperEdit(rating=bad))
    assert e.value.code == ErrorCode.INVALID_ARGUMENT
    assert ctx.library.note_path(CK).read_bytes() == before


def test_unknown_citekey(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as e:
        plan_edit_paper(ctx, "2000-X-Nope", PaperEdit(rating=1))
    assert e.value.code == ErrorCode.CITEKEY_NOT_FOUND


def test_plan_does_not_write(ctx: ServiceContext) -> None:
    before = ctx.library.note_path(CK).read_bytes()
    plan = plan_edit_paper(
        ctx, CK, PaperEdit(rating=5, tags=["电催化", "全新标签"], research_note="想法")
    )
    assert plan.changed == ["rating", "tags", "research_note"]
    assert plan.new_tags == ["全新标签"]
    assert plan.rating_before == note_of(ctx).paper.rating and plan.rating_after == 5
    assert ctx.library.note_path(CK).read_bytes() == before
    assert "全新标签" not in (ctx.library.root / "vocab" / "tags.yaml").read_text(encoding="utf-8")


def test_unchanged_edit_is_noop(ctx: ServiceContext) -> None:
    before = ctx.library.note_path(CK).read_bytes()
    res = apply_edit_paper(ctx, CK, PaperEdit())
    assert res.changed == []
    same = PaperEdit(tags=list(note_of(ctx).paper.tags))
    assert apply_edit_paper(ctx, CK, same).changed == []
    assert ctx.library.note_path(CK).read_bytes() == before


def test_tags_replace_dedupe_and_new_tag_goes_to_vocab_unreviewed(ctx: ServiceContext) -> None:
    res = apply_edit_paper(
        ctx, CK, PaperEdit(tags=["electrocatalysis", "全新标签", "电催化", "全新标签"])
    )
    assert res.changed == ["tags"] and res.new_tags == ["全新标签"]
    # 别名归一到规范名，保序去重
    assert note_of(ctx).paper.tags == ["电催化", "全新标签"]
    entry = ctx.vocab.tag_entry("全新标签")
    assert entry is not None and entry.unreviewed
    reloaded = ServiceContext.open(ctx.library.root)
    entry2 = reloaded.vocab.tag_entry("全新标签")
    assert entry2 is not None and entry2.unreviewed  # 已写进 vocab/tags.yaml
    row = ctx.index.get(CK)
    assert row is not None and row.tags == ["电催化", "全新标签"]
    apply_edit_paper(ctx, CK, PaperEdit(tags=[]))  # 允许没有标签
    assert note_of(ctx).paper.tags == []


def test_research_note_write_search_and_clear(ctx: ServiceContext) -> None:
    text = "第一段想法。\n\n- 要点 A\n- 要点 B"
    res = apply_edit_paper(ctx, CK, PaperEdit(research_note=text))
    assert res.changed == ["research_note"]
    note = note_of(ctx)
    assert research_note_text(note) == text
    last = note.sections[-1]
    assert last.heading == RESEARCH_NOTE_HEADING and last.id is None  # 放在正文最后
    row = ctx.index.get(CK)
    assert row is not None and row.has_research_note
    assert CK in ctx.state.research_meta()
    hits = ctx.index.search(SearchQuery(text="要点"))
    assert CK in [r.citekey for r in hits.items]  # 研究笔记并入全文检索
    only = ctx.index.search(SearchQuery(has_research_note=True))
    assert [r.citekey for r in only.items] == [CK]

    apply_edit_paper(ctx, CK, PaperEdit(research_note=""))
    assert research_note_text(note_of(ctx)) == ""
    assert all(s.heading != RESEARCH_NOTE_HEADING for s in note_of(ctx).sections)
    row = ctx.index.get(CK)
    assert row is not None and not row.has_research_note
    assert CK not in ctx.state.research_meta()


def test_research_note_is_last_even_with_other_user_sections(ctx: ServiceContext) -> None:
    p = ctx.library.note_path(CK)
    p.write_bytes(p.read_bytes() + "\n## 我的补充\n手写内容\n".encode())
    apply_edit_paper(ctx, CK, PaperEdit(research_note="笔记"))
    heads = [s.heading for s in note_of(ctx).sections]
    assert heads[-2:] == ["我的补充", RESEARCH_NOTE_HEADING]
    apply_edit_paper(ctx, CK, PaperEdit(research_note="笔记二"))
    assert [s.heading for s in note_of(ctx).sections].count(RESEARCH_NOTE_HEADING) == 1


def test_research_note_h2_lines_are_demoted_so_roundtrip_is_stable(ctx: ServiceContext) -> None:
    text = "前言\n## 我加的小标题\n正文\n```\n## 代码里的不改\n```"
    res = apply_edit_paper(ctx, CK, PaperEdit(research_note=text))
    assert res.warnings  # 告知用户降级了标题
    got = research_note_text(note_of(ctx))
    assert "### 我加的小标题" in got and "\n## 代码里的不改\n" in got
    assert [s.heading for s in note_of(ctx).sections].count("我加的小标题") == 0
    # 再写一次同样内容：已是降级后的文本，不再变化
    again = apply_edit_paper(ctx, CK, PaperEdit(research_note=got))
    assert again.changed == []


def test_note_io_roundtrip_keeps_research_note_bytes(ctx: ServiceContext) -> None:
    apply_edit_paper(ctx, CK, PaperEdit(research_note="想法一\n\n想法二"))
    text = ctx.library.note_path(CK).read_bytes().decode("utf-8")
    cfg = ctx.library.config.note.sections
    assert dump_note(parse_note(text, cfg)) == text


def test_only_given_fields_change(ctx: ServiceContext) -> None:
    apply_edit_paper(ctx, CK, PaperEdit(rating=3, research_note="x"))
    apply_edit_paper(ctx, CK, PaperEdit(tags=["膜"]))
    n = note_of(ctx)
    assert n.paper.rating == 3 and research_note_text(n) == "x" and n.paper.tags == ["膜"]
    assert PaperEdit().rating is UNSET


def test_other_papers_untouched(ctx: ServiceContext) -> None:
    before = ctx.library.note_path(OTHER).read_bytes()
    apply_edit_paper(ctx, CK, PaperEdit(rating=5, research_note="x"))
    assert ctx.library.note_path(OTHER).read_bytes() == before
