"""转纯文本副本（规格 10 第 7 节）：FakeWord 驱动，不连接 Word。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.context import ServiceContext
from papernest.services.word.plain import (
    FIELD_KINDS,
    apply_plain_copy,
    classify_field,
    plan_plain_copy,
)
from papernest.services.word.port import BIB_TAG, CITE_PREFIX, FieldRef
from papernest.services.word.store import CiteEntry, DocStore, serialize
from tests.fakes.word import Bib, FakeDoc, FakeWord, cite

SOURCE_BYTES = b"fake docx bytes"


@pytest.fixture
def env(small_lib_path: Path) -> Iterator[tuple[ServiceContext, FakeWord]]:
    ctx = ServiceContext.open(small_lib_path)
    word = FakeWord()
    ctx.word = lambda: word
    yield ctx, word
    ctx.close()


def _err(fn, *a, **kw) -> PaperNestError:  # type: ignore[no-untyped-def]
    with pytest.raises(PaperNestError) as e:
        fn(*a, **kw)
    return e.value


def _field(i: int, code: str) -> FieldRef:
    return FieldRef(handle=str(i), code=code)


# 八个细类各一条（含大小写、前导空白、EN.CITE.DATA 变体）+ 三条其他域
FIELD_CODES = [
    " ADDIN EN.CITE <EndNote><Cite>…",
    " addin en.cite.data ",
    "ADDIN EN.REFLIST",
    " ADDIN ZOTERO_ITEM CSL_CITATION {...}",
    " ADDIN ZOTERO_BIBL {...} CSL_BIBLIOGRAPHY",
    " ADDIN CSL_CITATION {...}",
    " ADDIN Mendeley Bibliography CSL_BIBLIOGRAPHY ",
    " CITATION Smith99 \\l 1033 ",
    " BIBLIOGRAPHY \\l 1033 ",
    " PAGE ",
    ' TOC \\o "1-3" ',
    " REF _Ref123 \\h ",
]


def _make_doc(
    tmp_path: Path, name: str = "稿件.docx", *, saved: bool = True, on_disk: bool = True
) -> FakeDoc:
    folder = tmp_path / "docs"
    folder.mkdir(exist_ok=True)
    path = folder / name
    if on_disk:
        path.write_bytes(SOURCE_BYTES)
    doc = FakeDoc(
        name,
        [
            ["前文", cite("a" * 12, "[1]"), "，后文"],
            ["另一段", cite("b" * 12, "[2,3]")],
            Bib(["1. 条目一", "2. 条目二"]),
        ],
        path=str(path),
        footnotes=[cite("c" * 12, "[4]")],
        store_parts=[
            serialize(
                DocStore(style="american-chemical-society", cites=[CiteEntry("a" * 12, ("k",))])
            )
        ],
    )
    doc.field_list = [_field(i, c) for i, c in enumerate(FIELD_CODES)]
    doc.info.saved = saved
    return doc


# ---- 域识别 ----


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        (" ADDIN EN.CITE <EndNote>", "endnote_cite"),
        ("ADDIN EN.CITE.DATA", "endnote_cite"),
        ("addin en.reflist", "endnote_bibliography"),
        ("ADDIN ZOTERO_ITEM CSL_CITATION {}", "zotero_cite"),
        ("ADDIN ZOTERO_BIBL {} CSL_BIBLIOGRAPHY", "zotero_bibliography"),
        ("ADDIN CSL_CITATION {}", "mendeley_cite"),
        ("ADDIN Mendeley Bibliography CSL_BIBLIOGRAPHY", "mendeley_bibliography"),
        ("  citation Smith99 \\l 1033", "word_cite"),
        ("BIBLIOGRAPHY", "word_bibliography"),
        ("bibliography \\l 2052", "word_bibliography"),
    ],
)
def test_classify_field_kinds(code: str, kind: str) -> None:
    assert classify_field(code) == kind
    assert kind in FIELD_KINDS


@pytest.mark.parametrize(
    "code",
    [
        "CITATIONxyz",
        "BIBLIOGRAPHYX \\l 1",
        "CITATION_2",
        "ADDIN EN.CITEX",
        "ADDIN EN.REFLISTS",
        "ADDIN ZOTERO_ITEMS",
        "ADDIN CSL_CITATIONS",
        "ADDIN OTHER_TOOL",
        "PAGE",
        "TOC \\o",
        "MYCITATION",
        "",
    ],
)
def test_classify_field_rejects_lookalikes(code: str) -> None:
    assert classify_field(code) is None


# ---- plan ----


def test_plan_counts_all_kinds(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    doc = word.add(_make_doc(tmp_path))
    plan = plan_plain_copy(ctx, None)
    c = plan.counts
    assert c.cites == 3  # 两处正文 + 一处脚注
    assert c.bibliographies == 1
    assert c.fields == {
        "endnote_cite": 2,
        "endnote_bibliography": 1,
        "zotero_cite": 1,
        "zotero_bibliography": 1,
        "mendeley_cite": 1,
        "mendeley_bibliography": 1,
        "word_cite": 1,
        "word_bibliography": 1,
    }
    assert c.citation_fields == 9 and c.other_fields == 3
    assert plan.copy_path == str(tmp_path / "docs" / "稿件-纯文本.docx")
    assert plan.source_path == doc.info.path
    assert doc.calls == []  # plan 不写文档


def test_plan_unsaved_new_document(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    word.add(FakeDoc("文档1", ["x"]))  # 从未保存：path 为 None
    e = _err(plan_plain_copy, ctx, None)
    assert e.code == ErrorCode.WORD_UNAVAILABLE and e.details["reason"] == "unsaved"


def test_plan_unsaved_changes(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    word.add(_make_doc(tmp_path, saved=False))
    e = _err(plan_plain_copy, ctx, None)
    assert e.code == ErrorCode.WORD_UNAVAILABLE and e.details["reason"] == "unsaved"


def test_plan_copy_name_skips_existing(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    word.add(_make_doc(tmp_path))
    folder = tmp_path / "docs"
    (folder / "稿件-纯文本.docx").write_bytes(b"old")
    (folder / "稿件-纯文本-2.docx").write_bytes(b"old")
    assert plan_plain_copy(ctx, None).copy_path == str(folder / "稿件-纯文本-3.docx")


# ---- apply ----


def test_apply_makes_plain_copy_and_leaves_original(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    orig = word.add(_make_doc(tmp_path))
    before_text = orig.visible_text()
    before_fields = list(orig.field_list)
    before_parts = list(orig.parts)
    before_controls = [c.handle for c in orig.controls()]

    plan = plan_plain_copy(ctx, None)
    res = apply_plain_copy(ctx, plan)

    dest = Path(res.path)
    assert dest == tmp_path / "docs" / "稿件-纯文本.docx"
    assert dest.read_bytes() == SOURCE_BYTES
    assert res.counts == plan.counts and res.warnings == []

    copy = word.opened_files[0]
    assert copy.info.path == str(dest) and copy.saves == 1 and copy.info.saved
    # 控件与表没了，显示的文字还在
    assert not [c for c in copy.controls() if c.tag.startswith(CITE_PREFIX) or c.tag == BIB_TAG]
    text = copy.visible_text()
    assert "前文[1]，后文" in text and "另一段[2,3]" in text
    assert "1. 条目一" in text and "2. 条目二" in text
    # 引文域解除，其他域留着；数据部件删除
    assert [f.code for f in copy.field_list] == [
        c for c in FIELD_CODES if classify_field(c) is None
    ]
    assert copy.parts == []
    # 脚注里的引用控件也删了
    assert copy.other_controls == []

    # 原文档一字未动
    assert orig.calls == [] and orig.saves == 0 and orig.info.saved
    assert orig.visible_text() == before_text
    assert orig.field_list == before_fields and orig.parts == before_parts
    assert [c.handle for c in orig.controls()] == before_controls
    assert orig.undo_records == []


def test_apply_never_overwrites_existing_copy(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    word.add(_make_doc(tmp_path))
    plan = plan_plain_copy(ctx, None)
    taken = Path(plan.copy_path)
    taken.write_bytes(b"someone else's file")  # 预览之后才出现的同名文件
    res = apply_plain_copy(ctx, plan)
    assert taken.read_bytes() == b"someone else's file"
    assert Path(res.path) == tmp_path / "docs" / "稿件-纯文本-2.docx"
    assert Path(res.path).read_bytes() == SOURCE_BYTES


def test_apply_plan_expired_when_source_file_changed(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    doc = word.add(_make_doc(tmp_path))
    plan = plan_plain_copy(ctx, None)
    Path(doc.info.path or "").write_bytes(SOURCE_BYTES + b" edited")
    e = _err(apply_plain_copy, ctx, plan)
    assert e.code == ErrorCode.INVALID_ARGUMENT and e.details["reason"] == "plan_expired"
    assert not Path(plan.copy_path).exists() and word.opened_files == []


def test_apply_plan_expired_when_counts_changed(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    doc = word.add(_make_doc(tmp_path))
    plan = plan_plain_copy(ctx, None)
    doc.field_list.append(_field(99, " ADDIN EN.CITE x"))
    e = _err(apply_plain_copy, ctx, plan)
    assert e.details["reason"] == "plan_expired"
    assert not Path(plan.copy_path).exists()


def test_apply_unsaved_after_plan(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    doc = word.add(_make_doc(tmp_path))
    plan = plan_plain_copy(ctx, None)
    doc.info.saved = False  # 用户预览后又改了文档
    e = _err(apply_plain_copy, ctx, plan)
    assert e.code == ErrorCode.WORD_UNAVAILABLE and e.details["reason"] == "unsaved"


def test_apply_warns_when_revisions_on(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    doc = word.add(_make_doc(tmp_path))
    doc.track_revisions = True
    res = apply_plain_copy(ctx, plan_plain_copy(ctx, None))
    assert any("修订" in w for w in res.warnings)
    copy = word.opened_files[-1]
    assert copy.track_revisions is False
    assert copy.calls.index("stop_tracking_revisions") < copy.calls.index("save")
    assert doc.track_revisions is True  # 原文档不碰


def test_apply_document_without_citations_still_copies(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    folder = tmp_path / "docs"
    folder.mkdir()
    path = folder / "空.docx"
    path.write_bytes(SOURCE_BYTES)
    doc = word.add(FakeDoc("空.docx", ["只有正文"], path=str(path)))
    plan = plan_plain_copy(ctx, None)
    assert plan.counts.cites == 0 and plan.counts.citation_fields == 0
    res = apply_plain_copy(ctx, plan)
    assert Path(res.path).is_file() and doc.calls == []
