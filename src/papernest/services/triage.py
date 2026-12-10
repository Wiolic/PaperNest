"""收件"新入库待过目"（10c 规格第 2.3 节）。

只在入库提交成功时登记（`ingest_commit.apply_finalized`，网页入库与审核里"照常入库"
都经过它）；旧库已有的文献不补行。"稍后"只是界面跳到下一条，不改数据。
"""

from __future__ import annotations

from pydantic import BaseModel

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.context import ServiceContext


class TriageItem(BaseModel):
    citekey: str
    added_at: str
    title: str
    year: int | None = None
    journal: str | None = None
    tags: list[str] = []


def record_ingested(ctx: ServiceContext, citekey: str) -> None:
    ctx.state.triage_add(citekey)


def list_triage(ctx: ServiceContext) -> list[TriageItem]:
    """未清除的，新的在前；笔记已不在库里的行跳过（删除时本应连带删行，这里兜底）。"""
    rows = ctx.state.triage_list()
    if rows:
        ctx.index.sync()  # 新入库的笔记可能还没进索引
    out: list[TriageItem] = []
    for row in rows:
        paper = ctx.index.get(row.citekey)
        if paper is None:
            continue
        out.append(
            TriageItem(
                citekey=row.citekey,
                added_at=row.added_at,
                title=paper.title,
                year=paper.year,
                journal=paper.journal,
                tags=paper.tags,
            )
        )
    return out


def _set(ctx: ServiceContext, citekey: str, cleared: bool) -> None:
    if not ctx.state.triage_set_cleared(citekey, cleared):
        raise PaperNestError(
            ErrorCode.NOT_FOUND, f"这篇不在待过目列表里：{citekey}", {"citekey": citekey}
        )


def clear_triage(ctx: ServiceContext, citekey: str) -> None:
    """ "通过"。"""
    _set(ctx, citekey, True)


def restore_triage(ctx: ServiceContext, citekey: str) -> None:
    """撤销"通过"。"""
    _set(ctx, citekey, False)
