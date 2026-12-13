"""paper list / show / search / open / enrich / delete / rename / merge。"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer

from papernest.adapters.opener import open_path
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.index import SearchQuery, SearchResult
from papernest.core.models import PaperType, Status
from papernest.interfaces.cli.commands import _maintenance as mrender
from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard
from papernest.interfaces.cli.commands._knowledge import (
    PREVIEW_HINT,
    regen_preview_lines,
    regen_result_lines,
)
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
from papernest.interfaces.cli.commands.ingest import _finish
from papernest.services import attach as attach_service
from papernest.services import enrich as enrich_service
from papernest.services import maintenance_ops as ops
from papernest.services import papers
from papernest.services.jobs import ConsoleJob, run_foreground
from papernest.services.knowledge_ops import preview_regenerate
from papernest.services.regenerate import RegenParams, RegenResult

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
    basis: Annotated[
        str | None,
        typer.Option("--basis", help="笔记来历，逗号分隔：fulltext、abstract、metadata"),
    ] = None,
    sort: Annotated[SortKey, typer.Option("--sort", help="排序")] = SortKey.ADDED_DESC,
    offset: Annotated[int, typer.Option("--offset", min=0)] = 0,
    limit: Annotated[int, typer.Option("--limit", min=1)] = 50,
) -> None:
    """按条件列出文献。"""
    with _guard(as_json), _context(ctx, library) as sc:
        result = papers.list_papers(
            sc,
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
                note_basis=papers.parse_note_basis(basis),
                sort=sort.value,
                offset=offset,
                limit=limit,
            ),
        )
        _emit(result, as_json, lambda: _render_result(result))


def _render_result(result: SearchResult) -> str:
    lines = [f"共 {result.total} 篇（库内 {result.library_total} 篇）"]
    for r in result.items:
        lines.append(f"{r.citekey}  [{r.year or '----'}]  {r.title}")
    return "\n".join(lines)


@paper_app.command("search")
def paper_search(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="检索词")],
    fulltext: Annotated[bool, typer.Option("--fulltext", help="同时检索 text/ 全文缓存")] = False,
    limit: Annotated[int, typer.Option("--limit", min=1)] = 20,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """按相关度检索文献。"""
    with _guard(as_json), _context(ctx, library) as sc:
        result = papers.search_papers(sc, query, include_fulltext=fulltext, limit=limit)
        _emit(result, as_json, lambda: _render_result(result))


@paper_app.command("show")
def paper_show(
    ctx: typer.Context,
    citekey: Annotated[str, typer.Argument(help="文献的 citekey")],
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """显示一篇文献的元数据与笔记正文。"""
    with _guard(as_json), _context(ctx, library) as sc:
        detail = papers.show_paper(sc, citekey)

        def render() -> str:
            p = detail.paper
            lines = [
                f"# {p.title}",
                f"citekey：{p.citekey}",
                f"作者：{'; '.join(p.authors) or '（无）'}",
                f"年份：{p.year or '（无）'}　期刊：{p.journal or '（无）'}",
                f"DOI：{p.doi or '（无）'}",
                f"标签：{', '.join(p.tags) or '（无）'}",
                f"状态：{p.status}　评分：{p.rating or '（无）'}",
            ]
            if detail.body:
                lines += ["", detail.body.rstrip()]
            return "\n".join(lines)

        _emit(detail, as_json, render)


@paper_app.command("open")
def paper_open(
    ctx: typer.Context,
    citekey: Annotated[str, typer.Argument(help="文献的 citekey")],
    si: Annotated[int | None, typer.Option("--si", min=1, help="打开第 N 个 SI（从 1 起）")] = None,
    print_only: Annotated[bool, typer.Option("--print-only", help="只打印路径，不打开")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """用系统默认程序打开主文件或 SI。"""
    with _guard(as_json):
        with _context(ctx, library) as sc:
            path = papers.paper_file_path(sc, citekey, si=si)
            if not print_only:
                sc.opener = open_path
                papers.open_file(sc, citekey, "si" if si is not None else "pdf", si)
        _emit({"path": str(path)}, as_json, lambda: str(path))


@paper_app.command("attach")
def paper_attach(
    ctx: typer.Context,
    citekey: Annotated[str, typer.Argument(help="文献 citekey（必须没有主文件）")],
    pdf: Annotated[Path, typer.Argument(help="本机的 PDF 文件（复制，不移动）")],
    apply: Annotated[bool, typer.Option("--apply", help="真正挂上；缺省只预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """给只有题录的条目挂上 PDF（缺省只预览，--apply 才执行；原文件保留）。"""
    with _guard(as_json), _context(ctx, library, "offline") as sc:
        plan = attach_service.plan_attach_pdf(sc, citekey, pdf)
        result = attach_service.apply_attach_pdf(sc, plan) if apply else None

        def render() -> str:
            lines = [f"{citekey} ← {plan.pdf_name}（{plan.pages} 页，{plan.char_count} 字）"]
            lines += [f"  警告：{w.message}" for w in plan.warnings]
            if result is None:
                lines.append("（预览；加 --apply 挂上）")
            else:
                lines.append(f"已挂上：{result.main_file}")
                if result.review_id:
                    lines.append(
                        f"笔记目前仅据摘要；按全文重写请裁决审核条目 {result.review_id}"
                        "（review resolve --action rewrite）"
                    )
            return "\n".join(lines)

        payload: dict[str, Any] = {"plan": plan.model_dump(mode="json")}
        if result is not None:
            payload["result"] = result.model_dump(mode="json")
        _emit(payload, as_json, render)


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
            do_apply = apply and bool(plan.changes or plan.journal_abbrs)
            result = enrich_service.apply_enrich(sc, plan) if do_apply else None

            def render() -> str:
                lines = [f"可补齐 {len(plan.changes)} 篇，跳过 {len(plan.skipped)} 篇"]
                for c in plan.changes:
                    items = "；".join(f"{k}: {a or '空'} → {b}" for k, (a, b) in c.fields.items())
                    lines.append(f"  {c.citekey}  {items}")
                for sk in plan.skipped:
                    lines.append(f"  [跳过] {sk.citekey}：{sk.reason} {sk.detail}".rstrip())
                if plan.journal_abbrs:
                    lines.append(f"将回填 {len(plan.journal_abbrs)} 个期刊缩写")
                    lines += [f"  {a.journal} → {a.iso_abbr}" for a in plan.journal_abbrs]
                if result is not None:
                    if plan.journal_abbrs:
                        lines.append(f"已回填 {len(result.journal_abbrs)} 个期刊缩写")
                    lines.append(f"已写入 {len(result.written)} 篇，失败 {len(result.failed)} 篇")
                    lines += [f"  [失败] {f.citekey}：{f.detail}" for f in result.failed]
                elif plan.changes or plan.journal_abbrs:
                    lines.append("（预览；加 --apply 写入）")
                return "\n".join(lines)

            payload: dict[str, Any] = {"plan": plan.model_dump(mode="json")}
            if result is not None:
                payload["result"] = result.model_dump(mode="json")
            _emit(payload, as_json, render)


ApplyOpt = Annotated[bool, typer.Option("--apply", help="真正执行；缺省只输出预览")]
YesOpt = Annotated[bool, typer.Option("--yes", help="确认超过 5 项的批量操作（需与 --apply 同用）")]


@paper_app.command("delete")
def paper_delete(
    ctx: typer.Context,
    citekeys: Annotated[list[str], typer.Argument(help="要删除的 citekey")],
    apply: ApplyOpt = False,
    yes: YesOpt = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """删除文献（文件进回收区，可恢复；缺省只预览，--apply 才执行）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        req = ops.DeleteRequest(citekeys=citekeys, confirm=yes)
        plan = ops.plan_delete_request(sc, req)
        if apply and plan.needs_confirmation and not yes:
            if not as_json:  # 预览照常打印，再报错
                typer.echo("\n".join(mrender.delete_lines(plan)))
            raise mrender.need_yes_error("一次删除的文献")
        result = ops.apply_delete_request(sc, req) if apply else None
        mrender.emit_op(
            plan,
            result,
            as_json,
            mrender.delete_lines(plan),
            mrender.delete_result_lines(result) if result else [],
        )


