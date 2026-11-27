"""config：用户级配置与 LLM 密钥管理。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer

from papernest.adapters import secrets
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import (
    Library,
    load_user_config,
    save_user_config,
    user_config_path,
)
from papernest.interfaces.cli.commands._common import JsonOpt, _emit, _guard, _library_root
from papernest.services.context import remember_library

config_app = typer.Typer(help="设置与密钥", no_args_is_help=True)


@config_app.command("set-key")
def config_set_key(as_json: JsonOpt = False) -> None:
    """设置 LLM 密钥：交互式隐藏输入，或从 stdin 读一行；不接受命令行参数。"""
    with _guard(as_json):
        if sys.stdin.isatty():
            value = typer.prompt("LLM API 密钥", hide_input=True)
        else:
            value = sys.stdin.readline()
        value = value.strip()
        if not value:
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "密钥不能为空")
        secrets.set_secret(secrets.LLM_KEY_NAME, value)
        _emit({"ok": True}, as_json, lambda: "密钥已保存到系统密钥库。")


@config_app.command("key-status")
def config_key_status(as_json: JsonOpt = False) -> None:
    """显示密钥来源（env | keyring | none），不输出密钥本身。"""
    with _guard(as_json):
        source = secrets.llm_key_source()
        _emit({"source": source}, as_json, lambda: f"LLM 密钥来源：{source}")


@config_app.command("delete-key")
def config_delete_key(as_json: JsonOpt = False) -> None:
    """从系统密钥库删除 LLM 密钥。"""
    with _guard(as_json):
        secrets.delete_secret(secrets.LLM_KEY_NAME)
        _emit({"ok": True}, as_json, lambda: "已删除系统密钥库中的 LLM 密钥。")


@config_app.command("set-library")
def config_set_library(
    path: Annotated[Path, typer.Argument(help="文献库目录")], as_json: JsonOpt = False
) -> None:
    """设为默认库（先校验确是文献库）。这是写用户配置，不改库，无需 --apply。"""
    with _guard(as_json):
        lib = Library.open(path)
        root = str(lib.root.resolve())
        cfg = load_user_config()
        cfg.default_library = root
        save_user_config(cfg)
        remember_library(lib.root)
        _emit({"default_library": root}, as_json, lambda: f"已将默认库设为：{root}")


@config_app.command("show")
def config_show(ctx: typer.Context, as_json: JsonOpt = False) -> None:
    """显示用户配置文件位置、内容，以及当前解析出的库。"""
    with _guard(as_json):
        cfg = load_user_config()
        try:
            current: str | None = str(_library_root(ctx, None))
        except PaperNestError:
            current = None
        info = {
            "config_path": str(user_config_path()),
            "config": cfg.model_dump(mode="json"),
            "current_library": current,
        }

        def text() -> str:
            recent = "\n".join(f"  - {p}" for p in cfg.recent_libraries) or "  （无）"
            browser = "是" if cfg.serve.open_browser else "否"
            return "\n".join(
                [
                    f"配置文件：{info['config_path']}",
                    f"默认库：{cfg.default_library or '（未设置）'}",
                    f"当前库：{current or '（未解析到）'}",
                    f"最近使用：\n{recent}",
                    f"serve：端口 {cfg.serve.port}，自动打开浏览器 {browser}",
                ]
            )

        _emit(info, as_json, text)


def register(app: typer.Typer) -> None:
    app.add_typer(config_app, name="config")
