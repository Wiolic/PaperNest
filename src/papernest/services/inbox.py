"""把本机文件放进 inbox（MCP 的 inbox_add 用；CLI 与 REST 各有自己的读取方式）。"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.context import ServiceContext
from papernest.services.ingest import add_to_inbox, check_upload_name, max_upload_bytes


class InboxAdded(BaseModel):
    source: str  # 调用方给的本机路径
    inbox: str  # 落在 inbox 里的相对路径，正斜杠
    size: int


def add_local_files(ctx: ServiceContext, paths: list[Path]) -> list[InboxAdded]:
    """复制本机文件进 inbox/。全部检查通过才写盘：要么全进，要么都不进（同 REST 上传）。"""
    if not paths:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "没有给出要放进 inbox 的文件")
    limit = max_upload_bytes(ctx)
    checked: list[tuple[Path, int]] = []
    for p in paths:
        if not p.is_file():
            raise PaperNestError(ErrorCode.SOURCE_MISSING, f"文件不存在：{p}", {"path": str(p)})
        check_upload_name(p.name)
        size = p.stat().st_size
        if size == 0:
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, f"文件是空的：{p.name}")
        if size > limit:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                f"文件超过上限 {limit // (1024 * 1024)} MB：{p.name}",
                {"filename": p.name, "max_upload_mb": limit // (1024 * 1024)},
            )
        checked.append((p, size))
    inbox = ctx.library.root / "inbox"
    out: list[InboxAdded] = []
    for p, size in checked:
        target = add_to_inbox(ctx, p.name, p.read_bytes())
        out.append(InboxAdded(source=str(p), inbox=target.relative_to(inbox).as_posix(), size=size))
    return out
