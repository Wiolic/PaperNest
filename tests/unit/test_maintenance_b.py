"""services/maintenance B 段：改名、换期刊缩写、合并、表征方法归一（规格 07 第 7.2–7.5 节）。

数据全为虚构；故障注入沿用 A 段的做法（库内容逐字节一致，.papernest 另行断言台账）。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.note_io import read_note
from papernest.core.vocab import Vocab
from papernest.services import doctor
from papernest.services import maintenance as mt
from papernest.services.context import ServiceContext
from papernest.services.papers import PaperSelection
from papernest.services.performance import read_perf_table

from .test_maintenance import (
    OTHER,
    SI_CK,
    X2,
    X,
    _fresh,
    _inject,
    _ledger,
    _seed,
    _trash_dirs,
    _tree_hash,
)

NEW = "2022-Nature-Hybrid-Membrane-Redesign"


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    _seed(c)
    # 让 OTHER 的正文与 X 的兄弟都引用 X 与 X-2，检验整词匹配
    note = read_note(c.library.note_path(OTHER), c.library.config.note.sections)
    sections = [
        s.model_copy(
            update={"content": s.content + f"\n参见 [[{X}]]、[[{X2}#结论]]、[[{X}|别名]]。"}
        )
        if i == 0
        else s
        for i, s in enumerate(note.sections)
    ]
    c.library.atomic_write(
        c.library.note_path(OTHER), mt.dump_note(note.model_copy(update={"sections": sections}))
    )
    c.index.sync()
    yield c
    c.close()


def _note(ctx: ServiceContext, ck: str):  # noqa: ANN202
    return read_note(ctx.library.note_path(ck), ctx.library.config.note.sections)


def _all_text(ctx: ServiceContext, ck: str) -> str:
    n = _note(ctx, ck)
    return n.body_markdown()


# ---- 7.2 改名 ----


def test_rename_updates_every_location(ctx: ServiceContext) -> None:
    lib = ctx.library
    plan = mt.plan_rename(ctx, X, NEW)
    assert {m.src for m in plan.renames[0].moves} == {
        f"notes/{X}.md",
        f"papers/{X}.pdf",
        f"text/{X}.txt",
    }
    res = mt.apply_rename(ctx, plan)
    assert res.renamed == [mt.RenamePair(old=X, new=NEW)]

    assert not lib.files_of(X)
    assert [p.name for p in lib.files_of(NEW)] == [f"{NEW}.md", f"{NEW}.pdf", f"{NEW}.txt"]
    assert _note(ctx, NEW).paper.citekey == NEW
    assert lib.text_path(NEW).read_text(encoding="utf-8") == "全文缓存 X"
    # 台账
    row = ctx.state.ledger_get("a" * 64)
    assert row is not None and row.citekey == NEW and row.outcome == "ingested"
    # 性能行
    _, rows = read_perf_table(lib)
    assert sorted(r["row_id"] for r in rows) == sorted(
        [f"{NEW}#1", f"{NEW}#2", f"{X2}#1", f"{SI_CK}#1"]
    )
    assert {r["citekey"] for r in rows if r["row_id"].startswith(NEW)} == {NEW}
    # related、正文、topics
    assert _note(ctx, OTHER).paper.related == [NEW, X2]
    assert _note(ctx, X2).paper.related == [NEW]
    body = _all_text(ctx, OTHER)
    assert f"[[{NEW}]]" in body and f"[[{NEW}|别名]]" in body and f"[[{X2}#结论]]" in body
    assert f"[[{X}]]" not in body
    assert (lib.root / "topics" / "综述.md").read_text(encoding="utf-8") == (
        f"# 综述\n\n见 [[{NEW}]] 与 [[{X2}|另一篇]]。\n"
    )
    # 索引同步、doctor 无新增悬空
    assert ctx.index.get(NEW) is not None  # type: ignore[attr-defined]
    codes = {i.code for i in doctor.check(ctx).issues}
    assert not codes & {"dangling_related", "dangling_topic_ref", "si_mismatch", "orphan_file"}


def test_rename_moves_si_files_and_si_files_field(ctx: ServiceContext) -> None:
    lib = ctx.library
    new = "2024-ACSNano-Dot-Array-Renamed"
    mt.apply_rename(ctx, mt.plan_rename(ctx, SI_CK, new))
    assert [p.name for p in lib.si_files(new)] == [f"{new}_SI.pdf", f"{new}_SI2.docx"]
    assert _note(ctx, new).paper.si_files == [f"{new}_SI.pdf", f"{new}_SI2.docx"]
    assert not list(lib.papers_dir.glob(f"{SI_CK}*"))


def test_rename_text_replacement_respects_citekey_boundaries(ctx: ServiceContext) -> None:
    """X 改名不能波及 X-2 的引用（X 是 X-2 的前缀）。"""
    lib = ctx.library
    mt.apply_rename(ctx, mt.plan_rename(ctx, X, NEW))
    topic = (lib.root / "topics" / "综述.md").read_text(encoding="utf-8")
    assert f"[[{X2}|另一篇]]" in topic
    assert f"[[{NEW}-2" not in topic
    assert lib.files_of(X2) and not lib.files_of(f"{NEW}-2")
    assert X2 in _note(ctx, OTHER).paper.related
    assert mt.rewrite_wikilinks(f"[[{X2}]] [[{X}]]", {X: NEW}) == f"[[{X2}]] [[{NEW}]]"


def test_rename_collision_and_validation(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as ei:
        mt.plan_rename(ctx, X, X2)
    assert ei.value.code == ErrorCode.CITEKEY_EXISTS
    with pytest.raises(PaperNestError) as ei:  # 大小写不敏感
        mt.plan_rename(ctx, X, X2.lower())
    assert ei.value.code == ErrorCode.CITEKEY_EXISTS
    with pytest.raises(PaperNestError) as ei:
        mt.plan_rename(ctx, X, "bad key")
    assert ei.value.code == ErrorCode.CITEKEY_INVALID
    with pytest.raises(PaperNestError) as ei:
        mt.plan_rename(ctx, "2099-Nature-Missing-Paper", NEW)
    assert ei.value.code == ErrorCode.CITEKEY_NOT_FOUND
    with pytest.raises(PaperNestError) as ei:
        mt.plan_rename(ctx, X, X)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_rename_case_only_is_allowed(ctx: ServiceContext) -> None:
    """只改大小写（Ruo2 → RuO2）：大小写不敏感的冲突检查不能撞上自己。"""
    lib = ctx.library
    head, _, tail = X.rpartition("-")
    new = f"{head}-{tail.upper()}"
    assert new != X and new.casefold() == X.casefold()
    res = mt.apply_rename(ctx, mt.plan_rename(ctx, X, new))
    assert res.renamed == [mt.RenamePair(old=X, new=new)]
    names = sorted(
        p.name for p in lib.notes_dir.iterdir() if p.name.casefold() == f"{X}.md".casefold()
    )
    assert names == [f"{new}.md"]
    assert _note(ctx, new).paper.citekey == new
    assert sorted(p.name for p in lib.files_of(new)) == sorted(
        [f"{new}.md", f"{new}.pdf", f"{new}.txt"]
    )


def test_rename_stale_plan_is_rejected(ctx: ServiceContext) -> None:
    plan = mt.plan_rename(ctx, X, NEW)
    ctx.library.atomic_write(ctx.library.papers_dir / f"{X}_SI.pdf", b"%PDF-new")
    before = _tree_hash(ctx.library.root)
    with pytest.raises(PaperNestError) as ei:
        mt.apply_rename(ctx, plan)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert _tree_hash(ctx.library.root) == before


# ---- 7.3 换期刊缩写 ----


def test_rename_journal_abbr_updates_vocab_and_citekeys(ctx: ServiceContext) -> None:
    lib = ctx.library
    plan = mt.plan_rename_journal_abbr(ctx, "JACS", "JAmChemSoc")
    assert [(i.old, i.new) for i in plan.renames] == [
        ("2021-JACS-Ruthenium-Acid-Stability", "2021-JAmChemSoc-Ruthenium-Acid-Stability"),
        ("2023-JACS-Nickel-Catalyst-Selective", "2023-JAmChemSoc-Nickel-Catalyst-Selective"),
    ]
    assert OTHER in {i.old for i in plan.renames}
    res = mt.apply_rename_journal_abbr(ctx, plan)
    assert res.vocab_changed
    assert ctx.vocab.journal_abbr("Journal of the American Chemical Society") == "JAmChemSoc"
    on_disk = Vocab.load(lib.root / "vocab")
    assert on_disk.journal_abbr("Journal of the American Chemical Society") == "JAmChemSoc"
    assert "2023-JAmChemSoc-Nickel-Catalyst-Selective" in lib.list_citekeys()
    assert not [c for c in lib.list_citekeys() if "-JACS-" in c]
    assert _note(ctx, X2).paper.related == [X]


def test_rename_journal_abbr_errors(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as ei:
        mt.plan_rename_journal_abbr(ctx, "NoSuchAbbr", "Foo")
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError) as ei:
        mt.plan_rename_journal_abbr(ctx, "JACS", "Science")  # 已被占用
    assert ei.value.code == ErrorCode.VOCAB_CONFLICT
    with pytest.raises(PaperNestError) as ei:
        mt.plan_rename_journal_abbr(ctx, "JACS", "bad abbr!")
    assert ei.value.code == ErrorCode.CONFIG_INVALID


def test_journal_abbr_matches_only_second_segment(ctx: ServiceContext) -> None:
    lib = ctx.library
    # 标题里含同样的词不算：第二段才是缩写
    hits = mt._journal_papers(lib, "Nature")
    assert X in hits and "2022-AdvMater-Copper-Silver-Interface" not in hits
    assert all(c.split("-")[1] == "Nature" for c in hits)


# ---- 7.4 合并 ----


def _prepare_merge(ctx: ServiceContext) -> None:
    """winner=X：DOI 缺失、keywords 为空；loser=SI_CK：有 DOI、keywords 与两个 SI。"""
    lib = ctx.library
    n = _note(ctx, X)
    lib.atomic_write(lib.note_path(X), mt.note_bytes_with(n, doi=None, keywords=[]))
    ctx.index.sync()


def test_merge_duplicate_si_references_not_dangling(ctx: ServiceContext) -> None:
    lib = ctx.library
    _prepare_merge(ctx)
    loser_doi = _note(ctx, SI_CK).paper.doi
    loser_kw = _note(ctx, SI_CK).paper.keywords
    plan = mt.plan_merge(ctx, X, SI_CK)
    assert [m.dest for m in plan.si_moves] == [f"papers/{X}_SI.pdf", f"papers/{X}_SI2.docx"]

    res = mt.apply_merge(ctx, plan)

    w = _note(ctx, X).paper
    assert w.doi == loser_doi and w.keywords == loser_kw
    assert w.si_files == [f"{X}_SI.pdf", f"{X}_SI2.docx"]
    assert [p.name for p in lib.si_files(X)] == w.si_files
    assert not lib.files_of(SI_CK)
    trash = lib.state_dir / "trash" / res.trash_id
    assert (trash / "notes" / f"{SI_CK}.md").is_file()
    assert (trash / "papers" / f"{SI_CK}.pdf").is_file()
    assert not list(trash.rglob("*_SI*"))  # SI 并入了 winner，没进回收区
    issues = {i.code for i in doctor.check(ctx).issues}
    assert not issues & {"si_mismatch", "dangling_related", "dangling_topic_ref", "orphan_file"}
    # 台账与性能行改指 winner（row_id 接在 winner 已有行之后）
    row = ctx.state.ledger_get("c" * 64)
    assert row is not None and row.citekey == X
    _, rows = read_perf_table(lib)
    assert f"{X}#3" in {r["row_id"] for r in rows}
    assert not [r for r in rows if r["citekey"] == SI_CK]


def test_merge_appends_si_after_existing_winner_si(ctx: ServiceContext) -> None:
    """winner 已有 SI 时，loser 的 SI 接在后面；winner 自己的字段不被覆盖。"""
    lib = ctx.library
    lib.atomic_write(lib.papers_dir / f"{X}_SI.pdf", b"%PDF-winner-si")
    n = _note(ctx, X)
    lib.atomic_write(lib.note_path(X), mt.note_bytes_with(n, si_files=[f"{X}_SI.pdf"]))
    keep_doi, keep_kw = n.paper.doi, n.paper.keywords
    plan = mt.plan_merge(ctx, X, SI_CK)
    assert plan.doi_from_loser is None and plan.keywords_from_loser is None
    mt.apply_merge(ctx, plan)
    w = _note(ctx, X).paper
    assert w.si_files == [f"{X}_SI.pdf", f"{X}_SI2.pdf", f"{X}_SI3.docx"]
    assert w.doi == keep_doi and w.keywords == keep_kw


def test_merge_rewrites_references_and_drops_self_related(ctx: ServiceContext) -> None:
    lib = ctx.library
    # X2 当 winner、X 当 loser：X2 的 related 本来只有 X，合并后不能指向自己
    plan = mt.plan_merge(ctx, X2, X)
    mt.apply_merge(ctx, plan)
    assert _note(ctx, X2).paper.related == []
    assert _note(ctx, OTHER).paper.related == [X2]  # [X, X2] → 去重
    assert f"[[{X2}]]" in _all_text(ctx, OTHER) and f"[[{X}]]" not in _all_text(ctx, OTHER)
    topic = (lib.root / "topics" / "综述.md").read_text(encoding="utf-8")
    assert f"[[{X}]]" not in topic and f"[[{X2}]]" in topic
    row = ctx.state.ledger_get("a" * 64)
    assert row is not None and row.citekey == X2


def test_merge_validation(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as ei:
        mt.plan_merge(ctx, X, X)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError) as ei:
        mt.plan_merge(ctx, X, "2099-Nature-Missing-Paper")
    assert ei.value.code == ErrorCode.CITEKEY_NOT_FOUND


def test_merge_post_check_failure_rolls_back(
    ctx: ServiceContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepare_merge(ctx)
    plan = mt.plan_merge(ctx, X, SI_CK)
    before_tree = _tree_hash(ctx.library.root)
    before_ledger = _ledger(ctx)
    calls = {"n": 0}

    def fake_issue_keys(_ctx: ServiceContext) -> set[tuple[str, tuple[str, ...], str]]:
        calls["n"] += 1
        return set() if calls["n"] == 1 else {("si_mismatch", (X,), "列出但不存在：boom")}

    monkeypatch.setattr(mt, "_issue_keys", fake_issue_keys)
    with pytest.raises(PaperNestError) as ei:
        mt.apply_merge(ctx, plan)
    assert "已回滚" in ei.value.message
    assert _tree_hash(ctx.library.root) == before_tree
    assert _ledger(ctx) == before_ledger


# ---- 故障注入 ----


def _fault_all_steps(small_lib_path: Path, run) -> None:  # noqa: ANN001
    """run(ctx) 做 plan+apply；在每一步 k 注入故障，库须与操作前逐字节一致。"""
    seeded = ServiceContext.open(small_lib_path)
    _seed(seeded)
    _prepare_merge(seeded)
    seeded.close()

    counted: list[int] = []
    c0 = _fresh(small_lib_path.parent / "lib_count", small_lib_path)
    try:
        plan = run(c0, None)
        c0.library.fault_hook = lambda k, _l: counted.append(k)
        run(c0, plan)
    finally:
        c0.close()
    total = len(counted)
    assert total >= 8

    for k in range(total):
        c = _fresh(small_lib_path.parent / f"lib_k{k}", small_lib_path)
        try:
            before_tree = _tree_hash(c.library.root)
            before_ledger = _ledger(c)
            before_vocab = c.vocab.render_journals()
            plan = run(c, None)
            _inject(c, k)
            with pytest.raises(RuntimeError):
                run(c, plan)
            c.library.fault_hook = None
            assert _tree_hash(c.library.root) == before_tree, f"k={k}"
            assert _ledger(c) == before_ledger, f"k={k}"
            assert c.vocab.render_journals() == before_vocab, f"k={k}"
            assert all("-rollback" in d.name for d in _trash_dirs(c)), f"k={k}"
            assert not list(c.library.root.rglob("*.tmp"))
            assert not list(c.library.root.rglob("*.bak"))
        finally:
            c.close()


def test_rename_fault_injection_rolls_back_byte_identical(small_lib_path: Path) -> None:
    def run(c: ServiceContext, plan: mt.RenamePlan | None) -> mt.RenamePlan | None:
        if plan is None:
            return mt.plan_rename(c, X, NEW)
        mt.apply_rename(c, plan)
        return plan

    _fault_all_steps(small_lib_path, run)


def test_rename_journal_abbr_fault_injection_rolls_back(small_lib_path: Path) -> None:
    def run(c: ServiceContext, plan: mt.RenamePlan | None) -> mt.RenamePlan | None:
        if plan is None:
            return mt.plan_rename_journal_abbr(c, "JACS", "JAmChemSoc")
        mt.apply_rename_journal_abbr(c, plan)
        return plan

    _fault_all_steps(small_lib_path, run)


def test_merge_fault_injection_rolls_back_byte_identical(small_lib_path: Path) -> None:
    def run(c: ServiceContext, plan: mt.MergePlan | None) -> mt.MergePlan | None:
        if plan is None:
            return mt.plan_merge(c, X, SI_CK)
        mt.apply_merge(c, plan)
        return plan

    _fault_all_steps(small_lib_path, run)


def test_rename_fault_leaves_library_usable(ctx: ServiceContext) -> None:
    plan = mt.plan_rename(ctx, X, NEW)
    _inject(ctx, 4)
    with pytest.raises(RuntimeError):
        mt.apply_rename(ctx, plan)
    ctx.library.fault_hook = None
    mt.apply_rename(ctx, mt.plan_rename(ctx, X, NEW))
    assert ctx.library.note_path(NEW).is_file()


# ---- 7.5 表征方法归一 ----


def _set_characterization(
    ctx: ServiceContext, ck: str, mapped: list[str], unmapped: list[str]
) -> None:
    lib = ctx.library
    n = _note(ctx, ck)
    lib.atomic_write(
        lib.note_path(ck),
        mt.note_bytes_with(n, characterization=mapped, characterization_unmapped=unmapped),
    )
    ctx.index.sync()


def test_characterization_prefix_variants_normalized(ctx: ServiceContext) -> None:
    _set_characterization(
        ctx,
        X,
        ["In-Situ raman", "operando-xrd", "ex  situ XPS", "xrd", "XRD"],
        ["Powder XRD", "in situ Raman"],
    )
    plan = mt.plan_normalize_characterization(ctx, PaperSelection(citekeys=[X]))
    assert [e.citekey for e in plan.edits] == [X]
    res = mt.apply_normalize_characterization(ctx, plan)
    assert res.changed == [X]
    p = _note(ctx, X).paper
    # in situ 与 operando 绝不合并；大小写、连字符变体归到规范写法；重复项去掉
    assert p.characterization == ["in situ Raman", "operando XRD", "ex situ XPS", "XRD"]
    assert p.characterization_unmapped == []
    # 再跑一遍什么都不改
    assert mt.plan_normalize_characterization(ctx, PaperSelection(citekeys=[X])).edits == []


def test_unmapped_prefix_not_in_frontmatter(ctx: ServiceContext) -> None:
    lib = ctx.library
    _set_characterization(
        ctx,
        X,
        ["XRD"],
        ["unmapped:FooScope", "in situ BarProbe", "ex situ Raman"],
    )
    _set_characterization(ctx, X2, [], ["FooScope"])
    other_before = lib.note_path(OTHER).read_bytes()
    plan = mt.plan_normalize_characterization(ctx, PaperSelection(citekeys=[X, X2]))
    assert plan.unmapped == {"FooScope": [X, X2], "in situ BarProbe": [X]}
    assert plan.new_candidates == ["FooScope", "BarProbe"]  # 前缀不进词表方法名
    res = mt.apply_normalize_characterization(ctx, plan)

    assert res.unmapped == plan.unmapped and res.candidates_added == plan.new_candidates
    text = lib.note_path(X).read_text(encoding="utf-8")
    assert "unmapped:Foo" not in text  # 旧前缀不再出现在 frontmatter
    p = _note(ctx, X).paper
    assert p.characterization == ["XRD", "ex situ Raman"]  # 映射得上的挪进规范列表
    assert p.characterization_unmapped == ["FooScope", "in situ BarProbe"]  # 原文保留
    assert lib.note_path(OTHER).read_bytes() == other_before  # 没选中的笔记不动
    # 候选以 unreviewed 进词表（内存与磁盘一致，且只登记一次）
    for v in (ctx.vocab, Vocab.load(lib.root / "vocab")):
        cands = {m.name: m.unreviewed for m in v.methods if m.unreviewed}
        assert cands == {"BarProbe": True, "FooScope": True}
    assert ctx.vocab.unreviewed_items()["characterization"] == ["FooScope", "BarProbe"]
    # 索引里没有 unmapped: 前缀
    assert not any("unmapped:" in m for m in _index_methods(ctx))


def _index_methods(ctx: ServiceContext) -> list[str]:
    ctx.index.sync()
    rows = ctx.index._conn.execute(  # type: ignore[attr-defined]
        "SELECT method FROM paper_characterization"
    ).fetchall()
    return [r[0] for r in rows]


def test_normalize_empty_selection_means_whole_library(ctx: ServiceContext) -> None:
    _set_characterization(ctx, X, ["xrd"], [])
    _set_characterization(ctx, X2, ["tem"], [])
    plan = mt.plan_normalize_characterization(ctx, PaperSelection())
    assert {e.citekey for e in plan.edits} == {X, X2}


def test_normalize_stale_plan_rejected(ctx: ServiceContext) -> None:
    _set_characterization(ctx, X, ["xrd"], [])
    plan = mt.plan_normalize_characterization(ctx, PaperSelection(citekeys=[X]))
    _set_characterization(ctx, X, ["tem"], [])
    with pytest.raises(PaperNestError) as ei:
        mt.apply_normalize_characterization(ctx, plan)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_normalize_fault_injection_rolls_back(small_lib_path: Path) -> None:
    seeded = ServiceContext.open(small_lib_path)
    _seed(seeded)
    _set_characterization(seeded, X, ["xrd"], ["FooScope"])
    _set_characterization(seeded, X2, ["tem"], [])
    seeded.close()
    sel = PaperSelection(citekeys=[X, X2])
    for k in range(4):  # 词表 + 词表内存钩子 + 2 篇笔记 → 4 步，再加"完成前"
        c = _fresh(small_lib_path.parent / f"lib_k{k}", small_lib_path)
        try:
            before = _tree_hash(c.library.root)
            plan = mt.plan_normalize_characterization(c, sel)
            _inject(c, k)
            with pytest.raises(RuntimeError):
                mt.apply_normalize_characterization(c, plan)
            c.library.fault_hook = None
            assert _tree_hash(c.library.root) == before, f"k={k}"
            assert not [m for m in c.vocab.methods if m.unreviewed], f"k={k}"
        finally:
            c.close()


def test_rename_syncs_word_cites(ctx: ServiceContext) -> None:
    ctx.state.add_word_cite("c1", [X, OTHER])
    ctx.state.add_word_cite("c2", [OTHER])
    plan = mt.plan_rename(ctx, X, NEW)
    assert plan.word_cites == 1
    assert ctx.state.get_word_cite("c1") == [X, OTHER]  # 预览不写
    res = mt.apply_rename(ctx, plan)
    assert res.word_cites == 1
    assert ctx.state.get_word_cite("c1") == [NEW, OTHER]
    assert ctx.state.get_word_cite("c2") == [OTHER]


def test_merge_syncs_word_cites(ctx: ServiceContext) -> None:
    ctx.state.add_word_cite("c1", [X2, X])
    ctx.state.add_word_cite("c2", [X2])
    plan = mt.plan_merge(ctx, X, X2)
    assert plan.word_cites == 2
    res = mt.apply_merge(ctx, plan)
    assert res.word_cites == 2
    assert ctx.state.get_word_cite("c1") == [X]
    assert ctx.state.get_word_cite("c2") == [X]
