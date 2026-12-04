"""services/maintenance A 段：删除、清理 inbox、回收区（规格 07 第 7.1、7.6、7.7 节）。

数据全为虚构。
"""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import PERFORMANCE_COLUMNS
from papernest.core.note_io import read_note
from papernest.services import maintenance as mt
from papernest.services.context import ServiceContext
from papernest.services.performance import parse_perf_csv, read_perf_table, render_perf_csv

X = "2022-Nature-Hybrid-Membrane-Design"  # 与 X-2 互为前缀
X2 = "2022-Nature-Hybrid-Membrane-Design-2"
SI_CK = "2024-ACSNano-Quantum-Dot-Array"  # 有主文件与两个 SI
OTHER = "2023-JACS-Nickel-Catalyst-Selective"


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    _seed(c)
    yield c
    c.close()


def _seed(ctx: ServiceContext) -> None:
    """给样例库补：X 的兄弟 X-2 与 OTHER 的 related、性能行、台账行、topics、X 的全文缓存。"""
    lib = ctx.library
    for ck, related in ((OTHER, [X, X2]), (X2, [X])):
        note = read_note(lib.note_path(ck), lib.config.note.sections)
        lib.atomic_write(lib.note_path(ck), mt.note_bytes_with(note, related=related))
    lib.atomic_write(lib.text_path(X), "全文缓存 X")
    fields = list(PERFORMANCE_COLUMNS)

    def row(ck: str, n: int) -> dict[str, str]:
        return {**{f: "" for f in fields}, "citekey": ck, "row_id": f"{ck}#{n}", "test_type": "MEA"}

    rows = [row(X, 1), row(X, 2), row(X2, 1), row(SI_CK, 1)]
    lib.atomic_write(lib.root / "data" / "performance.csv", render_perf_csv(fields, rows))
    ctx.state.ledger_put("a" * 64, "x.pdf", "ingested", citekey=X)
    ctx.state.ledger_put("b" * 64, "x2.pdf", "ingested", citekey=X2)
    ctx.state.ledger_put("c" * 64, "si.pdf", "ingested", citekey=SI_CK)
    lib.atomic_write(
        lib.root / "topics" / "综述.md", f"# 综述\n\n见 [[{X}]] 与 [[{X2}|另一篇]]。\n"
    )
    ctx.index.sync()


def _tree_hash(root: Path) -> dict[str, str]:
    """库内容的逐字节快照。排除 .papernest/：其中的 index.db 是可重建的派生物、lock 与
    state.db 会随访问变化；回收区另行断言，台账另行比对。"""
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_file() and not rel.startswith(".papernest/"):
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _ledger(ctx: ServiceContext) -> list[tuple[str, str, str | None, str | None, str]]:
    return [(r.sha256, r.outcome, r.citekey, r.detail, r.at) for r in ctx.state.ledger_list()]


def _trash_dirs(ctx: ServiceContext) -> list[Path]:
    root = ctx.library.state_dir / "trash"
    return sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []


# ---- 7.1 删除 ----


def test_remove_does_not_delete_prefix_siblings(ctx: ServiceContext) -> None:
    lib = ctx.library
    plan = mt.plan_delete(ctx, [X])
    assert plan.items[0].files == [
        f"notes/{X}.md",
        f"papers/{X}.pdf",
        f"text/{X}.txt",
    ]
    res = mt.apply_delete(ctx, plan)
    assert not lib.files_of(X)
    assert len(lib.files_of(X2)) == 2  # 笔记与 PDF 完好
    assert (lib.papers_dir / f"{X2}.pdf").is_file()
    trash = lib.state_dir / "trash" / res.trash_id
    assert (trash / "papers" / f"{X}.pdf").is_file()
    assert not (trash / "papers" / f"{X2}.pdf").exists()


