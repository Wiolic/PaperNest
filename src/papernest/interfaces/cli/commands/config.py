"""config：LLM 密钥管理。"""

from __future__ import annotations

import sys

import typer

from papernest.adapters import secrets
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.cli.commands._common import JsonOpt, _emit, _guard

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


def register(app: typer.Typer) -> None:
    app.add_typer(config_app, name="config")
