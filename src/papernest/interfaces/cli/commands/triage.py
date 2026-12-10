"""triage list / clear / restore / feed：收件"待过目"与汇总（10c 第 0 段）。"""

from __future__ import annotations

from typing import Annotated

import typer

from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard
from papernest.services import inbox_feed, triage

triage_app = typer.Typer(help="收件：新入库待过目与汇总", no_args_is_help=True)


@triage_app.command("list")
def triage_list(ctx: typer.Context, library: LibraryOpt = None, as_json: JsonOpt = False) -> None:
    """列出新入库、还没"通过"的文献。"""
    with _guard(as_json), _context(ctx, library) as sc:
        items = triage.list_triage(sc)
        _emit(
            [i.model_dump(mode="json") for i in items],
            as_json,
            lambda: (
                "\n".join(f"{i.added_at}  {i.citekey}  {i.title}" for i in items)
                or "没有待过目的文献。"
            ),
        )


@triage_app.command("clear")
def triage_clear(
    ctx: typer.Context,
    citekey: Annotated[str, typer.Argument(help="文献 citekey")],
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """ "通过"：从待过目列表移除。"""
    with _guard(as_json), _context(ctx, library) as sc:
        triage.clear_triage(sc, citekey)
        _emit({"citekey": citekey, "cleared": True}, as_json, lambda: f"已通过：{citekey}")


@triage_app.command("restore")
def triage_restore(
    ctx: typer.Context,
    citekey: Annotated[str, typer.Argument(help="文献 citekey")],
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """撤销"通过"。"""
    with _guard(as_json), _context(ctx, library) as sc:
        triage.restore_triage(sc, citekey)
        _emit({"citekey": citekey, "cleared": False}, as_json, lambda: f"已恢复待过目：{citekey}")


@triage_app.command("feed")
def triage_feed(
    ctx: typer.Context,
    kind: Annotated[
        list[str] | None, typer.Option("--kind", help="new/review/hit/want/error，可多次")
    ] = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """收件汇总：五种来源按时间倒序合成一条。"""
    with _guard(as_json), _context(ctx, library) as sc:
        kinds = set(kind) if kind else None
        bad = sorted((kinds or set()) - inbox_feed.ALL_KINDS)
        if bad:
            raise typer.BadParameter(f"未知类型：{', '.join(bad)}")
        entries = inbox_feed.list_inbox(sc, kinds)  # type: ignore[arg-type]
        counts = inbox_feed.inbox_counts(sc)
        _emit(
            {
                "counts": counts.model_dump(mode="json"),
                "entries": [e.model_dump() for e in entries],
            },
            as_json,
            lambda: (
                "\n".join(
                    f"[{e.kind}] {e.when}  {e.title}" + (f"（{e.sub_kind}）" if e.sub_kind else "")
                    for e in entries
                )
                or "收件是空的。"
            ),
        )


def register(app: typer.Typer) -> None:
    app.add_typer(triage_app, name="triage")