def test_delete_updates_ledger_performance_related_and_lists_topic_refs(
    ctx: ServiceContext,
) -> None:
    lib = ctx.library
    plan = mt.plan_delete(ctx, [X])
    assert plan.topic_refs == {X: ["topics/综述.md"]}
    assert {e.citekey for e in plan.related_edits} >= {OTHER, X2}
    topic_before = (lib.root / "topics" / "综述.md").read_bytes()

    res = mt.apply_delete(ctx, plan)

    # R38：台账改 excluded，重跑同一来源不再入库
    row = ctx.state.ledger_get("a" * 64)
    assert row is not None and row.outcome == "excluded" and row.citekey == X
    other = ctx.state.ledger_get("b" * 64)
    assert other is not None and other.outcome == "ingested"
    # 性能行：X 的两行进回收区，其余保留
    _, kept = read_perf_table(lib)
    assert sorted(r["row_id"] for r in kept) == [f"{X2}#1", f"{SI_CK}#1"]
    side = lib.state_dir / "trash" / res.trash_id / "data" / "performance_removed.csv"
    _, removed = parse_perf_csv(side.read_bytes(), side)
    assert [r["row_id"] for r in removed] == [f"{X}#1", f"{X}#2"]
    assert res.performance_rows_moved == 2
    # related 去掉 X，保留 X-2
    n = read_note(lib.note_path(OTHER), lib.config.note.sections)
    assert n.paper.related == [X2]
    assert read_note(lib.note_path(X2), lib.config.note.sections).paper.related == []
    # topics 不改，只在结果里列出
    assert (lib.root / "topics" / "综述.md").read_bytes() == topic_before
    assert res.topic_refs == {X: ["topics/综述.md"]}


def test_delete_with_si_goes_to_trash(ctx: ServiceContext) -> None:
    lib = ctx.library
    plan = mt.plan_delete(ctx, [SI_CK])
    assert len(plan.items[0].files) == 4  # 笔记、主文件、两个 SI
    mt.apply_delete(ctx, plan)
    assert not lib.files_of(SI_CK)
    assert not list(lib.papers_dir.glob(f"{SI_CK}*"))


def test_delete_requires_confirmation_above_five(ctx: ServiceContext) -> None:
    lib = ctx.library
    cks = lib.list_citekeys()
    five = mt.plan_delete(ctx, cks[:5])
    assert five.needs_confirmation is False
    six = mt.plan_delete(ctx, cks[:6])
    assert six.needs_confirmation is True
    before = _tree_hash(lib.root)
    with pytest.raises(PaperNestError) as ei:
        mt.apply_delete(ctx, six)
    assert ei.value.code == ErrorCode.CONFIRMATION_REQUIRED
    assert _tree_hash(lib.root) == before
    res = mt.apply_delete(ctx, six, confirm=True)
    assert len(res.deleted) == 6
    assert len(lib.list_citekeys()) == len(cks) - 6


def test_delete_unknown_and_empty(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as ei:
        mt.plan_delete(ctx, ["2099-Nature-Missing-Paper"])
    assert ei.value.code == ErrorCode.CITEKEY_NOT_FOUND
    with pytest.raises(PaperNestError) as ei2:
        mt.plan_delete(ctx, [])
    assert ei2.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError) as ei3:
        mt.plan_delete(ctx, ["../evil"])
    assert ei3.value.code == ErrorCode.CITEKEY_INVALID


def test_delete_stale_plan_is_rejected(ctx: ServiceContext) -> None:
    plan = mt.plan_delete(ctx, [X])
    ctx.library.atomic_write(ctx.library.root / "text" / f"{X}.txt", "变了")
    ctx.library.atomic_write(ctx.library.papers_dir / f"{X}_SI.pdf", b"%PDF-new-si")
    with pytest.raises(PaperNestError) as ei:
        mt.apply_delete(ctx, plan)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert ctx.library.note_path(X).is_file()


# ---- 故障注入：第 k 步抛错后库与操作前逐字节一致 ----


def _inject(ctx: ServiceContext, k: int) -> None:
    def hook(step: int, label: str) -> None:
        if step == k:
            raise RuntimeError(f"注入故障 @{k} {label}")

    ctx.library.fault_hook = hook


