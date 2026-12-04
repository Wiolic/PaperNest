"""维护操作的统一请求模型与 plan→apply 胶水（规格 07 第 7、8 节）。

不写新规则：规则都在 maintenance.py。这里只把三入口的请求交给服务；每个 apply 先 plan 再
apply，服务的 apply 会在写锁内重做 plan 并比对，所以这里的两步之间库变了也不会误执行。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from papernest.services import maintenance as mt
from papernest.services.context import ServiceContext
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
)
from papernest.services.papers import PaperSelection


class DeleteRequest(BaseModel):
    citekeys: list[str]
    confirm: bool = False  # 超过 5 篇时必须为 true


class RenameRequest(BaseModel):
    old: str
    new: str


class MergeRequest(BaseModel):
    winner: str
    loser: str


class JournalAbbrRequest(BaseModel):
    old_abbr: str
    new_abbr: str


class NormalizeRequest(BaseModel):
    selection: PaperSelection = Field(default_factory=PaperSelection)  # 空 = 全库


class ClearInboxRequest(BaseModel):
    confirm: bool = False  # 超过 5 个文件时必须为 true


class RestoreRequest(BaseModel):
    trash_id: str


def plan_delete_request(ctx: ServiceContext, req: DeleteRequest) -> DeletePlan:
    return mt.plan_delete(ctx, req.citekeys)


def apply_delete_request(ctx: ServiceContext, req: DeleteRequest) -> DeleteResult:
    return mt.apply_delete(ctx, mt.plan_delete(ctx, req.citekeys), confirm=req.confirm)


def plan_rename_request(ctx: ServiceContext, req: RenameRequest) -> RenamePlan:
    return mt.plan_rename(ctx, req.old, req.new)


def apply_rename_request(ctx: ServiceContext, req: RenameRequest) -> RenameResult:
    return mt.apply_rename(ctx, mt.plan_rename(ctx, req.old, req.new))


def plan_merge_request(ctx: ServiceContext, req: MergeRequest) -> MergePlan:
    return mt.plan_merge(ctx, req.winner, req.loser)


def apply_merge_request(ctx: ServiceContext, req: MergeRequest) -> MergeResult:
    return mt.apply_merge(ctx, mt.plan_merge(ctx, req.winner, req.loser))


def plan_rename_journal_abbr_request(ctx: ServiceContext, req: JournalAbbrRequest) -> RenamePlan:
    return mt.plan_rename_journal_abbr(ctx, req.old_abbr, req.new_abbr)


def apply_rename_journal_abbr_request(ctx: ServiceContext, req: JournalAbbrRequest) -> RenameResult:
    plan = mt.plan_rename_journal_abbr(ctx, req.old_abbr, req.new_abbr)
    return mt.apply_rename_journal_abbr(ctx, plan)


def plan_normalize_characterization_request(
    ctx: ServiceContext, req: NormalizeRequest
) -> NormalizePlan:
    return mt.plan_normalize_characterization(ctx, req.selection)


def apply_normalize_characterization_request(
    ctx: ServiceContext, req: NormalizeRequest
) -> NormalizeResult:
    plan = mt.plan_normalize_characterization(ctx, req.selection)
    return mt.apply_normalize_characterization(ctx, plan)


def plan_clear_inbox_request(ctx: ServiceContext, req: ClearInboxRequest) -> ClearInboxPlan:
    return mt.plan_clear_inbox(ctx)


def apply_clear_inbox_request(ctx: ServiceContext, req: ClearInboxRequest) -> ClearInboxResult:
    return mt.apply_clear_inbox(ctx, mt.plan_clear_inbox(ctx), confirm=req.confirm)


def plan_restore_request(ctx: ServiceContext, req: RestoreRequest) -> RestorePlan:
    return mt.plan_restore(ctx, req.trash_id)


def apply_restore_request(ctx: ServiceContext, req: RestoreRequest) -> RestoreResult:
    return mt.apply_restore(ctx, mt.plan_restore(ctx, req.trash_id))
