"""vocab show / set / rename-journal-abbr / normalize-characterization。"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from papernest.interfaces.cli.commands import _maintenance as mrender
from papernest.interfaces.cli.commands._common import (
    JsonOpt,
    LibraryOpt,
    _context,
    _emit,
    _guard,
    _read_input_file,
    render_text_change,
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
from papernest.services import maintenance_ops as ops
from papernest.services import settings

vocab_app = typer.Typer(help="词表", no_args_is_help=True)


@vocab_app.command("show")
def vocab_show(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="tags | journals | characterization | discovery")],
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """显示一个词表文件的内容。"""
    with _guard(as_json), _context(ctx, library) as sc:
        vocab = settings.show_vocab(sc, name)
        _emit(vocab, as_json, lambda: vocab.text)


@vocab_app.command("set")
def vocab_set(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="tags | journals | characterization | discovery")],
    yaml_file: Annotated[Path, typer.Argument(help="新内容所在的 YAML 文件")],
    apply: Annotated[bool, typer.Option("--apply", help="真正写入；缺省只输出差异")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """用文件内容替换词表（先校验并预览差异，--apply 才写）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        text = _read_input_file(yaml_file)
        change = (
            settings.apply_set_vocab(sc, name, text)
            if apply
            else settings.plan_set_vocab(sc, name, text)
        )
        _emit(change, as_json, lambda: render_text_change(change))


@vocab_app.command("rename-journal-abbr")
def vocab_rename_journal_abbr(
    ctx: typer.Context,
    old_abbr: Annotated[str, typer.Argument(help="原期刊缩写")],
    new_abbr: Annotated[str, typer.Argument(help="新期刊缩写")],
    apply: Annotated[bool, typer.Option("--apply", help="真正执行；缺省只输出预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """换期刊缩写：改词表，并给 citekey 里带旧缩写的文献改名（缺省只预览）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        req = ops.JournalAbbrRequest(old_abbr=old_abbr, new_abbr=new_abbr)
        plan = ops.plan_rename_journal_abbr_request(sc, req)
        result = ops.apply_rename_journal_abbr_request(sc, req) if apply else None
        mrender.emit_op(
            plan,
            result,
            as_json,
            mrender.rename_lines(plan),
            mrender.rename_result_lines(result) if result else [],
        )


@vocab_app.command("normalize-characterization")
def vocab_normalize_characterization(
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
    apply: Annotated[bool, typer.Option("--apply", help="真正执行；缺省只输出预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """把选中笔记的表征方法归一到词表写法（不给选择条件即全库；缺省只预览）。"""
    sel = build_selection(
        citekey, tag, journal, top_journals, title_regex, keyword_regex, year_from, year_to, status
    )
    with _guard(as_json), _context(ctx, library) as sc:
        req = ops.NormalizeRequest(selection=sel)
        plan = ops.plan_normalize_characterization_request(sc, req)
        result = ops.apply_normalize_characterization_request(sc, req) if apply else None
        mrender.emit_op(
            plan,
            result,
            as_json,
            mrender.normalize_lines(plan),
            mrender.normalize_result_lines(result) if result else [],
        )


def register(app: typer.Typer) -> None:
    app.add_typer(vocab_app, name="vocab")
