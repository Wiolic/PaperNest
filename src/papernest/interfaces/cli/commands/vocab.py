"""vocab show / set：词表（tags、journals、characterization）。"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from papernest.interfaces.cli.commands._common import (
    JsonOpt,
    LibraryOpt,
    _context,
    _emit,
    _guard,
    _read_input_file,
    render_text_change,
)
from papernest.services import settings

vocab_app = typer.Typer(help="词表", no_args_is_help=True)


@vocab_app.command("show")
def vocab_show(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="tags | journals | characterization")],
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
    name: Annotated[str, typer.Argument(help="tags | journals | characterization")],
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


def register(app: typer.Typer) -> None:
    app.add_typer(vocab_app, name="vocab")
