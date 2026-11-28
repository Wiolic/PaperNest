"""文献的列表、查看、检索与文件定位（规格 06 第 2 节）。

入口层（CLI、REST、MCP）只调这里的函数，不直接查 index 或读库文件。
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.index import SearchQuery, SearchResult, SyncReport
from papernest.core.models import Note
from papernest.core.note_io import read_note
from papernest.services.context import ServiceContext


class PaperDetail(Note):
    """一篇文献：元数据与分节（同 Note）、正文 Markdown、主文件与 SI 文件的绝对路径。"""

    body: str = ""
    main_file: str | None = None
    si_files: list[str] = Field(default_factory=list)


def list_papers(ctx: ServiceContext, query: SearchQuery) -> SearchResult:
    ctx.index.sync()
    return ctx.index.search(query)


def search_papers(
    ctx: ServiceContext, text: str, *, include_fulltext: bool = False, limit: int = 20
) -> SearchResult:
    """按相关度检索；include_fulltext 时同时查 text/ 全文缓存。"""
    ctx.index.sync()
    return ctx.index.search(
        SearchQuery(text=text, include_fulltext=include_fulltext, sort="relevance", limit=limit)
    )


def _require_note(ctx: ServiceContext, citekey: str) -> Path:
    path = ctx.library.note_path(citekey)
    if not path.is_file():
        raise PaperNestError(
            ErrorCode.CITEKEY_NOT_FOUND, f"找不到文献：{citekey}", {"citekey": citekey}
        )
    return path


def show_paper(ctx: ServiceContext, citekey: str) -> PaperDetail:
    path = _require_note(ctx, citekey)
    note = read_note(path, ctx.library.config.note.sections)
    main = ctx.library.main_file(citekey)
    return PaperDetail(
        paper=note.paper,
        sections=note.sections,
        body=note.body_markdown(),
        main_file=str(main) if main else None,
        si_files=[str(p) for p in ctx.library.si_files(citekey)],
    )


def read_note_text(ctx: ServiceContext, citekey: str) -> str:
    """笔记 Markdown 原文（含 front matter）。"""
    path = _require_note(ctx, citekey)
    return path.read_bytes().decode("utf-8-sig")


def paper_file_path(ctx: ServiceContext, citekey: str, *, si: int | None = None) -> Path:
    """主文件（si 为 None）或第 si 个 SI 文件（从 1 起）的路径；不存在报 source_missing。"""
    _require_note(ctx, citekey)
    if si is None:
        main = ctx.library.main_file(citekey)
        if main is None:
            raise PaperNestError(
                ErrorCode.SOURCE_MISSING, f"{citekey} 没有主文件", {"citekey": citekey}
            )
        return main
    if si < 1:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "SI 序号从 1 开始", {"si": si})
    files = ctx.library.si_files(citekey)
    if si > len(files):
        raise PaperNestError(
            ErrorCode.SOURCE_MISSING,
            f"{citekey} 没有第 {si} 个 SI（共 {len(files)} 个）",
            {"citekey": citekey, "si": si, "available": len(files)},
        )
    return files[si - 1]


def paper_file_by_name(ctx: ServiceContext, citekey: str, name: str) -> Path:
    """按文件名取该篇的笔记、主文件或 SI 文件（REST 下载用）。

    只做与已知文件名的精确相等比较：`../x`、绝对路径、别篇文件名都落不到任何一项上，
    一律按 citekey_not_found 处理，不泄露文件是否存在于别处。
    """
    note = _require_note(ctx, citekey)
    allowed: dict[str, Path] = {note.name: note}
    main = ctx.library.main_file(citekey)
    if main is not None:
        allowed[main.name] = main
    for p in ctx.library.si_files(citekey):
        allowed[p.name] = p
    hit = allowed.get(name)
    if hit is None:
        raise PaperNestError(
            ErrorCode.CITEKEY_NOT_FOUND,
            f"{citekey} 下没有名为 {name!r} 的文件",
            {"citekey": citekey, "name": name},
        )
    return hit


def rebuild_index(ctx: ServiceContext) -> SyncReport:
    """丢弃并重建索引（索引是可再生的派生数据，不动笔记与文件）。"""
    return ctx.index.rebuild()
