from __future__ import annotations

import json
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from papernest.core.errors import PaperNestError
from papernest.core.library import (
    Library,
    load_user_config,
    save_user_config,
    user_config_path,
)
from papernest.core.models import UserConfig
from papernest.interfaces.cli.commands._common import _library_root
from papernest.interfaces.cli.main import app
from papernest.services.context import remember_library, resolve_library_path

runner = CliRunner()


def _run(*args: str) -> tuple[int, str]:
    r = runner.invoke(app, list(args))
    return r.exit_code, r.output


def test_missing_file_is_default() -> None:
    cfg = load_user_config()
    assert cfg == UserConfig()
    assert cfg.serve.port == 8765


def test_legacy_open_browser_silently_dropped() -> None:
    """10e 第 10 节：旧文件里的 serve.open_browser 读入不报错，写回后消失。"""
    p = user_config_path()
    p.parent.mkdir(parents=True)
    p.write_text(
        "recent_libraries = []\n\n[serve]\nport = 9001\nopen_browser = false\n", encoding="utf-8"
    )
    cfg = load_user_config()
    assert cfg.serve.port == 9001 and not hasattr(cfg.serve, "open_browser")
    save_user_config(cfg)
    text = p.read_text(encoding="utf-8")
    assert "open_browser" not in text and "port = 9001" in text
    _code, out = _run("config", "show")
    assert "打开浏览器" not in out and "端口 9001" in out


def test_config_dir_isolated(_isolated_user_config: Path) -> None:
    assert user_config_path().parent == _isolated_user_config


def test_roundtrip() -> None:
    cfg = UserConfig(default_library="D:/x", recent_libraries=["D:/x", "D:/y"])
    cfg.serve.port = 9000
    save_user_config(cfg)
    assert load_user_config() == cfg
    assert b"\r" not in user_config_path().read_bytes()


def test_bad_toml_raises() -> None:
    p = user_config_path()
    p.parent.mkdir(parents=True)
    p.write_text("default_library = [", encoding="utf-8")
    with pytest.raises(PaperNestError) as e:
        load_user_config()
    assert e.value.code == "config_invalid"


def test_resolve_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)
    with pytest.raises(PaperNestError) as e:
        resolve_library_path(None)
    assert e.value.code == "library_not_found" and "set-library" in e.value.message
    save_user_config(UserConfig(default_library=str(tmp_path / "def")))
    assert resolve_library_path(None) == tmp_path / "def"
    monkeypatch.setenv("PAPERNEST_LIBRARY", str(tmp_path / "env"))
    assert resolve_library_path(None) == tmp_path / "env"
    assert resolve_library_path(tmp_path / "exp") == tmp_path / "exp"


def test_local_beats_global(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAPERNEST_LIBRARY", str(tmp_path / "env"))
    ctx = typer.Context(typer.main.get_command(app))
    ctx.obj = {"library": tmp_path / "glob"}
    assert _library_root(ctx, tmp_path / "loc") == tmp_path / "loc"
    assert _library_root(ctx, None) == tmp_path / "glob"
    ctx.obj = {}
    assert _library_root(ctx, None) == tmp_path / "env"


def test_recent_dedup_and_truncate(tmp_path: Path) -> None:
    dirs = [tmp_path / f"l{i}" for i in range(12)]
    for d in dirs:
        d.mkdir()
        remember_library(d)
    recent = load_user_config().recent_libraries
    assert len(recent) == 10
    assert recent[0] == str(dirs[11].resolve())
    remember_library(dirs[5])
    recent = load_user_config().recent_libraries
    assert recent[0] == str(dirs[5].resolve())
    assert len(recent) == 10 and len(set(recent)) == 10


def test_remember_never_raises(tmp_path: Path) -> None:
    p = user_config_path()
    p.parent.mkdir(parents=True)
    p.write_text("[[[", encoding="utf-8")
    remember_library(tmp_path)  # 坏配置也不抛


def test_set_library_rejects_non_library(tmp_path: Path) -> None:
    code, out = _run("config", "set-library", str(tmp_path), "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "library_not_found"
    assert load_user_config().default_library is None


def test_set_library_and_show(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)
    lib = Library.create(tmp_path / "lib", "测试库")
    code, out = _run("config", "show", "--json")
    info = json.loads(out)
    assert code == 0 and info["current_library"] is None
    code, _ = _run("config", "set-library", str(lib.root))
    assert code == 0
    code, out = _run("config", "show", "--json")
    info = json.loads(out)
    assert info["current_library"] == str(lib.root.resolve())
    assert info["config"]["default_library"] == str(lib.root.resolve())
    assert info["config_path"] == str(user_config_path())
    code, out = _run("config", "show")
    assert code == 0 and "默认库" in out
    # 不带 --library，靠默认库
    code, out = _run("library", "info", "--json")
    assert code == 0 and json.loads(out)["name"] == "测试库"


def test_readonly_command_updates_recent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)
    lib = Library.create(tmp_path / "lib", "库")
    assert load_user_config().recent_libraries == []
    code, _ = _run("--library", str(lib.root), "library", "info")
    assert code == 0
    assert load_user_config().recent_libraries == [str(lib.root.resolve())]
