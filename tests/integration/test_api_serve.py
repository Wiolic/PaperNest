from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from typer.testing import CliRunner

from papernest.core.library import load_user_config, save_user_config
from papernest.interfaces.cli.commands import serve as serve_module
from papernest.interfaces.cli.main import app as cli_app

runner = CliRunner()


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """替掉 uvicorn.run 与开浏览器，记下它们收到的参数。"""
    import uvicorn

    got: dict[str, Any] = {"opened": []}

    def fake_run(app: FastAPI, **kw: Any) -> None:
        got["app"] = app
        got["run"] = kw
        app.state.ctx.close()
        app.state.runner.shutdown(wait=False)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.setattr(serve_module, "_open_browser", lambda url: got["opened"].append(url))
    return got


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_serve_starts_with_token_url(small_lib_path: Path, captured: dict[str, Any]) -> None:
    port = _free_port()
    res = runner.invoke(
        cli_app, ["serve", "--library", str(small_lib_path), "--port", str(port), "--no-browser"]
    )
    assert res.exit_code == 0, res.output
    token = captured["app"].state.token
    assert len(token) >= 32
    assert f"http://127.0.0.1:{port}/#token={token}" in res.output
    assert captured["run"]["host"] == "127.0.0.1" and captured["run"]["port"] == port
    assert captured["app"].state.port == port
    assert captured["opened"] == []
    assert load_user_config().recent_libraries[0] == str(small_lib_path.resolve())


def test_serve_opens_browser_by_default_and_respects_config(
    small_lib_path: Path, captured: dict[str, Any]
) -> None:
    port = _free_port()
    res = runner.invoke(cli_app, ["serve", "--library", str(small_lib_path), "--port", str(port)])
    assert res.exit_code == 0, res.output
    assert len(captured["opened"]) == 1 and f":{port}/#token=" in captured["opened"][0]

    cfg = load_user_config()
    cfg.serve.open_browser = False
    save_user_config(cfg)
    captured["opened"].clear()
    res = runner.invoke(cli_app, ["serve", "--library", str(small_lib_path), "--port", str(port)])
    assert res.exit_code == 0 and captured["opened"] == []


def test_serve_default_port_from_user_config(
    small_lib_path: Path, captured: dict[str, Any]
) -> None:
    port = _free_port()
    cfg = load_user_config()
    cfg.serve.port = port
    save_user_config(cfg)
    res = runner.invoke(cli_app, ["serve", "--library", str(small_lib_path), "--no-browser"])
    assert res.exit_code == 0, res.output
    assert captured["run"]["port"] == port and captured["app"].state.port == port


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.5", "example.com", ""])
def test_serve_rejects_non_loopback_host(
    small_lib_path: Path, captured: dict[str, Any], host: str
) -> None:
    res = runner.invoke(
        cli_app,
        ["serve", "--library", str(small_lib_path), "--host", host, "--port", "8799", "--json"],
    )
    assert res.exit_code == 1
    assert "invalid_argument" in res.output
    assert "run" not in captured


def test_serve_port_in_use(small_lib_path: Path, captured: dict[str, Any]) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        res = runner.invoke(
            cli_app,
            ["serve", "--library", str(small_lib_path), "--port", str(port), "--json"],
        )
    assert res.exit_code == 1
    assert "invalid_argument" in res.output and "已被占用" in res.output
    assert "run" not in captured


def test_serve_missing_library(tmp_path: Path, captured: dict[str, Any]) -> None:
    res = runner.invoke(
        cli_app, ["serve", "--library", str(tmp_path / "nope"), "--port", str(_free_port())]
    )
    assert res.exit_code == 1
    assert "run" not in captured
