"""收件"入库失败"的两个操作（10c 规格第 5.3 节第 4 段约定）：重试、移到回收区。

失败条目的键是入库台账里 `outcome=error` 那行的 sha256。源文件按 sha256 在库的 inbox/ 里找
（台账不记路径）；库外拖入的文件不在 inbox 里，重试时报"源文件已不在收件夹"。
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import sha256_file
from papernest.core.state import LedgerEntry
from papernest.services.context import ServiceContext
from papernest.services.ingest_plan import IngestParams, IngestPlan, list_inbox, plan_ingest


class DiscardErrorPlan(BaseModel):
    sha256: str
    original_name: str
    file: str | None  # 找到的源文件（相对库根，正斜杠）；None = 已不在 inbox，只删台账


class DiscardErrorResult(BaseModel):
    sha256: str
    trashed: str | None  # 移进的回收目录（相对库根）；没有文件时为 None


def _error_row(ctx: ServiceContext, sha256: str) -> LedgerEntry:
    row = ctx.state.ledger_get(sha256)
    if row is None or row.outcome != "error":
        raise PaperNestError(
            ErrorCode.NOT_FOUND, "这条入库失败记录已不存在（可能已重试成功）", {"sha256": sha256}
        )
    return row


def find_error_source(ctx: ServiceContext, sha256: str) -> Path | None:
    """在 inbox/ 里按内容找源文件；同名优先，免得每个文件都算一遍 sha256。"""
    row = _error_row(ctx, sha256)
    inbox = ctx.library.root / "inbox"
    files = [inbox / f.path for f in list_inbox(ctx)]
    files.sort(key=lambda p: p.name != row.original_name)
    for p in files:
        try:
            if sha256_file(p) == sha256:
                return p
        except OSError:
            continue
    return None


def _missing(row: LedgerEntry) -> PaperNestError:
    return PaperNestError(
        ErrorCode.SOURCE_MISSING,
        f"源文件已不在收件夹：{row.original_name}",
        {"sha256": row.sha256, "original_name": row.original_name},
    )


def plan_retry_error(ctx: ServiceContext, sha256: str) -> IngestPlan:
    """重试 = 只对这一个源文件重新入库；返回入库预览，确认后由入口层提交 ingest 任务。"""
    row = _error_row(ctx, sha256)
    src = find_error_source(ctx, sha256)
    if src is None:
        raise _missing(row)
    return plan_ingest(ctx, IngestParams(sources=[src]))


def plan_discard_error(ctx: ServiceContext, sha256: str) -> DiscardErrorPlan:
    row = _error_row(ctx, sha256)
    src = find_error_source(ctx, sha256)
    rel = src.relative_to(ctx.library.root).as_posix() if src is not None else None
    return DiscardErrorPlan(sha256=sha256, original_name=row.original_name, file=rel)


def apply_discard_error(ctx: ServiceContext, sha256: str) -> DiscardErrorResult:
    """源文件（若还在 inbox）进回收区，删掉台账这一行，条目从收件消失。"""
    _error_row(ctx, sha256)
    src = find_error_source(ctx, sha256)
    trashed: str | None = None
    if src is not None:
        target = ctx.library.trash([src], "inbox-error")
        trashed = target.relative_to(ctx.library.root).as_posix()
    ctx.state.ledger_delete(sha256)
    return DiscardErrorResult(sha256=sha256, trashed=trashed)
