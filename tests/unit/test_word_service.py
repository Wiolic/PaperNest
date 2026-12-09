"""services.word 公开函数（规格 10 第 5 节）：FakeWord 驱动，库用 library_small 的副本。"""

from __future__ import annotations

import shutil
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.context import ServiceContext
from papernest.services.word import _lock as lock_mod
from papernest.services.word import (
    document_status,
    insert_citation,
    list_documents,
    list_word_styles,
    move_bibliography_here,
    refresh_document,
    resolve_document,
)
from papernest.services.word.port import BIB_TAG, CITE_PREFIX
from papernest.services.word.render import BUILTIN_DIR, runs_text
from papernest.services.word.store import parse
from tests.fakes.word import FakeDoc, FakeWord, cite

HEX12 = set("0123456789abcdef")


@pytest.fixture
def env(small_lib_path: Path) -> Iterator[tuple[ServiceContext, FakeWord]]:
    ctx = ServiceContext.open(small_lib_path)
    word = FakeWord()
    ctx.word = lambda: word
    yield ctx, word
    ctx.close()


def _keys(ctx: ServiceContext, n: int) -> list[str]:
    return sorted(ctx.library.list_citekeys())[:n]


def _err(fn, *a, **kw) -> PaperNestError:  # type: ignore[no-untyped-def]
    with pytest.raises(PaperNestError) as e:
        fn(*a, **kw)
    return e.value


# ---- resolve_document ----


def _docs(*specs: tuple[str, str | None]) -> FakeWord:
    w = FakeWord()
    for name, path in specs:
        w.add(FakeDoc(name, ["x"], path=path))
    return w


def test_resolve_no_document() -> None:
    e = _err(resolve_document, FakeWord(), None)
    assert e.code == ErrorCode.WORD_UNAVAILABLE and e.details["reason"] == "no_document"
    assert _err(resolve_document, FakeWord(), "a").details["reason"] == "no_document"


def test_resolve_single_and_active() -> None:
    w = _docs(("A.docx", None))
    assert resolve_document(w, None).info.name == "A.docx"
    w = _docs(("A.docx", None), ("B.docx", None), ("C.docx", None))
    w.activate(w.docs[1])
    assert resolve_document(w, None).info.name == "B.docx"


def test_resolve_by_key_name_and_substring() -> None:
    w = _docs(("Alpha.docx", "C:/x/Alpha.docx"), ("Beta.docx", None), ("Alphabet.docx", None))
    assert resolve_document(w, "C:/x/Alpha.docx").info.name == "Alpha.docx"  # key
    assert resolve_document(w, "beta.DOCX").info.name == "Beta.docx"  # name 不区分大小写
    assert resolve_document(w, "phabe").info.name == "Alphabet.docx"  # 子串唯一


def test_resolve_not_found_and_ambiguous() -> None:
    w = _docs(("Alpha.docx", None), ("Alphabet.docx", None))
    e = _err(resolve_document, w, "zzz")
    assert e.code == ErrorCode.NOT_FOUND
    e = _err(resolve_document, w, "alph")
    assert e.code == ErrorCode.WORD_UNAVAILABLE and e.details["reason"] == "ambiguous"
    assert {d["name"] for d in e.details["documents"]} == {"Alpha.docx", "Alphabet.docx"}


# ---- 插入 ----


