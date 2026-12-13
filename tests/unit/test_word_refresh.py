"""services/word/refresh（规格 10 第 5.3、2.5 节）：纯算法用字典替身；性质用 FakeWord + 样例库。"""

from __future__ import annotations

from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.note_io import read_note
from papernest.services.context import ServiceContext
from papernest.services.word import (
    REVISION_WARNING,
    refresh_document,
    set_style,
)
from papernest.services.word.port import CITE_PREFIX
from papernest.services.word.refresh import (
    OTHER_STORY_WARNING,
    LibItem,
    LibraryView,
    compute_refresh,
)
from papernest.services.word.render import runs_text
from papernest.services.word.store import CiteEntry, DocStore, ItemSnapshot, parse
from tests.fakes.word import Bib, Ctl, FakeDoc, FakeWord, cite
from tests.helpers.word_fixture import load_csl_items

ITEMS = load_csl_items()
K1, K2, K3 = list(ITEMS)[:3]
ID1, ID2, ID3 = "111111111111", "222222222222", "333333333333"


def view(
    keys: list[str] | None = None,
    state: dict[str, list[str]] | None = None,
    doi_map: dict[str, list[str]] | None = None,
) -> LibraryView:
    have = set(ITEMS if keys is None else keys)
    return LibraryView(
        get_item=lambda k: LibItem(ITEMS[k], ITEMS[k].get("DOI")) if k in have else None,
        find_by_doi=lambda d: (doi_map or {}).get(d, []),
        word_cite=lambda c: (state or {}).get(c),
    )


def plan_for(doc: FakeDoc, store: DocStore, lib: LibraryView, **kw: object):  # type: ignore[no-untyped-def]
    return compute_refresh(
        doc.controls(),
        doc.paragraphs(),
        store,
        lib,
        style="ieee",
        **kw,  # type: ignore[arg-type]
    )


# ---- 第 2.5 节：解析顺序 ----


def test_resolve_from_store() -> None:
    doc = FakeDoc(paragraphs=[["甲", cite(ID1), "乙"]])
    store = DocStore(cites=[CiteEntry(ID1, (K1,))])
    plan = plan_for(doc, store, view())
    assert [runs_text(r) for _, r in plan.run_updates] == ["[1]"]
    assert plan.result.citations == 1 and plan.result.references == 1
    assert plan.store.cites == [CiteEntry(ID1, (K1,))]
    assert K1 in plan.store.items and plan.create_bib


def test_resolve_from_state_backfills_store() -> None:
    doc = FakeDoc(paragraphs=[[cite(ID1)]])
    plan = plan_for(doc, DocStore(), view(state={ID1: [K1, K2]}))
    assert plan.store.cites == [CiteEntry(ID1, (K1, K2))]
    assert set(plan.store.items) == {K1, K2}
    assert [runs_text(r) for _, r in plan.run_updates] == ["[1], [2]"]


def test_doi_repair_renames_and_issues_new_cite_id() -> None:
    old = "2020-Old-Key-Renamed"
    doi = ITEMS[K1]["DOI"]
    doc = FakeDoc(paragraphs=[[cite(ID1)]])
    store = DocStore(
        cites=[CiteEntry(ID1, (old,))], items={old: ItemSnapshot(doi, {"id": old, "title": "x"})}
    )
    ids = iter(["abcabcabcabc"])
    plan = plan_for(
        doc,
        store,
        view(doi_map={doi: [K1]}),
        make_cite_id=lambda: next(ids),
    )
    assert plan.result.repaired == [(old, K1)]
    assert plan.new_word_cites == [("abcabcabcabc", [K1])]
    handle = doc.controls()[0].handle
    assert plan.tag_updates == [(handle, CITE_PREFIX + "abcabcabcabc")]
    assert plan.store.cites == [CiteEntry("abcabcabcabc", (K1,))]
    assert old not in plan.store.items and K1 in plan.store.items
    assert plan.result.changed == 2  # 引用控件 + 新建的表