def test_delete_fault_injection_rolls_back_byte_identical(small_lib_path: Path) -> None:
    seeded = ServiceContext.open(small_lib_path)
    _seed(seeded)
    seeded.close()  # 关掉再复制，保证 state.db 完整落盘

    counted: list[int] = []
    c0 = _fresh(small_lib_path.parent / "lib_count", small_lib_path)
    try:
        c0.library.fault_hook = lambda k, _l: counted.append(k)
        mt.apply_delete(c0, mt.plan_delete(c0, [X, SI_CK]))
    finally:
        c0.close()
    total = len(counted)  # 含 k == 步数 的"完成前"
    assert total >= 8

    for k in range(total):
        c = _fresh(small_lib_path.parent / f"lib_k{k}", small_lib_path)
        try:
            before_tree = _tree_hash(c.library.root)
            before_ledger = _ledger(c)
            plan = mt.plan_delete(c, [X, SI_CK])
            _inject(c, k)
            with pytest.raises(RuntimeError):
                mt.apply_delete(c, plan)
            c.library.fault_hook = None
            assert _tree_hash(c.library.root) == before_tree, f"k={k}"
            assert _ledger(c) == before_ledger, f"k={k}"
            # 回收区只允许留下回滚产物，不能留下操作本身的回收目录
            assert all("-rollback" in d.name for d in _trash_dirs(c)), f"k={k}"
            assert not list(c.library.root.rglob("*.tmp"))
            assert not list(c.library.root.rglob("*.bak"))
        finally:
            c.close()


def _fresh(dest: Path, src_lib: Path) -> ServiceContext:
    """用 src_lib 当前（已播种）内容复制出一个全新的库。"""
    shutil.copytree(src_lib, dest)
    return ServiceContext.open(dest)


def test_delete_fault_leaves_library_usable(ctx: ServiceContext) -> None:
    plan = mt.plan_delete(ctx, [X])
    _inject(ctx, 3)
    with pytest.raises(RuntimeError):
        mt.apply_delete(ctx, plan)
    ctx.library.fault_hook = None
    mt.apply_delete(ctx, mt.plan_delete(ctx, [X]))  # 重试成功
    assert not ctx.library.files_of(X)


# ---- 7.6 清理 inbox ----


def _fill_inbox(ctx: ServiceContext, n: int) -> None:
    inbox = ctx.library.root / "inbox"
    for i in range(n):
        ctx.library.atomic_write(inbox / f"f{i}.pdf", f"%PDF-{i}".encode())
    ctx.library.atomic_write(inbox / "sub" / "deep.txt", b"deep")
    ctx.library.atomic_write(inbox / ".meta_cache" / "m.json", b"{}")


def test_inbox_clear_goes_to_trash_with_confirmation(ctx: ServiceContext) -> None:
    lib = ctx.library
    _fill_inbox(ctx, 2)  # 4 个文件、含子目录
    plan = mt.plan_clear_inbox(ctx)
    assert plan.needs_confirmation is False
    assert "inbox/sub" in plan.entries and "inbox/sub/deep.txt" in plan.files
    res = mt.apply_clear_inbox(ctx, plan)
    assert list((lib.root / "inbox").iterdir()) == []
    assert res.trash_id is not None
    trash = lib.state_dir / "trash" / res.trash_id
    assert (trash / "inbox" / "sub" / "deep.txt").read_bytes() == b"deep"
    assert (trash / "inbox" / "f0.pdf").is_file()

    # 超过 5 个文件：要确认，没确认就什么都不动
    _fill_inbox(ctx, 5)
    big = mt.plan_clear_inbox(ctx)
    assert big.needs_confirmation is True
    before = _tree_hash(lib.root)
    with pytest.raises(PaperNestError) as ei:
        mt.apply_clear_inbox(ctx, big)
    assert ei.value.code == ErrorCode.CONFIRMATION_REQUIRED
    assert _tree_hash(lib.root) == before
    mt.apply_clear_inbox(ctx, big, confirm=True)
    assert list((lib.root / "inbox").iterdir()) == []


def test_inbox_clear_empty_is_noop(ctx: ServiceContext) -> None:
    res = mt.apply_clear_inbox(ctx, mt.plan_clear_inbox(ctx))
    assert res.trash_id is None and res.moved == []


def test_inbox_clear_fault_injection(ctx: ServiceContext) -> None:
    lib = ctx.library
    _fill_inbox(ctx, 3)
    before = _tree_hash(lib.root)
    for k in range(5):  # 3 个文件 + sub + .meta_cache = 5 步，再加"完成前"
        _inject(ctx, k)
        with pytest.raises(RuntimeError):
            mt.apply_clear_inbox(ctx, mt.plan_clear_inbox(ctx))
        lib.fault_hook = None
        assert _tree_hash(lib.root) == before, f"k={k}"
    _inject(ctx, 5)  # 完成前
    with pytest.raises(RuntimeError):
        mt.apply_clear_inbox(ctx, mt.plan_clear_inbox(ctx))
    lib.fault_hook = None
    assert _tree_hash(lib.root) == before


