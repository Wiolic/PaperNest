"""标签管理：改名、合并、删除、换色（10c 第 2.2 节）。小库里 膜 用 2 篇、单原子 用 1 篇。"""

from __future__ import annotations

from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.index import SearchQuery
from papernest.core.note_io import read_note
from papernest.core.vocab import Vocab
from papernest.services import tag_manage as tm
from papernest.services.context import ServiceContext

MEM_A = "2022-Nature-Hybrid-Membrane-Design"
MEM_B = "2022-Nature-Hybrid-Membrane-Design-2"
SINGLE = "2023-JACS-Nickel-Catalyst-Selective"  # tags: 电催化, 单原子


@pytest.fixture
def ctx(small_lib_path: Path) -> ServiceContext:
    c = ServiceContext.open(small_lib_path)
    c.index.sync()
    return c


def tags_of(ctx: ServiceContext, ck: str) -> list[str]:
    n = read_note(ctx.library.note_path(ck), ctx.library.config.note.sections)
    return list(n.paper.tags)


def disk_vocab(ctx: ServiceContext) -> Vocab:
    return Vocab.load(ctx.library.root / "vocab")


def index_tags(ctx: ServiceContext, tag: str) -> list[str]:
    ctx.index.sync()
    res = ctx.index.search(SearchQuery(tags_any=[tag]))
    return sorted(r.citekey for r in res.items)


# ---- 改名 ----


def test_rename_plan_then_apply(ctx: ServiceContext) -> None:
    before = ctx.library.note_path(MEM_A).read_bytes()
    plan = tm.plan_rename_tag(ctx, "膜", "离子膜")
    assert plan.affected == 2 and plan.citekeys == sorted([MEM_A, MEM_B])
    assert ctx.library.note_path(MEM_A).read_bytes() == before  # plan 不写

    res = tm.apply_rename_tag(ctx, "膜", "离子膜")
    assert sorted(res.written) == [MEM_A, MEM_B] and not res.failed
    assert tags_of(ctx, MEM_A) == ["离子膜"] and tags_of(ctx, MEM_B) == ["离子膜"]
    v = disk_vocab(ctx)
    assert v.tag_entry("离子膜") is not None
    assert v.tag_entry("膜") is None  # 旧名不再是词表条目
    entry = v.tag_entry("membrane")  # 别名跟着改名后的条目走
    assert entry is not None and entry.name == "离子膜"
    assert index_tags(ctx, "离子膜") == sorted([MEM_A, MEM_B]) and index_tags(ctx, "膜") == []


