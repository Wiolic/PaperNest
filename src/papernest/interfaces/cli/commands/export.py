"""export bib / ris / xlsx / readable / index / keywords / folder。"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard
from papernest.interfaces.cli.commands._selection import (
    CitekeyOpt,
    JournalOpt,
    KeywordRegexOpt,
    StatusOpt,
    TagOpt,
    TitleRegexOpt,
    TopJournalsOpt,
    YearFromOpt,
    YearToOpt,
    build_selection,
)
from papernest.services.export_ops import (
    ExportKind,
    ExportRequest,
    ExportResult,
    run_export,
)

export_app = typer.Typer(help="导出（只写 exports/，folder 写到指定目录）", no_args_is_help=True)

NameOpt = Annotated[
    str | None, typer.Option("--name", help="导出文件名（不含扩展名），缺省 library")
]


def _render(result: ExportResult) -> str:
    plan = result.folder_plan
    if plan is not None:
        lines = [f"目标：{plan.dest}", f"将复制 {len(plan.items)} 个文件"]
        lines += [f"  {it.citekey}  [{it.kind}] → {it.target}" for it in plan.items]
        lines += [f"  [警告] {w}" for w in plan.warnings]
        if result.applied:
            lines.append(f"已写入 {len(result.paths)} 个文件")
        else:
            lines.append("（预览；加 --apply 写入）")
        return "\n".join(lines)
    lines = [f"已生成 {len(result.paths)} 个文件"]
    lines += [f"  {p}" for p in result.paths]
    return "\n".join(lines)


def _run(
    ctx: typer.Context,
    kind: ExportKind,
    library: Path | None,
    as_json: bool,
    req: ExportRequest,
) -> None:
    with _guard(as_json), _context(ctx, library) as sc:
        result = run_export(sc, kind, req)
        _emit(result, as_json, lambda: _render(result))


@export_app.command("bib")
def export_bib(
    ctx: typer.Context,
    name: NameOpt = None,
    citekey: CitekeyOpt = None,
    tag: TagOpt = None,
    journal: JournalOpt = None,
    top_journals: TopJournalsOpt = False,
    title_regex: TitleRegexOpt = None,
    keyword_regex: KeywordRegexOpt = None,
    year_from: YearFromOpt = None,
    year_to: YearToOpt = None,
    status: StatusOpt = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """导出 BibTeX 到 exports/（同名覆盖）。"""
    sel = build_selection(
        citekey, tag, journal, top_journals, title_regex, keyword_regex, year_from, year_to, status
    )
    _run(ctx, ExportKind.BIB, library, as_json, ExportRequest(selection=sel, name=name))


@export_app.command("ris")
def export_ris(
    ctx: typer.Context,
    name: NameOpt = None,
    citekey: CitekeyOpt = None,
    tag: TagOpt = None,
    journal: JournalOpt = None,
    top_journals: TopJournalsOpt = False,
    title_regex: TitleRegexOpt = None,
    keyword_regex: KeywordRegexOpt = None,
    year_from: YearFromOpt = None,
    year_to: YearToOpt = None,
    status: StatusOpt = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """导出 RIS 到 exports/（同名覆盖）。"""
    sel = build_selection(
        citekey, tag, journal, top_journals, title_regex, keyword_regex, year_from, year_to, status
    )
    _run(ctx, ExportKind.RIS, library, as_json, ExportRequest(selection=sel, name=name))


@export_app.command("xlsx")
def export_xlsx(
    ctx: typer.Context,
    name: NameOpt = None,
    citekey: CitekeyOpt = None,
    tag: TagOpt = None,
    journal: JournalOpt = None,
    top_journals: TopJournalsOpt = False,
    title_regex: TitleRegexOpt = None,
    keyword_regex: KeywordRegexOpt = None,
    year_from: YearFromOpt = None,
    year_to: YearToOpt = None,
    status: StatusOpt = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """导出文献清单 xlsx 到 exports/（同名覆盖）。"""
    sel = build_selection(
        citekey, tag, journal, top_journals, title_regex, keyword_regex, year_from, year_to, status
    )
    _run(ctx, ExportKind.XLSX, library, as_json, ExportRequest(selection=sel, name=name))


@export_app.command("readable")
def export_readable(
    ctx: typer.Context,
    citekey: CitekeyOpt = None,
    tag: TagOpt = None,
    journal: JournalOpt = None,
    top_journals: TopJournalsOpt = False,
    title_regex: TitleRegexOpt = None,
    keyword_regex: KeywordRegexOpt = None,
    year_from: YearFromOpt = None,
    year_to: YearToOpt = None,
    status: StatusOpt = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """把笔记导出成便于阅读的折行版本到 exports/readable/。"""
    sel = build_selection(
        citekey, tag, journal, top_journals, title_regex, keyword_regex, year_from, year_to, status
    )
    _run(ctx, ExportKind.READABLE, library, as_json, ExportRequest(selection=sel))


@export_app.command("index")
def export_index(ctx: typer.Context, library: LibraryOpt = None, as_json: JsonOpt = False) -> None:
    """生成全库 INDEX.md 到 exports/。"""
    _run(ctx, ExportKind.INDEX, library, as_json, ExportRequest())


@export_app.command("keywords")
def export_keywords(
    ctx: typer.Context, library: LibraryOpt = None, as_json: JsonOpt = False
) -> None:
    """生成关键词索引 KEYWORDS.md 到 exports/。"""
    _run(ctx, ExportKind.KEYWORDS, library, as_json, ExportRequest())


@export_app.command("folder")
def export_folder(
    ctx: typer.Context,
    dest: Annotated[Path, typer.Argument(help="目标文件夹（库外，或库内 exports/ 之下）")],
    citekey: CitekeyOpt = None,
    tag: TagOpt = None,
    journal: JournalOpt = None,
    top_journals: TopJournalsOpt = False,
    title_regex: TitleRegexOpt = None,
    keyword_regex: KeywordRegexOpt = None,
    year_from: YearFromOpt = None,
    year_to: YearToOpt = None,
    status: StatusOpt = None,
    apply: Annotated[bool, typer.Option("--apply", help="真正复制；缺省只输出预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """把选中文献的主文件与可读笔记复制到 DEST（必须给筛选条件；缺省只预览）。"""
    sel = build_selection(
        citekey, tag, journal, top_journals, title_regex, keyword_regex, year_from, year_to, status
    )
    req = ExportRequest(selection=sel, dest=str(dest), apply=apply)
    _run(ctx, ExportKind.FOLDER, library, as_json, req)


def register(app: typer.Typer) -> None:
    app.add_typer(export_app, name="export")
