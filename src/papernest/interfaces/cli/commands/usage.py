"""usage：LLM 用量汇总。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

import typer

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard
from papernest.services import settings


def usage(
    ctx: typer.Context,
    since: Annotated[str | None, typer.Option("--since", help="起始日期 YYYY-MM-DD")] = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """LLM 用量汇总。"""
    with _guard(as_json):
        since_dt: datetime | None = None
        if since:
            try:
                since_dt = datetime.strptime(since, "%Y-%m-%d")
            except ValueError as e:
                raise PaperNestError(
                    ErrorCode.INVALID_ARGUMENT, "--since 需要 YYYY-MM-DD 格式"
                ) from e
        with _context(ctx, library) as sc:
            rows = settings.usage_summary(sc, since_dt)

        def render() -> str:
            if not rows:
                return "没有用量记录。"
            lines = ["档位\t模型\t次数\t输入 token\t输出 token"]
            lines += [
                f"{r.tier}\t{r.model}\t{r.calls}\t{r.prompt_tokens}\t{r.completion_tokens}"
                for r in rows
            ]
            return "\n".join(lines)

        _emit([r.model_dump(mode="json") for r in rows], as_json, render)


def register(app: typer.Typer) -> None:
    app.command("usage")(usage)