def test_doi_not_unique_falls_back_to_snapshot() -> None:
    old = "2020-Old-Key-Renamed"
    doi = ITEMS[K1]["DOI"]
    doc = FakeDoc(paragraphs=[[cite(ID1)]])
    snap = {**ITEMS[K1], "id": old}
    store = DocStore(cites=[CiteEntry(ID1, (old,))], items={old: ItemSnapshot(doi, snap)})
    plan = plan_for(doc, store, view(doi_map={doi: [K1, K2]}))
    assert plan.result.repaired == [] and plan.result.from_snapshot == [old]
    assert plan.new_word_cites == [] and old in plan.store.items


def test_snapshot_used_when_library_lacks_item() -> None:
    doc = FakeDoc(paragraphs=[[cite(ID1)]])
    store = DocStore(cites=[CiteEntry(ID1, (K1,))], items={K1: ItemSnapshot(None, ITEMS[K1])})
    plan = plan_for(doc, store, view(keys=[]))
    assert plan.result.from_snapshot == [K1] and plan.result.missing == []
    assert "Berg" in runs_text(plan.bib_entries[0])


def test_placeholder_when_no_snapshot_and_not_written_to_store() -> None:
    doc = FakeDoc(paragraphs=[[cite(ID1)]])
    store = DocStore(cites=[CiteEntry(ID1, ("2099-Gone-Key",))])
    plan = plan_for(doc, store, view(keys=[]))
    assert plan.result.missing == ["2099-Gone-Key"]
    assert "2099-Gone-Key" in runs_text(plan.bib_entries[0])
    assert plan.store.items == {}  # 占位不冒充快照
    assert plan.store.cites == [CiteEntry(ID1, ("2099-Gone-Key",))]


def test_unknown_cite_untouched_unnumbered_unstored() -> None:
    doc = FakeDoc(
        paragraphs=[
            [
                "这是一段很长很长的文字用来检验段落开头只取三十个字符的规则是否成立啊啊啊啊啊",
                cite(ID2, "[9]"),
            ],
            [cite(ID1)],
        ]
    )
    store = DocStore(cites=[CiteEntry(ID1, (K1,))])
    plan = plan_for(doc, store, view())
    assert [u.cite_id for u in plan.result.unknown] == [ID2]
    u = plan.result.unknown[0]
    assert u.text == "[9]" and len(u.paragraph) == 30 and u.paragraph.startswith("这是一段很长")
    assert [runs_text(r) for _, r in plan.run_updates] == ["[1]"]  # 未识别的不占编号
    assert [c.id for c in plan.store.cites] == [ID1]
    assert all(h != doc.controls()[0].handle for h, _ in plan.run_updates)


def test_footnote_controls_untouched_with_warning() -> None:
    doc = FakeDoc(
        paragraphs=[[cite(ID1)]],
        footnotes=[Ctl(CITE_PREFIX + ID2, "[7]")],
    )
    store = DocStore(
        cites=[CiteEntry(ID1, (K1,)), CiteEntry(ID2, (K2,))],
        items={K2: ItemSnapshot(None, ITEMS[K2])},
    )
    plan = plan_for(doc, store, view())
    foot = [c for c in doc.controls() if c.story == "other"][0]
    assert all(h != foot.handle for h, _ in plan.run_updates)
    assert plan.result.warnings == [OTHER_STORY_WARNING]
    assert plan.result.citations == 1 and plan.result.references == 1
    assert [c.id for c in plan.store.cites] == [ID1, ID2]  # 脚注引用的登记保留


# ---- 参考文献表 ----


def test_multiple_bibliographies_warn_and_only_first_rewritten() -> None:
    doc = FakeDoc(paragraphs=[[cite(ID1)], Bib(["旧一"], "b1"), Bib(["旧二"], "b2")])
    plan = plan_for(doc, DocStore(cites=[CiteEntry(ID1, (K1,))]), view())
    assert plan.bib_handle == "b1" and not plan.create_bib
    assert any("2 个参考文献表" in w for w in plan.result.warnings)


def test_no_cites_clears_bibliography_but_keeps_control() -> None:
    doc = FakeDoc(paragraphs=["正文", Bib(["旧条目"], "b1")])
    plan = plan_for(doc, DocStore(), view())
    assert plan.bib_handle == "b1" and plan.bib_entries == [] and plan.bib_changed
    assert not plan.create_bib


