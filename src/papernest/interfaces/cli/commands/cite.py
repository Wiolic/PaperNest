"""cite：为一句话或一段文字找可引用的文献（规格 07 第 2、8 节）。

不改库，直接运行；但预计 LLM 调用次数超过 20 时须加 `--yes`，否则退出码 1 且不调 LLM。
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _guard
from papernest.interfaces.cli.commands._knowledge import read_text_arg, split_keywords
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
from papernest.services.citations import CiteResult, format_cite_text
from papernest.services.cite_ops import CiteRequest, prepare_cite
from papernest.services.jobs import run_foreground


def cite(
    ctx: typer.Context,
    text: Annotated[str | None, typer.Argument(help="要找引用的一句话或一段文字")] = None,
    file: Annotated[Path | None, typer.Option("--file", help="从 UTF-8 文本文件读取文字")] = None,
    paragraph: Annotated[
        bool, typer.Option("--paragraph", help="整段模式：先拆成多条论点再逐条找")
    ] = False,
    keywords: Annotated[
        list[str] | None,
        typer.Option("--keywords", help="单句模式的检索关键词（字面短语），可多次，也可逗号分隔"),
    ] = None,
    max_candidates: Annotated[
        int, typer.Option("--max-candidates", min=1, max=200, help="每条论点送判的候选上限")
    ] = 30,
    yes: Annotated[bool, typer.Option("--yes", help="确认预计调用 LLM 超过 20 次的请求")] = False,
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
    """在库里为一句话或一段文字找可引用的文献（support / contradict / unclear）。"""
    with _guard(as_json), _context(ctx, library, "online") as sc:
        body = read_text_arg(text, file, "要引用的文字")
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
        req = CiteRequest(
            text=body,
            mode="paragraph" if paragraph else "sentence",
            keywords=split_keywords(keywords),
            selection=sel,
            max_candidates=max_candidates,
        )
        try:
            params = prepare_cite(sc, req, confirmed=yes)
        except PaperNestError as e:
            if e.code == ErrorCode.CONFIRMATION_REQUIRED:
                raise PaperNestError(e.code, f"{e.message}；加 --yes 确认", e.details) from e
            raise
        rec = run_foreground(sc, "cite", params.model_dump(mode="json"), console=not as_json)
        out = format_cite_text(CiteResult.model_validate(rec.result)) if rec.result else ""
        _finish(rec, as_json, out)


def register(app: typer.Typer) -> None:
    app.command("cite")(cite)
