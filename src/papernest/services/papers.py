"""文献的列表、查看、检索与文件定位（规格 06 第 2 节）。

入口层（CLI、REST、MCP）只调这里的函数，不直接查 index 或读库文件。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.index import Facets, PaperRow, SearchQuery, SearchResult, SyncReport
from papernest.core.models import Note, Status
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


def facets(ctx: ServiceContext, query: SearchQuery) -> Facets:
    """当前筛选下各标签、期刊、年份、类型、状态的计数（排序与分页忽略）。"""
    ctx.index.sync()
    return ctx.index.facets(query)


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


def snapshot_path(ctx: ServiceContext, citekey: str) -> Path:
    """网页条目的快照 `papers/<ck>.html`；非网页条目或没有 html 报 source_missing（REST 404）。"""
    note = read_note(_require_note(ctx, citekey), ctx.library.config.note.sections)
    main = ctx.library.main_file(citekey)
    if note.paper.entry_type != "webpage" or main is None or main.suffix.lower() != ".html":
        raise PaperNestError(
            ErrorCode.SOURCE_MISSING, f"{citekey} 没有网页快照", {"citekey": citekey}
        )
    return main


class OpenResult(BaseModel):
    opened: str  # 只给文件名，不返回绝对路径


def open_file(
    ctx: ServiceContext, citekey: str, which: Literal["pdf", "note", "si"], si: int | None = None
) -> OpenResult:
    """用系统默认程序打开主文件、笔记或第 si 个 SI；路径一律由 Library 的精确匹配方法给出。

    只在运行本服务的机器上打开；没有对应文件时报 source_missing（与 paper_file_path 一致）。
    """
    if which == "note":
        path = _require_note(ctx, citekey)
    elif which == "si":
        if si is None:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, "which=si 时需要给出 si 序号（从 1 起）"
            )
        path = paper_file_path(ctx, citekey, si=si)
    else:
        path = paper_file_path(ctx, citekey)
    ctx.opener(path)
    return OpenResult(opened=path.name)


def reveal_paper(ctx: ServiceContext, citekey: str) -> OpenResult:
    """在系统文件管理器里打开该篇主文件所在的文件夹；没有主文件时打开笔记所在的文件夹。

    路径只来自 Library 的方法（库内）；不选中文件（选中要另起外部程序，属适配层）。
    """
    note = _require_note(ctx, citekey)
    main = ctx.library.main_file(citekey)
    folder = (main or note).parent
    ctx.opener(folder)
    return OpenResult(opened=folder.name)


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


MAX_REGEX_LEN = 300

NoteBasisName = Literal["fulltext", "abstract", "metadata"]


def parse_note_basis(text: str | None) -> list[NoteBasisName] | None:
    """`abstract,metadata` 形式的逗号分隔值 → 列表；空返回 None，未知值报 INVALID_ARGUMENT。"""
    if text is None or not text.strip():
        return None
    out: list[NoteBasisName] = []
    for part in text.split(","):
        p = part.strip().lower()
        if not p:
            continue
        if p == "fulltext":
            out.append("fulltext")
        elif p == "abstract":
            out.append("abstract")
        elif p == "metadata":
            out.append("metadata")
        else:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                f"未知的笔记来历：{p}（可选 fulltext、abstract、metadata）",
                {"basis": p},
            )
    return out or None


class PaperSelection(BaseModel):
    """多个服务共用的文献选择条件（规格 07 第 1.1 节）；各条件取交集。"""

    citekeys: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)  # 任一命中，大小写不敏感
    journals: list[str] = Field(default_factory=list)  # 经词表归一后比对
    top_journals: bool = False  # 与 journals 互斥
    title_regex: str | None = None
    keyword_regex: str | None = None  # 匹配 title + system + keywords 拼接
    years: tuple[int, int] | None = None
    status: list[Status] = Field(default_factory=list)
    # 笔记来历（10e）：fulltext 匹配全文笔记；空 = 不按来历筛
    note_basis: list[Literal["fulltext", "abstract", "metadata"]] = Field(default_factory=list)

    def is_empty(self) -> bool:
        """没有任何条件（空字符串的正则视为未给）。"""
        return not (
            self.citekeys
            or self.tags
            or self.journals
            or self.top_journals
            or self.title_regex
            or self.keyword_regex
            or self.years
            or self.status
            or self.note_basis
        )


def _compile_user_regex(name: str, pattern: str | None) -> re.Pattern[str] | None:
    if not pattern:
        return None
    if len(pattern) > MAX_REGEX_LEN:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"{name} 过长（上限 {MAX_REGEX_LEN} 字符）",
            {"field": name, "length": len(pattern)},
        )
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as e:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"{name} 不是合法的正则表达式：{e}",
            {"field": name},
        ) from e


def select_papers(ctx: ServiceContext, sel: PaperSelection) -> list[PaperRow]:
    """按选择器挑文献，按 (year, citekey) 排序；正则只匹配索引里的标题、体系、关键词。"""
    if sel.top_journals and sel.journals:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            "top_journals 与 journals 不能同时给出",
            {"journals": sel.journals},
        )
    title_re = _compile_user_regex("title_regex", sel.title_regex)
    kw_re = _compile_user_regex("keyword_regex", sel.keyword_regex)
    if sel.years is not None and sel.years[0] > sel.years[1]:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, "years 的起始年不能大于结束年", {"years": list(sel.years)}
        )
    ctx.index.sync()
    query = SearchQuery(
        journals=sel.journals,
        top_journals_only=sel.top_journals,
        year_from=sel.years[0] if sel.years else None,
        year_to=sel.years[1] if sel.years else None,
        status=sel.status,
        note_basis=sel.note_basis or None,
        limit=10_000_000,
    )
    rows = ctx.index.search(query).items
    wanted_ck = set(sel.citekeys)
    wanted_tags = {t.casefold() for t in sel.tags}
    out: list[PaperRow] = []
    for r in rows:
        if wanted_ck and r.citekey not in wanted_ck:
            continue
        if wanted_tags and not wanted_tags & {t.casefold() for t in r.tags}:
            continue
        if title_re and not title_re.search(r.title):
            continue
        if kw_re and not kw_re.search(" ".join([r.title, r.system, *r.keywords])):
            continue
        out.append(r)
    out.sort(key=lambda r: (r.year if r.year is not None else 0, r.citekey))
    return out
