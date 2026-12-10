"""旧文档升级（规格 10 第 8 节）与"参考文献标题段"判断：FakeWord 驱动，不连接 Word。"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.context import ServiceContext
from papernest.services.word import (
    is_heading_style,
    is_references_heading,
    refresh_document,
)
from papernest.services.word.legacy import (
    apply_upgrade_legacy,
    parse_citemap,
    parse_marker_numbers,
    plan_upgrade_legacy,
)
from papernest.services.word.port import BIB_TAG, CITE_PREFIX, FieldRef
from papernest.services.word.store import parse
from tests.fakes.word import Bib, FakeDoc, FakeWord, Para, cite

GONE = "2099-Gone-Key"
NATURE_STYLE_ID = "nature"
ACS = "american-chemical-society"
GBT = "china-national-standard-gb-t-7714-2015-numeric"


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


def _write_map(tmp_path: Path, content: object, name: str = "旧稿") -> Path:
    folder = tmp_path / "docs"
    folder.mkdir(exist_ok=True)
    p = folder / f"{name}.citemap.json"
    p.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    return p


def _doc(tmp_path: Path, paras: list, name: str = "旧稿", **kw) -> FakeDoc:  # type: ignore[no-untyped-def]
    folder = tmp_path / "docs"
    folder.mkdir(exist_ok=True)
    return FakeDoc(f"{name}.docx", paras, path=str(folder / f"{name}.docx"), **kw)


def _v2(keys: list[str], style: str = "numbered") -> dict:  # type: ignore[type-arg]
    return {"style": style, "map": {k: i + 1 for i, k in enumerate(keys)}}


def _texts(doc: FakeDoc, n: int) -> list[str]:
    return [doc.para_text(i) for i in range(n)]


# ---- 共用纯函数 ----


@pytest.mark.parametrize(
    ("text", "cfg", "expected"),
    [
        ("References", "References", True),
        ("  references ", "References", True),
        ("Reference", "References", True),
        ("BIBLIOGRAPHY", "References", True),
        ("参考文献", "References", True),
        ("参 考 文 献", "References", True),
        ("Literatur", "Literatur", True),
        ("Literatur", "References", False),
        ("参考文献综述", "References", False),
        ("See References below", "References", False),
        ("References\n[1] Foo", "References", False),
        ("", "References", False),
        ("   ", "", False),
    ],
)
def test_is_references_heading(text: str, cfg: str, expected: bool) -> None:
    assert is_references_heading(text, cfg) is expected


@pytest.mark.parametrize(
    ("style", "expected"),
    [
        ("标题 1", True),
        ("标题 3", True),
        ("标题", True),
        ("Heading 2", True),
        ("heading 1", True),
        ("Title", True),
        ("正文", False),
        ("Normal", False),
        ("书目", False),
        ("Subtitle", False),
        ("", False),
    ],
)
def test_is_heading_style(style: str, expected: bool) -> None:
    assert is_heading_style(style) is expected


# ---- citemap 与标记解析 ----


def test_citemap_both_formats() -> None:
    v2 = parse_citemap({"style": "wiley", "map": {"k-a": 1, "k-b": 2}})
    assert v2.style == "wiley" and v2.numbers == {1: "k-a", 2: "k-b"}
    flat = parse_citemap({"k-a": 1, "k-b": "2"})
    assert flat.style is None and flat.numbers == {1: "k-a", 2: "k-b"}
    bad = parse_citemap({"k-a": 1, "k-b": "x", "k-c": 0, "k-d": 1})
    assert bad.numbers == {1: "k-a"} and len(bad.warnings) == 3
    with pytest.raises(PaperNestError):
        parse_citemap([1, 2])


@pytest.mark.parametrize(
    ("inner", "expected"),
    [
        ("1", [1]),
        ("1,2", [1, 2]),
        ("2, 5", [2, 5]),
        ("2，5", [2, 5]),
        ("1–3", [1, 2, 3]),
        ("1-3", [1, 2, 3]),
        ("1—3", [1, 2, 3]),
        ("1 - 3", [1, 2, 3]),
        ("1,3-5", [1, 3, 4, 5]),
        ("1,1,2", [1, 2]),
        ("3-1", None),
        ("1-2-3", None),
        ("1-500", None),
    ],
)
def test_parse_marker_numbers(inner: str, expected: list[int] | None) -> None:
    assert parse_marker_numbers(inner) == expected


def test_plan_markers_all_forms(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    k = _keys(ctx, 5)
    _write_map(tmp_path, _v2(k))
    word.add(_doc(tmp_path, [["甲[1]乙[1,2]丙[1–3]丁[2, 5]戊[1-3]己[1—3]庚[4，5]"]]))
    plan = plan_upgrade_legacy(ctx, None)
    assert [(m.marker, m.numbers) for m in plan.markers] == [
        ("[1]", [1]),
        ("[1,2]", [1, 2]),
        ("[1–3]", [1, 2, 3]),
        ("[2, 5]", [2, 5]),
        ("[1-3]", [1, 2, 3]),
        ("[1—3]", [1, 2, 3]),
        ("[4，5]", [4, 5]),
    ]
    assert plan.markers[2].citekeys == k[:3] and plan.markers[3].citekeys == [k[1], k[4]]
    assert plan.unknown_markers == [] and plan.missing == [] and plan.convertible == 7
    assert plan.legacy_style == "numbered" and plan.target_style == ACS


def test_plan_occurrence_counts_same_marker_text(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    k = _keys(ctx, 2)
    _write_map(tmp_path, _v2(k))
    word.add(_doc(tmp_path, [["[1]甲[2]乙[1]丙[1]"]]))
    plan = plan_upgrade_legacy(ctx, None)
    assert [(m.marker, m.occurrence) for m in plan.markers] == [
        ("[1]", 0),
        ("[2]", 0),
        ("[1]", 1),
        ("[1]", 2),
    ]


def test_plan_without_citemap_is_not_found(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    word.add(_doc(tmp_path, ["正文[1]"]))
    e = _err(plan_upgrade_legacy, ctx, None)
    assert e.code == ErrorCode.NOT_FOUND


def test_plan_unsaved_document(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    word.add(FakeDoc("文档1", ["正文[1]"]))
    e = _err(plan_upgrade_legacy, ctx, None)
    assert e.code == ErrorCode.WORD_UNAVAILABLE and e.details["reason"] == "unsaved"


def test_plan_bad_citemap_json(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    word.add(_doc(tmp_path, ["正文[1]"]))
    (tmp_path / "docs" / "旧稿.citemap.json").write_text("{坏", encoding="utf-8")
    assert _err(plan_upgrade_legacy, ctx, None).code == ErrorCode.INVALID_ARGUMENT


def test_plan_flat_citemap_uses_default_style(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    k = _keys(ctx, 2)
    _write_map(tmp_path, {k[0]: 1, k[1]: 2})
    ctx.library.config.word.default_style = "ieee"
    word.add(_doc(tmp_path, ["正文[1][2]"]))
    plan = plan_upgrade_legacy(ctx, None)
    assert plan.legacy_style is None and plan.target_style == "ieee"
    assert plan.convertible == 2


@pytest.mark.parametrize(
    ("legacy", "target"),
    [("numbered", ACS), ("wiley", ACS), ("gbt7714", GBT), ("something-else", "ieee")],
)
def test_style_mapping(env, tmp_path: Path, legacy: str, target: str) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    ctx.library.config.word.default_style = "ieee"
    _write_map(tmp_path, _v2(_keys(ctx, 1), legacy))
    word.add(_doc(tmp_path, ["正文[1]"]))
    assert plan_upgrade_legacy(ctx, None).target_style == target


def test_nature_legacy_style_gives_empty_plan(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    _write_map(tmp_path, _v2(_keys(ctx, 2), NATURE_STYLE_ID))
    doc = word.add(_doc(tmp_path, ["上标数字引用 [1] 与 [2]"]))
    plan = plan_upgrade_legacy(ctx, None)
    assert plan.markers == [] and plan.note and "Nature" in plan.note
    res = apply_upgrade_legacy(ctx, plan)
    assert res.converted == 0 and res.refresh is None and res.note == plan.note
    assert doc.calls == [] and doc.undo_records == []


def test_unknown_numbers_kept_verbatim(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    k = _keys(ctx, 2)
    _write_map(tmp_path, _v2(k))
    doc = word.add(_doc(tmp_path, [["好[1]坏[1,9]怪[7]错[3-1]完"]]))
    plan = plan_upgrade_legacy(ctx, None)
    assert [m.marker for m in plan.markers] == ["[1]"]
    assert [(u.marker, u.numbers) for u in plan.unknown_markers] == [
        ("[1,9]", [9]),
        ("[7]", [7]),
        ("[3-1]", []),
    ]
    assert plan.unknown_markers[0].paragraph.startswith("好[1]坏")
    apply_upgrade_legacy(ctx, plan)
    assert "[1,9]" in doc.para_text(0) and "[7]" in doc.para_text(0) and "[3-1]" in doc.para_text(0)
    assert len(doc.cite_controls()) == 1


def test_missing_citekey_not_converted(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    k = _keys(ctx, 2)
    _write_map(tmp_path, {"style": "numbered", "map": {k[0]: 1, GONE: 2, k[1]: 3}})
    doc = word.add(_doc(tmp_path, [["甲[1]乙[2]丙[1,2]丁[3]"]]))
    plan = plan_upgrade_legacy(ctx, None)
    assert plan.missing == [GONE]
    assert [m.marker for m in plan.markers] == ["[1]", "[3]"]
    assert [(m.marker, m.numbers) for m in plan.missing_markers] == [("[2]", [2]), ("[1,2]", [2])]
    res = apply_upgrade_legacy(ctx, plan)
    assert res.missing == [GONE] and res.converted == 2
    assert "[2]" in doc.para_text(0) and "[1,2]" in doc.para_text(0)


# ---- apply ----


def test_apply_converts_markers_and_refreshes(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    k = _keys(ctx, 3)
    cm = _write_map(tmp_path, _v2(k))
    doc = word.add(
        _doc(
            tmp_path,
            [
                ["第一处[1]，第二处[2,3]。"],
                ["再次[1]与区间[1–3]，手写[Fe(CN)6]和未知[9]。"],
            ],
        )
    )
    plan = plan_upgrade_legacy(ctx, None)
    res = apply_upgrade_legacy(ctx, plan)

    assert res.converted == 4 and res.not_replaced == [] and res.style == ACS
    assert res.refresh is not None and res.refresh.citations == 4 and res.refresh.references == 3
    assert res.citemap_path == str(cm) and "citemap" in res.hint and cm.is_file()  # 不删文件
    ctls = doc.cite_controls()
    assert len(ctls) == 4
    # 一条撤销记录，所有写入都在里面
    assert doc.undo_records == ["PaperNest：升级旧文档"] and not doc.writes_outside_undo
    # 控件身份：state 登记与文档部件一致
    store = parse(doc.parts[0])
    assert store.style == ACS and len(store.cites) == 4
    for c in ctls:
        cid = c.tag[len(CITE_PREFIX) :]
        assert re.fullmatch(r"[0-9a-f]{12}", cid)
        assert ctx.state.get_word_cite(cid) == list(
            next(e.keys for e in store.cites if e.id == cid)
        )
    assert [list(e.keys) for e in store.cites] == [[k[0]], [k[1], k[2]], [k[0]], k]
    # 其余文字逐字保留，参考文献表出现
    assert "手写[Fe(CN)6]和未知[9]" in doc.para_text(1)
    assert doc.block_kinds()[-2:] == ["标题 1", "BIB"]
    # 幂等：再刷新不改
    assert refresh_document(ctx, None).changed == 0


def test_apply_same_marker_text_repeated(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    k = _keys(ctx, 2)
    _write_map(tmp_path, _v2(k))
    doc = word.add(_doc(tmp_path, [["[1]甲[2]乙[1]丙[1]尾"]]))
    res = apply_upgrade_legacy(ctx, plan_upgrade_legacy(ctx, None))
    assert res.converted == 4 and len(doc.cite_controls()) == 4
    # 控件按原顺序排列，且各自对应原标记（先出现的 [1]、[2]、再两处 [1]）
    keys = [tuple(parse(doc.parts[0]).cites[i].keys) for i in range(4)]
    assert keys == [(k[0],), (k[1],), (k[0],), (k[0],)]
    text = doc.para_text(0)
    assert text.endswith("尾") and "甲" in text and "乙" in text and "丙" in text


def test_apply_plan_expired_when_document_changed(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    _write_map(tmp_path, _v2(_keys(ctx, 2)))
    doc = word.add(_doc(tmp_path, ["正文[1]"]))
    plan = plan_upgrade_legacy(ctx, None)
    doc._blocks[0].items.extend("追加")  # type: ignore[union-attr]
    e = _err(apply_upgrade_legacy, ctx, plan)
    assert e.code == ErrorCode.INVALID_ARGUMENT and e.details["reason"] == "plan_expired"
    assert doc.calls == []


def test_apply_plan_expired_when_citemap_changed(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    k = _keys(ctx, 2)
    _write_map(tmp_path, _v2(k))
    doc = word.add(_doc(tmp_path, ["正文[1]"]))
    plan = plan_upgrade_legacy(ctx, None)
    _write_map(tmp_path, _v2(list(reversed(k))))
    assert _err(apply_upgrade_legacy, ctx, plan).details["reason"] == "plan_expired"
    assert doc.calls == []


def test_apply_protected_document(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    _write_map(tmp_path, _v2(_keys(ctx, 1)))
    doc = word.add(_doc(tmp_path, ["正文[1]"]))
    plan = plan_upgrade_legacy(ctx, None)
    doc.info.protected = True
    e = _err(apply_upgrade_legacy, ctx, plan)
    assert e.code == ErrorCode.WORD_UNAVAILABLE and e.details["reason"] == "protected"


def test_apply_empty_plan_touches_nothing(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    _write_map(tmp_path, _v2(_keys(ctx, 1)))
    doc = word.add(_doc(tmp_path, ["没有任何标记，只有[Fe(CN)6]"]))
    plan = plan_upgrade_legacy(ctx, None)
    assert plan.markers == [] and plan.note
    res = apply_upgrade_legacy(ctx, plan)
    assert res.converted == 0 and doc.calls == []


# ---- LEGACY_MAP 同名回归用例 ----


def test_word_rebuild_ignores_non_citation_brackets(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """旧文档一侧：不在 citemap 里的编号、化学式与手写方括号逐字保留，不删用户文字。"""
    ctx, word = env
    k = _keys(ctx, 2)
    _write_map(tmp_path, _v2(k))
    doc = word.add(
        _doc(
            tmp_path,
            [
                ["配合物 [Fe(CN)6] 与 [Ru(bpy)3]2+ 的比较[1]"],
                ["手写批注 [99]、[TODO] 与 [1a]，区间 [1-9] 也不认"],
                ["数组 a[0]、下标 x[i] 保持不动，真引用[2]"],
            ],
        )
    )
    before = _texts(doc, 3)
    plan = plan_upgrade_legacy(ctx, None)
    assert [m.marker for m in plan.markers] == ["[1]", "[2]"]
    assert {u.marker for u in plan.unknown_markers} == {
        "[99]",
        "[1-9]",
        "[0]",
    }  # a[0] 形似标记，编号不在 map 里，同样保留
    apply_upgrade_legacy(ctx, plan)
    # 非引用的方括号一个字符都没变；只有两处真标记换成了控件（占 1 字符）
    after = _texts(doc, 3)
    for old, new in zip(before, after, strict=True):
        for keep in (
            "[Fe(CN)6]",
            "[Ru(bpy)3]2+",
            "[99]",
            "[TODO]",
            "[1a]",
            "[1-9]",
            "a[0]",
            "x[i]",
        ):
            assert (keep in old) == (keep in new)
    assert len(doc.cite_controls()) == 2
    assert len(before[0]) == len(after[0]) + 2  # "[1]" 三个字符换成一个控件占位
    # 再刷新一次，用户文字仍不变
    refresh_document(ctx, None)
    assert "[99]" in doc.para_text(1) and "[Fe(CN)6]" in doc.para_text(0)


def test_word_references_heading_offset_with_fields_or_tables(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """段落里有表格、域时，旧参考文献小节的范围按段落计算，不靠字符偏移。"""
    ctx, word = env
    k = _keys(ctx, 3)
    _write_map(tmp_path, _v2(k))
    doc = word.add(
        _doc(
            tmp_path,
            [
                Para(["引言[1]"]),
                Para(["表头[2]"], "正文", in_table=True),
                Para(["References"], "正文", in_table=True),  # 表格里的同名单元格不是标题
                Para(["含控件", cite("e" * 12, "[8]"), "的段落[3]"]),
                Para(["References"], "标题 1"),
                Para(["[1] Berg, A. Foo. J. Am. Chem. Soc. 2024."]),
                Para(["[2] Mendez, C. Bar. Science 2023."]),
                Para([""]),
                Para(["[3] Okafor, D. Baz. Nature 2022."]),
                Para(["[4] 第四条，不会出现在预览"]),
                Para([""]),
                Para(["附录"], "标题 1"),
                Para(["附录里手写的 [1] 不在升级范围"]),
            ],
        )
    )
    doc.field_list = [
        FieldRef(handle="0", code=" PAGE "),
        FieldRef(handle="1", code=" ADDIN EN.CITE x"),
        FieldRef(handle="2", code=" REF _Ref1 \\h "),
    ]
    plan = plan_upgrade_legacy(ctx, None)
    assert plan.references_heading == 4
    assert (plan.references_first, plan.references_last) == (5, 9)  # 去掉首尾空段，保留中间空段
    assert plan.references_preview == [
        "[1] Berg, A. Foo. J. Am. Chem. Soc. 2024.",
        "[2] Mendez, C. Bar. Science 2023.",
        "",
    ]
    assert [(m.para_index, m.marker) for m in plan.markers] == [(0, "[1]"), (1, "[2]"), (3, "[3]")]

    res = apply_upgrade_legacy(ctx, plan)
    assert res.references_replaced and res.converted == 3
    # 标题保留；5–9 段整体换成一个表；附录与其后文字不动；域不动
    kinds = doc.block_kinds()
    assert kinds.count("BIB") == 1 and kinds[kinds.index("BIB") - 1] == "标题 1"
    visible = doc.visible_text()
    assert "[1] Berg" not in visible and "第四条" not in visible
    assert "附录里手写的 [1] 不在升级范围" in visible and "附录" in visible
    assert len(doc.field_list) == 3
    # 表头里的标记也转了，已有控件（[8]）没被碰
    assert "[8]" in doc.para_text(3)
    assert any(c.tag == BIB_TAG for c in doc.controls())


def test_no_references_heading_scans_all_and_creates_bibliography(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    _write_map(tmp_path, _v2(_keys(ctx, 2)))
    doc = word.add(_doc(tmp_path, ["正文[1]", "尾段[2]"]))
    plan = plan_upgrade_legacy(ctx, None)
    assert plan.references_heading is None and plan.references_first is None
    assert plan.convertible == 2
    res = apply_upgrade_legacy(ctx, plan)
    assert not res.references_replaced and doc.block_kinds()[-2:] == ["标题 1", "BIB"]


def test_custom_bibliography_heading_and_existing_bibliography(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    ctx.library.config.word.bibliography_heading = "文献列表"
    _write_map(tmp_path, _v2(_keys(ctx, 1)))
    word.add(
        _doc(
            tmp_path,
            [Para(["正文[1]"]), Para(["文献列表"], "标题 1"), Para(["[1] 旧条目"])],
        )
    )
    plan = plan_upgrade_legacy(ctx, None)
    assert plan.references_heading == 1 and plan.references_preview == ["[1] 旧条目"]

    # 文档里已有 PaperNest 参考文献表：不再处理旧小节，只警告
    ctx2_doc = word.add(
        _doc(
            tmp_path,
            [Para(["正文[1]"]), Para(["文献列表"], "标题 1"), Bib(["1. 已有"])],
            name="旧稿2",
        )
    )
    _write_map(tmp_path, _v2(_keys(ctx, 1)), name="旧稿2")
    plan2 = plan_upgrade_legacy(ctx, ctx2_doc.info.key)
    assert plan2.references_first is None and any("已有" in w for w in plan2.warnings)
