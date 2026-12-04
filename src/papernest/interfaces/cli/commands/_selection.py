"""文献选择器的 CLI 选项（规格 07 第 8 节）：一组可复用的 Annotated 别名 + 一个构造函数。

Typer 没有原生参数组，命令把这些别名当形参声明，再把值交给 `build_selection`。
正则合法性、journals 与 top_journals 互斥、年份先后等校验都留给 `select_papers`。
"""

from __future__ import annotations

from typing import Annotated

import typer

from papernest.core.models import Status
from papernest.services.papers import PaperSelection

CitekeyOpt = Annotated[list[str] | None, typer.Option("--citekey", help="按 citekey 选，可多次")]
TagOpt = Annotated[list[str] | None, typer.Option("--tag", help="含任一标签，可多次")]
JournalOpt = Annotated[list[str] | None, typer.Option("--journal", help="期刊，可多次")]
TopJournalsOpt = Annotated[
    bool, typer.Option("--top-journals", help="只选顶刊（与 --journal 互斥）")
]
TitleRegexOpt = Annotated[str | None, typer.Option("--title-regex", help="标题正则（只匹配标题）")]
KeywordRegexOpt = Annotated[
    str | None, typer.Option("--keyword-regex", help="正则，匹配标题 + 体系 + 关键词")
]
YearFromOpt = Annotated[int | None, typer.Option("--year-from", help="起始年份（含）")]
YearToOpt = Annotated[int | None, typer.Option("--year-to", help="截止年份（含）")]
StatusOpt = Annotated[list[Status] | None, typer.Option("--status", help="阅读状态，可多次")]


def build_selection(
    citekey: list[str] | None = None,
    tag: list[str] | None = None,
    journal: list[str] | None = None,
    top_journals: bool = False,
    title_regex: str | None = None,
    keyword_regex: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    status: list[Status] | None = None,
) -> PaperSelection:
    years: tuple[int, int] | None = None
    if year_from is not None or year_to is not None:
        years = (0 if year_from is None else year_from, 9999 if year_to is None else year_to)
    return PaperSelection(
        citekeys=list(citekey or []),
        tags=list(tag or []),
        journals=list(journal or []),
        top_journals=top_journals,
        title_regex=title_regex,
        keyword_regex=keyword_regex,
        years=years,
        status=list(status or []),
    )
