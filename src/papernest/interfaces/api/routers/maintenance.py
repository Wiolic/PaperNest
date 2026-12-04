"""维护：删除、改名、合并、换期刊缩写、表征方法归一、清理 inbox、回收区（规格 07 第 7、8 节）。

每个操作 plan 只预览、apply 才改库；删除与清理 inbox 超过 5 项时 apply 须带 confirm=true，
否则服务抛 invalid_argument（422），库不动。
"""

from __future__ import annotations

from fastapi import APIRouter

from papernest.interfaces.api.deps import CtxDep
from papernest.services import maintenance as mt
from papernest.services import maintenance_ops as ops
from papernest.services.maintenance import (
    ClearInboxPlan,
    ClearInboxResult,
    DeletePlan,
    DeleteResult,
    MergePlan,
    MergeResult,
    NormalizePlan,
    NormalizeResult,
    RenamePlan,
    RenameResult,
    RestorePlan,
    RestoreResult,
    TrashEntry,
)

router = APIRouter(prefix="/maintenance", tags=["maintenance"])


@router.post("/delete/plan", response_model=DeletePlan)
def delete_plan(body: ops.DeleteRequest, ctx: CtxDep) -> DeletePlan:
    return ops.plan_delete_request(ctx, body)


@router.post("/delete/apply", response_model=DeleteResult)
def delete_apply(body: ops.DeleteRequest, ctx: CtxDep) -> DeleteResult:
    return ops.apply_delete_request(ctx, body)


@router.post("/rename/plan", response_model=RenamePlan)
def rename_plan(body: ops.RenameRequest, ctx: CtxDep) -> RenamePlan:
    return ops.plan_rename_request(ctx, body)


@router.post("/rename/apply", response_model=RenameResult)
def rename_apply(body: ops.RenameRequest, ctx: CtxDep) -> RenameResult:
    return ops.apply_rename_request(ctx, body)


@router.post("/merge/plan", response_model=MergePlan)
def merge_plan(body: ops.MergeRequest, ctx: CtxDep) -> MergePlan:
    return ops.plan_merge_request(ctx, body)


@router.post("/merge/apply", response_model=MergeResult)
def merge_apply(body: ops.MergeRequest, ctx: CtxDep) -> MergeResult:
    return ops.apply_merge_request(ctx, body)


@router.post("/rename-journal-abbr/plan", response_model=RenamePlan)
def journal_abbr_plan(body: ops.JournalAbbrRequest, ctx: CtxDep) -> RenamePlan:
    return ops.plan_rename_journal_abbr_request(ctx, body)


@router.post("/rename-journal-abbr/apply", response_model=RenameResult)
def journal_abbr_apply(body: ops.JournalAbbrRequest, ctx: CtxDep) -> RenameResult:
    return ops.apply_rename_journal_abbr_request(ctx, body)


@router.post("/normalize-characterization/plan", response_model=NormalizePlan)
def normalize_plan(body: ops.NormalizeRequest, ctx: CtxDep) -> NormalizePlan:
    return ops.plan_normalize_characterization_request(ctx, body)


@router.post("/normalize-characterization/apply", response_model=NormalizeResult)
def normalize_apply(body: ops.NormalizeRequest, ctx: CtxDep) -> NormalizeResult:
    return ops.apply_normalize_characterization_request(ctx, body)


@router.post("/clear-inbox/plan", response_model=ClearInboxPlan)
def clear_inbox_plan(body: ops.ClearInboxRequest, ctx: CtxDep) -> ClearInboxPlan:
    return ops.plan_clear_inbox_request(ctx, body)


@router.post("/clear-inbox/apply", response_model=ClearInboxResult)
def clear_inbox_apply(body: ops.ClearInboxRequest, ctx: CtxDep) -> ClearInboxResult:
    return ops.apply_clear_inbox_request(ctx, body)


@router.post("/restore/plan", response_model=RestorePlan)
def restore_plan(body: ops.RestoreRequest, ctx: CtxDep) -> RestorePlan:
    return ops.plan_restore_request(ctx, body)


@router.post("/restore/apply", response_model=RestoreResult)
def restore_apply(body: ops.RestoreRequest, ctx: CtxDep) -> RestoreResult:
    return ops.apply_restore_request(ctx, body)


@router.get("/trash", response_model=list[TrashEntry])
def trash(ctx: CtxDep) -> list[TrashEntry]:
    return mt.list_trash(ctx)