# ---- 7.7 回收区 ----


def test_list_and_restore_after_delete(ctx: ServiceContext) -> None:
    lib = ctx.library
    before = _tree_hash(lib.root)
    res = mt.apply_delete(ctx, mt.plan_delete(ctx, [X]))
    entries = mt.list_trash(ctx)
    assert [e.trash_id for e in entries] == [res.trash_id]
    assert entries[0].operation == "delete"
    assert f"notes/{X}.md" in entries[0].files

    rp = mt.plan_restore(ctx, res.trash_id)
    assert rp.conflicts == [] and rp.performance_rows == 2
    out = mt.apply_restore(ctx, rp)
    assert out.performance_rows_restored == 2
    assert lib.note_path(X).is_file() and (lib.papers_dir / f"{X}.pdf").is_file()
    _, rows = read_perf_table(lib)
    assert {r["row_id"] for r in rows} >= {f"{X}#1", f"{X}#2"}
    assert not (lib.root / "data" / "performance_removed.csv").exists()
    assert mt.list_trash(ctx) == []
    # 文件内容还原；related 被改过的笔记与性能 CSV 不在比较之列
    after = _tree_hash(lib.root)
    for rel in (f"notes/{X}.md", f"papers/{X}.pdf", f"text/{X}.txt"):
        assert after[rel] == before[rel]


def test_restore_never_overwrites_existing(ctx: ServiceContext) -> None:
    lib = ctx.library
    res = mt.apply_delete(ctx, mt.plan_delete(ctx, [X]))
    lib.atomic_write(lib.text_path(X), "新写的同名文件")
    rp = mt.plan_restore(ctx, res.trash_id)
    assert rp.conflicts == [f"text/{X}.txt"]
    before = _tree_hash(lib.root)
    perf_before = (lib.root / "data" / "performance.csv").read_bytes()
    with pytest.raises(PaperNestError) as ei:
        mt.apply_restore(ctx, rp)
    assert ei.value.code == ErrorCode.FILE_EXISTS
    assert _tree_hash(lib.root) == before
    assert (lib.root / "data" / "performance.csv").read_bytes() == perf_before
    assert lib.text_path(X).read_text(encoding="utf-8") == "新写的同名文件"
    assert [e.trash_id for e in mt.list_trash(ctx)] == [res.trash_id]  # 回收区原样


def test_restore_bad_ids(ctx: ServiceContext) -> None:
    for bad in ("", "..", "a/b", "no-such-entry"):
        with pytest.raises(PaperNestError) as ei:
            mt.plan_restore(ctx, bad)
        assert ei.value.code in {ErrorCode.INVALID_ARGUMENT, ErrorCode.SOURCE_MISSING}


def test_no_empty_trash_api() -> None:
    assert not [n for n in dir(mt) if "empty" in n.lower() and "trash" in n.lower()]


# ---- 共用积木 ----


def test_rewrite_wikilinks_matches_whole_citekey_only() -> None:
    text = "[[X]] [[X-2]] [[X|别名]] [[X#小节]] [[ X ]] [[Y]] X-2 纯文本 X"
    out = mt.rewrite_wikilinks(text, {"X": "Z"})
    assert out == "[[Z]] [[X-2]] [[Z|别名]] [[Z#小节]] [[ Z ]] [[Y]] X-2 纯文本 X"


def test_gbk_performance_csv_reports_note_invalid(ctx: ServiceContext) -> None:
    """维护操作读到非 UTF-8 的 performance.csv 时报 note_invalid，不静默替换。"""
    (ctx.library.root / "data" / "performance.csv").write_bytes(
        "citekey,row_id,notes\n张,张#1,中文备注\n".encode("gbk")
    )
    with pytest.raises(PaperNestError) as ei:
        mt.plan_delete(ctx, [X])
    assert ei.value.code == ErrorCode.NOTE_INVALID
