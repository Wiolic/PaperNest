"""perf extract / query（规格 07 第 5、8 节）。extract 缺省预览，`--apply` 才提交抽取。"""

from __future__ import annotations

from typing import Annotated

import typer

from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard
from papernest.interfaces.cli.commands._knowledge import (
    PREVIEW_HINT,
    perf_preview_lines,
    perf_result_lines,
    perf_row_line,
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
from papernest.services.jobs import run_foreground
from papernest.services.knowledge_ops import build_perf_query, preview_performance
from papernest.services.performance import PerfParams, PerfResult, query_performance

perf_app = typer.Typer(help="性能数据（抽取与查询）", no_args_is_help=True)


@perf_app.command("extract")
def perf_extract(
    ctx: typer.Context,
    limit: Annotated[int, typer.Option("--limit", min=1, help="最多处理多少篇")] = 20,
    force: Annotated[bool, typer.Option("--force", help="已有性能数据的也重抽")] = False,
    apply: Annotated[bool, typer.Option("--apply", help="真正抽取；缺省只输出预览")] = False,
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
    """从全文里抽取性能数据写入 performance.csv（每篇一次 LLM 调用；缺省只预览）。"""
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
        params = PerfParams(selection=sel, limit=limit, force=force)
        if not apply:
            pv = preview_performance(sc, params)
            _emit(pv, as_json, lambda: "\n".join([*perf_preview_lines(pv), PREVIEW_HINT]))
            return
        rec = run_foreground(sc, "performance", params.model_dump(mode="json"), console=not as_json)
        out = (
            "\n".join(perf_result_lines(PerfResult.model_validate(rec.result)))
            if rec.result
            else ""
        )
        _finish(rec, as_json, out)


@perf_app.command("query")
def perf_query(
    ctx: typer.Context,
    test_type: Annotated[
        list[str] | None,
        typer.Option("--test-type", help="half-cell / MEA / full-cell / unknown，可多次"),
    ] = None,
    reaction: Annotated[
        str | None, typer.Option("--reaction", help="反应名（忽略大小写，整串相等）")
    ] = None,
    electrolyte: Annotated[
        str | None, typer.Option("--electrolyte", help="电解质（忽略大小写，子串）")
    ] = None,
    range_: Annotated[
        list[str] | None,
        typer.Option(
            "--range", help="数值范围 列=下限:上限，两端可空，可多次，如 overpotential_mV=:300"
        ),
    ] = None,
    role: Annotated[
        str | None, typer.Option("--role", help="样品角色：main（本文主样品）/ control（对照）")
    ] = None,
    limit: Annotated[int | None, typer.Option("--limit", min=1, help="最多输出多少行")] = None,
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
    """按条件查性能数据（不调 LLM）。"""
    with _guard(as_json), _context(ctx, library) as sc:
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
        query = build_perf_query(
            sel,
            test_types=test_type,
            reaction=reaction,
            electrolyte=electrolyte,
            ranges=range_,
            sample_role=role,
            limit=limit,
        )
        rows = query_performance(sc, query)
        _emit(
            [r.model_dump(mode="json") for r in rows],
            as_json,
            lambda: "\n".join([f"共 {len(rows)} 行", *(perf_row_line(r) for r in rows)]),
        )


def register(app: typer.Typer) -> None:
    app.add_typer(perf_app, name="perf")
