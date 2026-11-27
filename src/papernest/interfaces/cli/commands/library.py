"""library init / info。"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from papernest.core.library import Library
from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard

library_app = typer.Typer(help="文献库管理", no_args_is_help=True)


@library_app.command("init")
def library_init(
    path: Annotated[Path, typer.Argument(help="新库的目录")],
    name: Annotated[str, typer.Option("--name", help="库的名称")] = "我的文献库",
    as_json: JsonOpt = False,
) -> None:
    """在 <路径> 创建一个空的文献库。"""
    with _guard(as_json):
        lib = Library.create(path, name)
        info = {"root": str(lib.root.resolve()), "name": lib.config.library.name}
        _emit(info, as_json, lambda: f"已创建文献库「{info['name']}」：{info['root']}")


@library_app.command("info")
def library_info(ctx: typer.Context, library: LibraryOpt = None, as_json: JsonOpt = False) -> None:
    """显示库的基本信息。"""
    with _guard(as_json), _context(ctx, library) as sc:
        lib = sc.library
        info = {
            "root": str(lib.root.resolve()),
            "name": lib.config.library.name,
            "format_version": lib.config.library.format_version,
            "papers": len(lib.list_citekeys()),
            "vocab": {
                "tags": len(sc.vocab.tags),
                "journals": len(sc.vocab.journals),
                "characterization": len(sc.vocab.methods),
            },
        }

        def text() -> str:
            v = info["vocab"]
            return "\n".join(
                [
                    f"名称：{info['name']}",
                    f"位置：{info['root']}",
                    f"格式版本：{info['format_version']}",
                    f"文献数：{info['papers']}",
                    f"词表：标签 {v['tags']}、期刊 {v['journals']}、"
                    f"表征方法 {v['characterization']}",
                ]
            )

        _emit(info, as_json, text)


def register(app: typer.Typer) -> None:
    app.add_typer(library_app, name="library")