@paper_app.command("rename")
def paper_rename(
    ctx: typer.Context,
    old: Annotated[str, typer.Argument(help="原 citekey")],
    new: Annotated[str, typer.Argument(help="新 citekey")],
    apply: ApplyOpt = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """改 citekey，并同步文件名、引用、台账与性能数据（缺省只预览）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        req = ops.RenameRequest(old=old, new=new)
        plan = ops.plan_rename_request(sc, req)
        result = ops.apply_rename_request(sc, req) if apply else None
        mrender.emit_op(
            plan,
            result,
            as_json,
            mrender.rename_lines(plan),
            mrender.rename_result_lines(result) if result else [],
        )


@paper_app.command("merge")
def paper_merge(
    ctx: typer.Context,
    winner: Annotated[str, typer.Argument(help="保留的 citekey")],
    loser: Annotated[str, typer.Argument(help="被合并掉的 citekey")],
    apply: ApplyOpt = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """把重复的 LOSER 合并进 WINNER（缺省只预览）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        req = ops.MergeRequest(winner=winner, loser=loser)
        plan = ops.plan_merge_request(sc, req)
        result = ops.apply_merge_request(sc, req) if apply else None
        mrender.emit_op(
            plan,
            result,
            as_json,
            mrender.merge_lines(plan),
            mrender.merge_result_lines(result) if result else [],
        )


@paper_app.command("regenerate")
def paper_regenerate(
    ctx: typer.Context,
    include_read: Annotated[
        bool, typer.Option("--include-read", help="status 为 read 的也重写（缺省跳过）")
    ] = False,
    limit: Annotated[int, typer.Option("--limit", min=1, help="最多处理多少篇")] = 20,
    force: Annotated[bool, typer.Option("--force", help='忽略"已是最新"的标记，强制重写')] = False,
    no_si: Annotated[bool, typer.Option("--no-si", help="不把 SI 文字附进输入")] = False,
    apply: ApplyOpt = False,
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
    """用 LLM 重写选中笔记的正文与抽取字段（保护字段不动；缺省只预览，--apply 才执行）。"""
    with _guard(as_json), _context(ctx, library, "online" if apply else "offline") as sc:
        sel = build_selection(
            citekey,
            tag,
            journal,
            top_journals,
            title_regex,
            keyword_regex,
            year_from,
            year_to,
            status,
        )
        params = RegenParams(
            selection=sel, include_read=include_read, limit=limit, force=force, with_si=not no_si
        )
        if not apply:
            pv = preview_regenerate(sc, params)
            _emit(pv, as_json, lambda: "\n".join([*regen_preview_lines(pv), PREVIEW_HINT]))
            return
        rec = run_foreground(sc, "regenerate", params.model_dump(mode="json"), console=not as_json)
        out = (
            "\n".join(regen_result_lines(RegenResult.model_validate(rec.result)))
            if rec.result
            else ""
        )
        _finish(rec, as_json, out)


def register(app: typer.Typer) -> None:
    app.add_typer(paper_app, name="paper")
