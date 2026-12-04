"""services/maintenance_ops：请求模型与 plan→apply 胶水。plan 不改库，apply 生效。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services import maintenance as mt
from papernest.services import maintenance_ops as ops
from papernest.services.context import ServiceContext
from papernest.services.papers import PaperSelection
from tests.helpers.maint import NEW, OTHER, X2, X, note_citekeys, put_inbox, set_characterization
from tests.helpers.mcp_env import library_digest


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    yield c
    c.close()


def test_delete_plan_changes_nothing_then_apply(ctx: ServiceContext) -> None:
    root = ctx.library.root
    before = library_digest(root)
    req = ops.DeleteRequest(citekeys=[OTHER])
    plan = ops.plan_delete_request(ctx, req)
    assert plan.citekeys == [OTHER] and not plan.needs_confirmation
    assert library_digest(root) == before
    res = ops.apply_delete_request(ctx, req)
    assert res.deleted == [OTHER] and res.trash_id
    assert not (root / "notes" / f"{OTHER}.md").exists()


def test_delete_over_threshold_needs_confirm(ctx: ServiceContext) -> None:
    root = ctx.library.root
    cks = note_citekeys(root)[:6]
    plan = ops.plan_delete_request(ctx, ops.DeleteRequest(citekeys=cks))
    assert plan.needs_confirmation
    before = library_digest(root)
    with pytest.raises(PaperNestError) as e:
        ops.apply_delete_request(ctx, ops.DeleteRequest(citekeys=cks))
    assert e.value.code == ErrorCode.CONFIRMATION_REQUIRED
    assert library_digest(root) == before
    res = ops.apply_delete_request(ctx, ops.DeleteRequest(citekeys=cks, confirm=True))
    assert sorted(res.deleted) == sorted(cks)
    assert all(not (root / "notes" / f"{c}.md").exists() for c in cks)


def test_rename_plan_then_apply(ctx: ServiceContext) -> None:
    root = ctx.library.root
    before = library_digest(root)
    req = ops.RenameRequest(old=X, new=NEW)
    plan = ops.plan_rename_request(ctx, req)
    assert [(r.old, r.new) for r in plan.renames] == [(X, NEW)]
    assert library_digest(root) == before
    res = ops.apply_rename_request(ctx, req)
    assert [(p.old, p.new) for p in res.renamed] == [(X, NEW)]
    assert (root / "notes" / f"{NEW}.md").is_file() and not (root / "notes" / f"{X}.md").exists()
    assert (root / "notes" / f"{X2}.md").is_file()  # 兄弟不受影响


def test_rename_collision_errors(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as e:
        ops.plan_rename_request(ctx, ops.RenameRequest(old=X, new=X2))
    assert e.value.code == ErrorCode.CITEKEY_EXISTS


def test_merge_plan_then_apply(ctx: ServiceContext) -> None:
    root = ctx.library.root
    before = library_digest(root)
    req = ops.MergeRequest(winner=X, loser=X2)
    plan = ops.plan_merge_request(ctx, req)
    assert plan.winner == X and plan.loser == X2
    assert library_digest(root) == before
    res = ops.apply_merge_request(ctx, req)
    assert res.winner == X and res.loser == X2 and res.trash_id
    assert not (root / "notes" / f"{X2}.md").exists() and (root / "notes" / f"{X}.md").is_file()


def test_journal_abbr_plan_then_apply(ctx: ServiceContext) -> None:
    root = ctx.library.root
    before = library_digest(root)
    req = ops.JournalAbbrRequest(old_abbr="JACS", new_abbr="JAmChemSoc")
    plan = ops.plan_rename_journal_abbr_request(ctx, req)
    assert plan.vocab is not None and plan.renames
    assert library_digest(root) == before
    res = ops.apply_rename_journal_abbr_request(ctx, req)
    assert res.vocab_changed
    assert (root / "notes" / "2023-JAmChemSoc-Nickel-Catalyst-Selective.md").is_file()
    assert not (root / "notes" / f"{OTHER}.md").exists()


def test_normalize_plan_then_apply(small_lib_path: Path) -> None:
    set_characterization(small_lib_path, X, ["xrd", "In-Situ raman"], [])
    ctx = ServiceContext.open(small_lib_path)
    try:
        before = library_digest(small_lib_path)
        req = ops.NormalizeRequest(selection=PaperSelection(citekeys=[X]))
        plan = ops.plan_normalize_characterization_request(ctx, req)
        assert [e.citekey for e in plan.edits] == [X]
        assert library_digest(small_lib_path) == before
        res = ops.apply_normalize_characterization_request(ctx, req)
        assert res.changed == [X]
        assert library_digest(small_lib_path) != before
        # 默认请求 = 空选择器 = 全库，已归一后无事可做
        again = ops.plan_normalize_characterization_request(ctx, ops.NormalizeRequest())
        assert again.edits == []
    finally:
        ctx.close()


def test_clear_inbox_plan_then_apply_with_confirm(ctx: ServiceContext) -> None:
    root = ctx.library.root
    put_inbox(root, 6)
    before = library_digest(root)
    plan = ops.plan_clear_inbox_request(ctx, ops.ClearInboxRequest())
    assert plan.needs_confirmation and len(plan.files) == 6
    assert library_digest(root) == before
    with pytest.raises(PaperNestError) as e:
        ops.apply_clear_inbox_request(ctx, ops.ClearInboxRequest())
    assert e.value.code == ErrorCode.CONFIRMATION_REQUIRED
    assert library_digest(root) == before
    res = ops.apply_clear_inbox_request(ctx, ops.ClearInboxRequest(confirm=True))
    assert res.trash_id and len(res.moved) == 6
    assert not list((root / "inbox").glob("*.pdf"))


def test_restore_plan_then_apply(ctx: ServiceContext) -> None:
    root = ctx.library.root
    res = ops.apply_delete_request(ctx, ops.DeleteRequest(citekeys=[OTHER]))
    entries = mt.list_trash(ctx)
    assert [e.trash_id for e in entries] == [res.trash_id]
    before = library_digest(root)
    plan = ops.plan_restore_request(ctx, ops.RestoreRequest(trash_id=res.trash_id))
    assert f"notes/{OTHER}.md" in plan.files and not plan.conflicts
    assert library_digest(root) == before
    out = ops.apply_restore_request(ctx, ops.RestoreRequest(trash_id=res.trash_id))
    assert f"notes/{OTHER}.md" in out.restored
    assert (root / "notes" / f"{OTHER}.md").is_file()
