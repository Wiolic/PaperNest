"""paper list / show / enrich。"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any

import typer

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.index import SearchQuery
from papernest.core.models import PaperType, Status
from papernest.core.note_io import read_note
from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard
from papernest.services import enrich as enrich_service
from papernest.services.jobs import ConsoleJob

paper_app = typer.Typer(help="文献条目", no_args_is_help=True)


class SortKey(StrEnum):
    ADDED_DESC = "added_desc"
    YEAR_DESC = "year_desc"
    TITLE = "title"
    RELEVANCE = "relevance"


@paper_app.command("list")
def paper_list(
    ctx: typer.Context,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
    text: Annotated[
        str | None, typer.Option("--text", help="全文检索（标题、作者、关键词、正文）")
    ] = None,
    fulltext: Annotated[bool, typer.Option("--fulltext", help="同时检索 text/ 全文缓存")] = False,
    tag: Annotated[list[str] | None, typer.Option("--tag", help="含任一标签，可重复")] = None,
    tag_all: Annotated[
        list[str] | None, typer.Option("--tag-all", help="同时含全部标签，可重复")
    ] = None,
    journal: Annotated[list[str] | None, typer.Option("--journal", help="期刊，可重复")] = None,
    top_only: Annotated[bool, typer.Option("--top-only", help="只看顶刊")] = False,
    year_from: Annotated[int | None, typer.Option("--year-from")] = None,
    year_to: Annotated[int | None, typer.Option("--year-to")] = None,
    paper_type: Annotated[
        list[PaperType] | None, typer.Option("--type", help="论文类型，可重复")
    ] = None,
    status: Annotated[
        list[Status] | None, typer.Option("--status", help="阅读状态，可重复")
    ] = None,
    has_pdf: Annotated[
        bool | None, typer.Option("--has-pdf/--no-pdf", help="有 / 无主文件")
    ] = None,
    sort: Annotated[SortKey, typer.Option("--sort", help="排序")] = SortKey.ADDED_DESC,
    offset: Annotated[int, typer.Option("--offset", min=0)] = 0,
    limit: Annotated[int, typer.Option("--limit", min=1)] = 50,
) -> None:
    """按条件列出文献。"""
    with _guard(as_json), _context(ctx, library) as sc:
        sc.index.sync()
        result = sc.index.search(
            SearchQuery(
                text=text,
                include_fulltext=fulltext,
                tags_any=tag or [],
                tags_all=tag_all or [],
                journals=journal or [],
                top_journals_only=top_only,
                year_from=year_from,
                year_to=year_to,
                types=paper_type or [],
                status=status or [],
                has_pdf=has_pdf,
                sort=sort.value,
                offset=offset,
                limit=limit,
            )
        )

        def render() -> str:
            lines = [f"共 {result.total} 篇（库内 {result.library_total} 篇）"]
            for r in result.items:
                lines.append(f"{r.citekey}  [{r.year or '----'}]  {r.title}")
            return "\n".join(lines)

        _emit(result, as_json, render)


@paper_app.command("show")
def paper_show(
    ctx: typer.Context,
    citekey: Annotated[str, typer.Argument(help="文献的 citekey")],
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """显示一篇文献的元数据与笔记正文。"""
    with _guard(as_json), _context(ctx, library) as sc:
        path = sc.library.note_path(citekey)
        if not path.is_file():
            raise PaperNestError(
                ErrorCode.CITEKEY_NOT_FOUND, f"找不到文献：{citekey}", {"citekey": citekey}
            )
        note = read_note(path, sc.library.config.note.sections)

        def render() -> str:
            p = note.paper
            lines = [
                f"# {p.title}",
                f"citekey：{p.citekey}",
                f"作者：{'; '.join(p.authors) or '（无）'}",
                f"年份：{p.year or '（无）'}　期刊：{p.journal or '（无）'}",
                f"DOI：{p.doi or '（无）'}",
                f"标签：{', '.join(p.tags) or '（无）'}",
                f"状态：{p.status}　评分：{p.rating or '（无）'}",
            ]
            body = note.body_markdown()
            if body:
                lines += ["", body.rstrip()]
            return "\n".join(lines)

        _emit(note, as_json, render)


@paper_app.command("enrich")
def paper_enrich(
    ctx: typer.Context,
    citekeys: Annotated[list[str] | None, typer.Argument(help="要补齐的 citekey")] = None,
    all_: Annotated[bool, typer.Option("--all", help="处理全库")] = False,
    find_doi: Annotated[
        bool, typer.Option("--find-doi", help="没有 DOI 的按标题查并补 DOI")
    ] = False,
    overwrite: Annotated[bool, typer.Option("--overwrite", help="覆盖已有的卷期页")] = False,
    apply: Annotated[bool, typer.Option("--apply", help="真正写入；缺省只输出预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """从 Crossref 补齐卷、期、页（先预览，--apply 才写）。"""
    with _guard(as_json):
        if bool(citekeys) == all_:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, "请给出 citekey，或使用 --all（二选一）"
            )
        with _context(ctx, library, "online") as sc, ConsoleJob(quiet=as_json) as job:
            plan = enrich_service.plan_enrich(
                sc, None if all_ else citekeys, find_doi=find_doi, overwrite=overwrite, job=job
            )
            result = enrich_service.apply_enrich(sc, plan) if apply and plan.changes else None

            def render() -> str:
                lines = [f"可补齐 {len(plan.changes)} 篇，跳过 {len(plan.skipped)} 篇"]
                for c in plan.changes:
                    items = "；".join(f"{k}: {a or '空'} → {b}" for k, (a, b) in c.fields.items())
                    lines.append(f"  {c.citekey}  {items}")
                for sk in plan.skipped:
                    lines.append(f"  [跳过] {sk.citekey}：{sk.reason} {sk.detail}".rstrip())
                if result is not None:
                    lines.append(f"已写入 {len(result.written)} 篇，失败 {len(result.failed)} 篇")
                    lines += [f"  [失败] {f.citekey}：{f.detail}" for f in result.failed]
                elif plan.changes:
                    lines.append("（预览；加 --apply 写入）")
                return "\n".join(lines)

            payload: dict[str, Any] = {"plan": plan.model_dump(mode="json")}
            if result is not None:
                payload["result"] = result.model_dump(mode="json")
            _emit(payload, as_json, render)


def register(app: typer.Typer) -> None:
    app.add_typer(paper_app, name="paper")