def test_rename_to_existing_tag_refused_use_merge(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as e:
        tm.plan_rename_tag(ctx, "膜", "电催化")
    assert e.value.code == ErrorCode.INVALID_ARGUMENT and "合并" in e.value.message
    with pytest.raises(PaperNestError):
        tm.apply_rename_tag(ctx, "膜", "电催化")
    assert tags_of(ctx, MEM_A) == ["膜"]


def test_rename_unknown_and_same_name(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as e:
        tm.plan_rename_tag(ctx, "不存在", "x")
    assert e.value.code == ErrorCode.NOT_FOUND
    with pytest.raises(PaperNestError):
        tm.plan_rename_tag(ctx, "膜", "膜")


def test_rename_moves_color_key(ctx: ServiceContext) -> None:
    tm.set_tag_color(ctx, "膜", "#aabbcc")
    tm.apply_rename_tag(ctx, "膜", "离子膜")
    assert tm.list_tag_colors(ctx) == {"离子膜": "#AABBCC"}


# ---- 合并 ----


def test_merge_dedupes_and_records_alias(ctx: ServiceContext) -> None:
    plan = tm.plan_merge_tags(ctx, "单原子", "电催化")
    assert plan.affected == 1 and plan.citekeys == [SINGLE]
    res = tm.apply_merge_tags(ctx, "单原子", "电催化")
    assert res.written == [SINGLE]
    assert tags_of(ctx, SINGLE) == ["电催化"]  # 已有 dst 的去重
    v = disk_vocab(ctx)
    dst = v.tag_entry("电催化")
    assert dst is not None
    assert {"单原子", "单原子催化", "single-atom"} <= set(dst.aliases)  # src 与其别名并入
    assert all(t.name != "单原子" for t in v.tags)
    assert v.normalize_tag("单原子") == ("电催化", True)  # 以后写"单原子"自动归一


def test_merge_replaces_in_place_and_keeps_order(ctx: ServiceContext) -> None:
    res = tm.apply_merge_tags(ctx, "膜", "氧化物")
    assert sorted(res.written) == [MEM_A, MEM_B]
    assert tags_of(ctx, MEM_A) == ["氧化物"]


def test_merge_color_goes_to_dst_only_if_unset(ctx: ServiceContext) -> None:
    tm.set_tag_color(ctx, "膜", "#112233")
    tm.set_tag_color(ctx, "氧化物", "#445566")
    tm.apply_merge_tags(ctx, "膜", "氧化物")
    assert tm.list_tag_colors(ctx) == {"氧化物": "#445566"}


# ---- 删除 ----


def test_delete_allows_paper_without_tags(ctx: ServiceContext) -> None:
    tm.set_tag_color(ctx, "膜", "#112233")
    plan = tm.plan_delete_tag(ctx, "膜")
    assert plan.affected == 2
    res = tm.apply_delete_tag(ctx, "膜")
    assert sorted(res.written) == [MEM_A, MEM_B]
    assert tags_of(ctx, MEM_A) == [] and tags_of(ctx, MEM_B) == []
    assert disk_vocab(ctx).tag_entry("膜") is None
    assert tm.list_tag_colors(ctx) == {}
    assert tags_of(ctx, SINGLE) == ["电催化", "单原子"]  # 别的标签不动


def test_delete_keeps_other_tags_on_paper(ctx: ServiceContext) -> None:
    tm.apply_delete_tag(ctx, "单原子")
    assert tags_of(ctx, SINGLE) == ["电催化"]


def test_preview_lists_at_most_twenty(ctx: ServiceContext) -> None:
    plan = tm.plan_delete_tag(ctx, "电催化")
    assert plan.affected == 5 and len(plan.citekeys) == 5
    assert tm.PREVIEW_LIMIT == 20


# ---- 中途失败 ----


def test_partial_failure_lists_unfinished_and_rerun_completes(
    ctx: ServiceContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = ctx.library
    real = type(lib).atomic_write
    boom = {"on": True}

    def flaky(self, path, data):  # type: ignore[no-untyped-def]
        if boom["on"] and Path(path).stem == MEM_B:
            raise OSError("磁盘写入失败（测试）")
        return real(self, path, data)

    monkeypatch.setattr(type(lib), "atomic_write", flaky)
    res = tm.apply_rename_tag(ctx, "膜", "离子膜")
    assert res.written == [MEM_A]
    assert [f["citekey"] for f in res.failed] == [MEM_B]
    # 已写的文件一致、没写的保持原样；旧词表条目没动
    assert tags_of(ctx, MEM_A) == ["离子膜"] and tags_of(ctx, MEM_B) == ["膜"]
    assert disk_vocab(ctx).tag_entry("离子膜") is not None  # 已写笔记里的新名在词表里
    assert disk_vocab(ctx).tag_entry("膜") is not None
    new_entry = disk_vocab(ctx).tag_entry("离子膜")
    old_entry = disk_vocab(ctx).tag_entry("膜")
    assert new_entry is not None and old_entry is not None
    assert new_entry.unreviewed == old_entry.unreviewed  # 不因半途失败降为待确认
    assert "合并" in res.retry_hint

    boom["on"] = False
    # 重跑：此时「离子膜」已在词表，rename 会被当成撞名；改用合并补完
    again = tm.apply_merge_tags(ctx, "膜", "离子膜")
    assert again.written == [MEM_B] and not again.failed
    assert tags_of(ctx, MEM_B) == ["离子膜"]


# ---- 颜色 ----


def test_color_validation_and_reset(ctx: ServiceContext) -> None:
    tm.set_tag_color(ctx, "膜", "#abcdef")
    assert tm.list_tag_colors(ctx) == {"膜": "#ABCDEF"}
    for bad in ("red", "#12345", "#GGGGGG", "abcdef"):
        with pytest.raises(PaperNestError):
            tm.set_tag_color(ctx, "膜", bad)
    tm.set_tag_color(ctx, "膜", None)
    assert tm.list_tag_colors(ctx) == {}


def test_default_color_index_is_stable(ctx: ServiceContext) -> None:
    a = tm.default_color_index("电催化", 11)
    assert a == tm.default_color_index(" 电催化 ", 11) and 0 <= a < 11
    assert {tm.default_color_index(f"t{i}", 11) for i in range(100)} != {0}
    with pytest.raises(PaperNestError):
        tm.default_color_index("x", 0)