# ---- 通过服务：性质 ----


@pytest.fixture
def env(small_lib_path: Path):  # type: ignore[no-untyped-def]
    ctx = ServiceContext.open(small_lib_path)
    word = FakeWord()
    ctx.word = lambda: word
    yield ctx, word
    ctx.close()


def _keys(ctx: ServiceContext, n: int) -> list[str]:
    return sorted(ctx.library.list_citekeys())[:n]


def _title(ctx: ServiceContext, key: str) -> str:
    return read_note(ctx.library.note_path(key), ctx.library.config.note.sections).paper.title


def _register(ctx: ServiceContext, keys: list[str]) -> list[str]:
    ids = [f"{i:012x}" for i in range(1, len(keys) + 1)]
    for cid, k in zip(ids, keys, strict=True):
        ctx.state.add_word_cite(cid, [k])
    return ids


def _numbers(doc: FakeDoc) -> list[str]:
    return [runs_text(doc.control_runs(c.handle)) for c in doc.cite_controls()]


def test_word_renumber_swap_no_clobber(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    keys = _keys(ctx, 7)
    ids = _register(ctx, keys)
    doc = word.add(FakeDoc("a.docx", [[f"第{i}段", cite(cid)] for i, cid in enumerate(ids)]))
    refresh_document(ctx, None)
    assert _numbers(doc) == [str(i) for i in range(1, 8)]
    # 第 1 处与第 7 处对调位置
    c = doc.cite_controls()
    c[0].tag, c[6].tag = c[6].tag, c[0].tag
    r = refresh_document(ctx, None)
    assert _numbers(doc) == [str(i) for i in range(1, 8)]
    assert r.references == 7
    # 每个控件的编号与表里同序号条目对应同一篇
    bib = [runs_text(e) for e in doc.bib_entries()]
    for ctl in doc.cite_controls():
        key = keys[ids.index(ctl.tag[len(CITE_PREFIX) :])]
        n = int(runs_text(ctl.runs))
        assert _title(ctx, key).lower() in bib[n - 1].lower()
    assert _title(ctx, keys[6]).lower() in bib[0].lower()


def test_word_rebuild_ignores_non_citation_brackets(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    ids = _register(ctx, _keys(ctx, 2))
    doc = word.add(
        FakeDoc(
            "a.docx",
            [
                ["如 [1] 所示，化学式 [Fe(CN)6]3− 与 [2,3]"],
                ["正文", cite(ids[0]), "，再来", cite(ids[1])],
            ],
        )
    )
    before = [doc.para_text(0)]
    refresh_document(ctx, None)
    assert [doc.para_text(0)] == before == ["如 [1] 所示，化学式 [Fe(CN)6]3− 与 [2,3]"]
    assert doc.para_text(1).startswith("正文1")


def test_delete_cite_renumbers_and_drops_uncited(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    keys = _keys(ctx, 3)
    ids = _register(ctx, keys)
    doc = word.add(FakeDoc("a.docx", [[cite(i)] for i in ids]))
    refresh_document(ctx, None)
    mid = doc.control_by_id(ids[0])
    doc.delete_control(mid.handle, keep_text=False)
    r = refresh_document(ctx, None)
    assert r.references == 2 and _numbers(doc) == ["1", "2"]
    assert keys[0] not in {k for c in parse(doc.parts[0]).cites for k in c.keys}
    assert _title(ctx, keys[0]).lower() not in " ".join(  # type: ignore[union-attr]
        runs_text(e).lower() for e in doc.bib_entries()
    )


def test_same_item_in_many_places_same_number(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    k1, k2 = _keys(ctx, 2)
    ctx.state.add_word_cite("a" * 12, [k1])
    ctx.state.add_word_cite("b" * 12, [k2])
    ctx.state.add_word_cite("c" * 12, [k1])
    doc = word.add(FakeDoc("a.docx", [[cite("a" * 12)], [cite("b" * 12)], [cite("c" * 12)]]))
    r = refresh_document(ctx, None)
    assert _numbers(doc) == ["1", "2", "1"] and r.references == 2


def test_refresh_is_idempotent(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    ids = _register(ctx, _keys(ctx, 3))
    doc = word.add(FakeDoc("a.docx", [["x", cite(i)] for i in ids]))
    first = refresh_document(ctx, None)
    assert first.changed == 4  # 3 个引用 + 新建的表
    parts, calls = list(doc.parts), len(doc.calls)
    second = refresh_document(ctx, None)
    assert second.changed == 0
    assert doc.parts == parts and len(doc.calls) == calls
    assert not doc.writes_outside_undo


def test_refresh_creates_bibliography_at_end_with_heading(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    ids = _register(ctx, _keys(ctx, 2))
    doc = word.add(FakeDoc("a.docx", [[cite(ids[0])], ["后记"]]))
    refresh_document(ctx, None)
    assert doc.block_kinds() == ["正文", "正文", "标题 1", "BIB"]
    assert doc.paragraph_style(len(doc.paragraphs()) - 1) == "书目"
    assert doc.para_text(2) == "References"
    assert len(doc.read_store()) == 1


def test_refresh_without_cites_does_not_touch_document(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    doc = word.add(FakeDoc("a.docx", ["只有正文"]))
    r = refresh_document(ctx, None)
    assert r.changed == 0 and r.citations == 0 and doc.calls == [] and doc.parts == []
    assert doc.undo_records == ["PaperNest：刷新引用"]


def test_refresh_warns_when_tracking_revisions(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    doc = word.add(FakeDoc("a.docx", ["正文"]))
    doc.track_revisions = True
    assert REVISION_WARNING in refresh_document(ctx, None).warnings


def test_refresh_protected_and_readonly(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    doc = word.add(FakeDoc("a.docx", ["正文"]))
    doc.info.read_only = True
    with pytest.raises(PaperNestError) as e:
        refresh_document(ctx, None)
    assert e.value.code == ErrorCode.WORD_UNAVAILABLE and e.value.details["reason"] == "protected"
    doc.info.read_only, doc.info.protected = False, True
    with pytest.raises(PaperNestError) as e2:
        refresh_document(ctx, None)
    assert e2.value.details["reason"] == "protected"


def test_set_style_rewrites_runs_and_stores_style(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    ids = _register(ctx, _keys(ctx, 2))
    doc = word.add(FakeDoc("a.docx", [[cite(i)] for i in ids]))
    refresh_document(ctx, None)
    assert parse(doc.parts[0]).style == "american-chemical-society"
    r = set_style(ctx, None, "ieee")
    assert r.style == "ieee" and _numbers(doc) == ["[1]", "[2]"] and r.changed == 3
    assert parse(doc.parts[0]).style == "ieee"
    assert doc.undo_records[-1] == "PaperNest：换样式"
    with pytest.raises(PaperNestError) as e:
        set_style(ctx, None, "no-such-style")
    assert e.value.code == ErrorCode.INVALID_ARGUMENT and "ieee" in e.value.details["available"]


def test_leading_space_for_inline_citations() -> None:
    # 阶段 10b 验收：APA 引用紧贴前词 "limited(Tilton, 2025)"
    from papernest.services.word.refresh import with_leading_space
    from papernest.services.word.render import Run

    par = [Run("(Tilton, 2025)")]
    assert runs_text(with_leading_space(par, "d")) == " (Tilton, 2025)"
    assert runs_text(with_leading_space(par, " ")) == "(Tilton, 2025)"
    assert runs_text(with_leading_space(par, "")) == "(Tilton, 2025)"  # 段首
    assert runs_text(with_leading_space(par, "甲")) == "(Tilton, 2025)"  # 中文后不加
    assert runs_text(with_leading_space(par, "（")) == "(Tilton, 2025)"
    sup = [Run("1", superscript=True)]
    assert with_leading_space(sup, "d") == sup  # 上标紧贴
    assert runs_text(with_leading_space([Run(" [1]")], "d")) == " [1]"  # 不重复加


def test_refresh_adds_space_before_bracket_after_latin_word() -> None:
    doc = FakeDoc(paragraphs=[["limited", cite(ID1), "."]])
    store = DocStore(cites=[CiteEntry(ID1, (K1,))])
    plan = plan_for(doc, store, view())
    assert [runs_text(r) for _, r in plan.run_updates] == [" [1]"]