def test_insert_at_plain_cursor(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    k = _keys(ctx, 2)
    doc = word.add(FakeDoc("a.docx", ["前文后文"]))
    doc.set_cursor(0, 2)
    r = insert_citation(ctx, None, [k[0], k[1], k[0]])
    assert len(r.cite_id) == 12 and set(r.cite_id) <= HEX12 and not r.merged
    assert doc.para_text(0) == "前文" + r.rendered_text + "后文"
    assert r.rendered_text == "1,2"
    assert ctx.state.get_word_cite(r.cite_id) == k
    st = parse(doc.parts[0])
    assert st.style == "american-chemical-society"
    assert [(c.id, c.keys) for c in st.cites] == [(r.cite_id, tuple(k))]
    assert set(st.items) == set(k)
    assert doc.undo_records == ["PaperNest：插入引用"] and not doc.writes_outside_undo
    assert r.refresh.references == 2 and doc.block_kinds()[-2:] == ["标题 1", "BIB"]
    assert r.refresh.document == "a.docx"


def test_insert_with_selection_goes_after_selected_text(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    doc = word.add(FakeDoc("a.docx", ["选中的文字继续"]))
    doc.set_cursor(0, 0, select=5)
    r = insert_citation(ctx, None, _keys(ctx, 1))
    assert doc.para_text(0) == "选中的文字" + r.rendered_text + "继续"


def test_insert_inside_control_merges(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    k = _keys(ctx, 3)
    ctx.state.add_word_cite("a" * 12, [k[0], k[1]])
    doc = word.add(FakeDoc("a.docx", [["甲", cite("a" * 12, "[?]"), "乙"]]))
    refresh_document(ctx, None)
    n_rows = len(ctx.state.word_cites_touching(k))
    doc.put_cursor_in(doc.cite_controls()[0].handle)
    r = insert_citation(ctx, None, [k[1], k[2]])
    assert r.merged and len(doc.cite_controls()) == 1
    st = parse(doc.parts[0])
    assert [c.keys for c in st.cites] == [tuple(k)]  # 旧 id 不再出现在部件里
    assert all(c.id != "a" * 12 for c in st.cites)
    assert doc.cite_controls()[0].tag == CITE_PREFIX + r.cite_id
    assert doc.para_text(0) == "甲" + r.rendered_text + "乙"
    assert len(ctx.state.word_cites_touching(k)) == n_rows + 1  # 新增一行
    assert ctx.state.get_word_cite(r.cite_id) == k
    assert doc.undo_records == ["PaperNest：刷新引用", "PaperNest：插入引用"]


def test_insert_right_after_control_merges(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    k = _keys(ctx, 2)
    ctx.state.add_word_cite("a" * 12, [k[0]])
    doc = word.add(FakeDoc("a.docx", [["甲", cite("a" * 12), "乙"]]))
    doc.put_cursor_after(doc.cite_controls()[0].handle)
    r = insert_citation(ctx, None, [k[1]])
    assert r.merged and len(doc.cite_controls()) == 1
    assert ctx.state.get_word_cite(r.cite_id) == k


def test_insert_not_adjacent_or_merge_disabled_adds_second_control(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    k = _keys(ctx, 2)
    ctx.state.add_word_cite("a" * 12, [k[0]])
    doc = word.add(FakeDoc("a.docx", [["甲", cite("a" * 12), "乙"]]))
    doc.set_cursor(0, 3)  # 控件后隔了一个字
    r = insert_citation(ctx, None, [k[1]])
    assert not r.merged and len(doc.cite_controls()) == 2
    doc.put_cursor_after(doc.cite_controls()[0].handle)
    r2 = insert_citation(ctx, None, [k[1]], merge_adjacent=False)
    assert not r2.merged and len(doc.cite_controls()) == 3


def test_insert_unknown_neighbor_is_not_merged(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    doc = word.add(FakeDoc("a.docx", [["甲", cite("f" * 12, "[9]")]]))
    doc.put_cursor_after(doc.cite_controls()[0].handle)
    r = insert_citation(ctx, None, _keys(ctx, 1))
    assert not r.merged and len(doc.cite_controls()) == 2
    assert [u.cite_id for u in r.refresh.unknown] == ["f" * 12]
    assert any("无法识别" in w for w in r.refresh.warnings)


def test_insert_missing_citekey(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    doc = word.add(FakeDoc("a.docx", ["x"]))
    e = _err(insert_citation, ctx, None, [_keys(ctx, 1)[0], "2099-None-Such-Key"])
    assert e.code == ErrorCode.CITEKEY_NOT_FOUND and e.details["missing"] == ["2099-None-Such-Key"]
    assert doc.calls == [] and doc.undo_records == []


def test_insert_count_limits(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    word.add(FakeDoc("a.docx", ["x"]))
    assert _err(insert_citation, ctx, None, []).code == ErrorCode.INVALID_ARGUMENT
    many = [f"2020-Fake-Key-{i}" for i in range(21)]
    e = _err(insert_citation, ctx, None, many)
    assert e.code == ErrorCode.INVALID_ARGUMENT  # 先判数量，不去查库


def test_insert_warns_when_tracking_revisions(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    doc = word.add(FakeDoc("a.docx", ["x"]))
    doc.track_revisions = True
    r = insert_citation(ctx, None, _keys(ctx, 1))
    assert any("修订" in w for w in r.refresh.warnings)


def test_insert_into_protected_document(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    doc = word.add(FakeDoc("a.docx", ["x"]))
    doc.info.read_only = True
    e = _err(insert_citation, ctx, None, _keys(ctx, 1))
    assert e.details["reason"] == "protected"


def test_doi_repair_through_service(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    ctx.index.sync()
    key = "2023-JACS-Nickel-Catalyst-Selective"
    old = "2020-Old-Key-Renamed"
    doc = word.add(FakeDoc("a.docx", [[cite("a" * 12)]]))
    from papernest.services.word.store import CiteEntry, DocStore, ItemSnapshot, serialize

    store = DocStore(
        cites=[CiteEntry("a" * 12, (old,))],
        items={old: ItemSnapshot("10.1000/fix.0001", {"id": old, "title": "old"})},
    )
    doc.parts = [serialize(store)]
    r = refresh_document(ctx, None)
    assert r.repaired == [(old, key)]
    new_id = doc.cite_controls()[0].tag[len(CITE_PREFIX) :]
    assert new_id != "a" * 12 and ctx.state.get_word_cite(new_id) == [key]
    assert refresh_document(ctx, None).changed == 0


# ---- 表、状态、锁、样式清单 ----


def test_move_bibliography_existing(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    ctx.state.add_word_cite("a" * 12, _keys(ctx, 1))
    doc = word.add(FakeDoc("a.docx", [["一", cite("a" * 12)], ["二"], ["三"]]))
    refresh_document(ctx, None)
    assert doc.block_kinds() == ["正文", "正文", "正文", "标题 1", "BIB"]
    doc.set_cursor(1, 0)
    r = move_bibliography_here(ctx, None)
    assert doc.block_kinds() == ["正文", "正文", "BIB", "正文", "标题 1"]
    assert r.references == 1 and doc.undo_records[-1] == "PaperNest：移动参考文献表"
    assert len(doc.bibliography()) == 1


def test_move_bibliography_creates_at_cursor_without_heading(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    ctx.state.add_word_cite("a" * 12, _keys(ctx, 1))
    doc = word.add(FakeDoc("a.docx", [["一", cite("a" * 12)], ["二"]]))
    doc.set_cursor(0, 0)
    move_bibliography_here(ctx, None)
    assert doc.block_kinds() == ["正文", "BIB", "正文"]
    assert len(doc.bib_entries()) == 1


def test_status(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    k = _keys(ctx, 2)
    ctx.state.add_word_cite("a" * 12, k)
    path = tmp_path / "paper.docx"
    (tmp_path / "paper.citemap.json").write_text("{}", encoding="utf-8")
    doc = word.add(
        FakeDoc(
            "paper.docx",
            [[cite("a" * 12), cite("b" * 12, "[7]")]],
            path=str(path),
            footnotes=[cite("c" * 12)],
        )
    )
    st0 = document_status(ctx, None)
    assert st0.style is None and st0.legacy_citemap
    assert st0.citations == 1 and st0.references == 2 and st0.bibliographies == 0
    assert [u.cite_id for u in st0.unknown] == ["b" * 12]
    assert st0.other_story_citations == 1 and not st0.track_revisions
    assert doc.calls == [] and doc.undo_records == []  # 状态不写文档
    refresh_document(ctx, None)
    doc.track_revisions = True
    st = document_status(ctx, None)
    assert st.style == "american-chemical-society" and st.bibliographies == 1
    assert st.track_revisions and st.missing == []
    assert any(c.tag == BIB_TAG for c in doc.controls())


def test_status_reports_missing_from_library(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    key = _keys(ctx, 1)[0]
    ctx.state.add_word_cite("a" * 12, [key, "2099-Gone-Key"])
    word.add(FakeDoc("a.docx", [[cite("a" * 12)]]))
    assert document_status(ctx, None).missing == ["2099-Gone-Key"]


def test_lock_timeout_raises_locked(env, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    word.add(FakeDoc("a.docx", ["x"]))
    monkeypatch.setattr(lock_mod, "LOCK_TIMEOUT", 0.05)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with lock_mod.word_lock():
            held.set()
            release.wait(5)

    t = threading.Thread(target=hold)
    t.start()
    held.wait(5)
    try:
        assert _err(refresh_document, ctx, None).code == ErrorCode.LOCKED
        assert _err(list_documents, ctx).code == ErrorCode.LOCKED
    finally:
        release.set()
        t.join()
    assert refresh_document(ctx, None).changed == 0  # 锁释放后恢复


def test_list_documents_and_styles(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    word.add(FakeDoc("a.docx", ["x"]))
    assert [d.name for d in list_documents(ctx)] == ["a.docx"]
    ids = [s.id for s in list_word_styles(ctx)]
    assert "ieee" in ids and "mine" not in ids
    # 相对路径按库根解析
    d = ctx.library.root / "mystyles"
    d.mkdir()
    shutil.copy(BUILTIN_DIR / "ieee.csl", d / "mine.csl")
    ctx.library.config.word.csl_dir = "mystyles"
    assert "mine" in [s.id for s in list_word_styles(ctx)]


def test_rendered_text_helper_matches_control(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    doc = word.add(FakeDoc("a.docx", ["x"]))
    doc.set_cursor(0, 1)
    r = insert_citation(ctx, None, _keys(ctx, 1))
    assert runs_text(doc.cite_controls()[0].runs) == r.rendered_text
