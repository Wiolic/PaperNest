"""acquire autologin 三个子命令、assist --no-autologin、status 的自动登录行（规格 08c 第 6 节）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from papernest.adapters import secrets
from papernest.core.library import user_config_dir
from papernest.interfaces.cli.commands import acquire as cli_acquire
from papernest.interfaces.cli.main import app

runner = CliRunner()
FAKE_USER = "fakeuser-zz9"
FAKE_PW = "fake-pw-Zz!9-never-real"
HOST = "auth.example.edu.cn"
IDP = "https://idp.example.edu.cn/idp"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)


def run(*args: str, lib: Path | None = None) -> tuple[int, str, str]:
    base = ["--library", str(lib)] if lib else []
    r = runner.invoke(app, [*base, *args])
    return r.exit_code, r.stdout, r.stderr


def feed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_acquire, "_read_username", lambda: FAKE_USER)
    monkeypatch.setattr(cli_acquire, "_read_password", lambda: FAKE_PW)


def test_status_initially_unset() -> None:
    code, out, _ = run("acquire", "autologin", "status")
    assert code == 0 and "未启用" in out and "未设置" in out


def test_set_previews_then_applies() -> None:
    code, out, _ = run("acquire", "autologin", "set", "--auth-host", HOST, "--idp", IDP)
    assert code == 0 and "预览" in out and "auth_host" in out
    assert not (user_config_dir() / "config.toml").exists()
    code, out, _ = run("acquire", "autologin", "set", "--auth-host", HOST, "--idp", IDP, "--apply")
    assert code == 0 and "已保存" in out
    code, out, _ = run("acquire", "autologin", "status", "--json")
    doc = json.loads(out)
    assert doc["auth_host"] == HOST and doc["enabled"] is False


def test_set_rejects_bad_value_and_enable_when_incomplete() -> None:
    code, _, err = run("acquire", "autologin", "set", "--auth-host", "https://x.test", "--apply")
    assert code == 1 and "不合法" in err
    code, _, err = run("acquire", "autologin", "set", "--enable", "--apply")
    assert code == 1 and "不能启用" in err
    code, _, err = run("acquire", "autologin", "set", "--submit-mode", "weird")
    assert code == 1


def test_credentials_interactive_never_echoes(monkeypatch: pytest.MonkeyPatch) -> None:
    feed(monkeypatch)
    code, out, err = run("acquire", "autologin", "credentials")
    assert code == 0 and FAKE_USER not in out + err and FAKE_PW not in out + err
    assert secrets.get_institution_credentials() == (FAKE_USER, FAKE_PW)
    code, out, _ = run("acquire", "autologin", "status", "--json")
    doc = json.loads(out)
    assert doc["username_set"] is True and doc["password_set"] is True
    assert FAKE_USER not in out and FAKE_PW not in out


def test_credentials_rejects_positional_args_without_echo(monkeypatch: pytest.MonkeyPatch) -> None:
    feed(monkeypatch)
    code, out, err = run("acquire", "autologin", "credentials", FAKE_USER, FAKE_PW)
    assert code != 0
    assert FAKE_USER not in out + err and FAKE_PW not in out + err
    assert secrets.get_institution_credentials() is None
    code, out, err = run("acquire", "autologin", "credentials", "--password", FAKE_PW)
    assert code != 0 and FAKE_PW not in out + err
    assert secrets.get_institution_credentials() is None


def test_credentials_delete_confirms(monkeypatch: pytest.MonkeyPatch) -> None:
    secrets.set_institution_credentials(FAKE_USER, FAKE_PW)
    r = runner.invoke(app, ["acquire", "autologin", "credentials", "--delete"], input="n\n")
    assert r.exit_code == 1 and secrets.get_institution_credentials() is not None
    r = runner.invoke(app, ["acquire", "autologin", "credentials", "--delete"], input="y\n")
    assert r.exit_code == 0 and secrets.get_institution_credentials() is None
    secrets.set_institution_credentials(FAKE_USER, FAKE_PW)
    code, _, _ = run("acquire", "autologin", "credentials", "--delete", "--yes")
    assert code == 0 and secrets.get_institution_credentials() is None


def test_acquire_status_has_autologin_row(small_lib_path: Path) -> None:
    code, out, _ = run("acquire", "status", lib=small_lib_path)
    assert code == 0 and "自动登录：未配置" in out
    code, out, _ = run("acquire", "status", "--json", lib=small_lib_path)
    assert json.loads(out)["autologin"]["state"] == "unconfigured"


def test_assist_plan_shows_autologin_and_no_autologin_flag(small_lib_path: Path) -> None:
    secrets.set_institution_credentials(FAKE_USER, FAKE_PW)
    run("acquire", "autologin", "set", "--auth-host", HOST, "--idp", IDP, "--enable", "--apply")
    code, out, _ = run("acquire", "assist", "--json", lib=small_lib_path)
    assert code == 0 and json.loads(out)["autologin"] == "ready"
    code, out, _ = run("acquire", "assist", "--no-autologin", "--json", lib=small_lib_path)
    assert code == 0 and json.loads(out)["autologin"] == "off"
    code, out, _ = run("acquire", "assist", lib=small_lib_path)
    assert "自动登录：已就绪" in out
