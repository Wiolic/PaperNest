"""acquire extension pair / status / path、assist --no-extension、status 的扩展行。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from papernest.adapters import secrets
from papernest.interfaces.cli.commands.acquire import assist_plan_lines, assist_result_lines
from papernest.interfaces.cli.main import app
from papernest.services import acquire_extension as ext_svc
from papernest.services.acquire import AcquirePaused
from papernest.services.acquire_assist import (
    AssistItemResult,
    AssistPlan,
    AssistPlanItem,
    AssistResult,
)

runner = CliRunner()


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)


def run(lib: Path, *args: str) -> tuple[int, str, str]:
    r = runner.invoke(app, ["--library", str(lib), *args])
    return r.exit_code, r.stdout, r.stderr


def test_pair_first_time_shows_token_once(small_lib_path: Path) -> None:
    code, out, _ = run(small_lib_path, "acquire", "extension", "pair")
    token = secrets.get_extension_token()
    assert code == 0 and token and token in out and "47615" in out
    assert len(token) >= 32
    code, out, _ = run(small_lib_path, "acquire", "extension", "pair")
    assert code == 0 and "已配对" in out and token not in out  # 之后不再显示


def test_pair_reset_preview_then_apply(small_lib_path: Path) -> None:
    run(small_lib_path, "acquire", "extension", "pair")
    old = secrets.get_extension_token()
    code, out, _ = run(small_lib_path, "acquire", "extension", "pair", "--reset")
    assert code == 0 and "预览" in out and secrets.get_extension_token() == old
    code, out, _ = run(small_lib_path, "acquire", "extension", "pair", "--reset", "--apply")
    new = secrets.get_extension_token()
    assert code == 0 and new and new != old and new in out and old not in out  # type: ignore[operator]


def test_pair_json_keeps_token_out_of_stdout(small_lib_path: Path) -> None:
    code, out, err = run(small_lib_path, "acquire", "extension", "pair", "--json")
    token = secrets.get_extension_token()
    assert code == 0 and token
    assert json.loads(out) == {"paired": True, "port": 47615}
    assert token not in out and token in err  # 令牌另打到 stderr
    for extra in ((), ("--reset",)):
        code, out, err = run(small_lib_path, "acquire", "extension", "pair", "--json", *extra)
        assert code == 0 and token not in out and token not in err
        assert json.loads(out)["paired"] is True


def test_status_command_and_acquire_status_line(small_lib_path: Path) -> None:
    code, out, _ = run(small_lib_path, "acquire", "extension", "status")
    assert code == 0 and "未配对" in out and "47615" in out
    code, out, _ = run(small_lib_path, "acquire", "status")
    assert code == 0 and "扩展：未配对" in out
    run(small_lib_path, "acquire", "extension", "pair")
    code, out, _ = run(small_lib_path, "acquire", "extension", "status", "--json")
    doc = json.loads(out)
    assert doc["paired"] is True and doc["port"] == 47615
    assert secrets.get_extension_token() not in out  # type: ignore[operator]
    code, out, _ = run(small_lib_path, "acquire", "status")
    assert "扩展：已配对" in out
    code, out, _ = run(small_lib_path, "acquire", "status", "--json")
    assert json.loads(out)["extension_paired"] is True


def test_path_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(ext_svc, "extension_dir", lambda candidates=None: None)
    r = runner.invoke(app, ["acquire", "extension", "path"])
    assert r.exit_code == 1 and "找不到扩展目录" in r.stderr
    r = runner.invoke(app, ["acquire", "extension", "path", "--json"])
    assert r.exit_code == 1 and json.loads(r.stdout)["error"]["code"] == "not_found"
    monkeypatch.setattr(ext_svc, "extension_dir", lambda candidates=None: tmp_path)
    r = runner.invoke(app, ["acquire", "extension", "path"])
    assert r.exit_code == 0 and r.stdout.strip() == str(tmp_path)
    r = runner.invoke(app, ["acquire", "extension", "path", "--json"])
    assert json.loads(r.stdout) == {"path": str(tmp_path)}


def test_extension_dir_candidates(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (b / "manifest.json").write_text("{}", "utf-8")
    assert ext_svc.extension_dir([a, b]) == b  # 没有 manifest.json 的目录不算
    assert ext_svc.extension_dir([a]) is None


def test_help_documents_install_steps() -> None:
    r = runner.invoke(app, ["acquire", "extension", "--help"])
    assert r.exit_code == 0 and "edge://extensions" in r.stdout and "pair" in r.stdout


def test_assist_plan_extension_states(small_lib_path: Path, tmp_path: Path) -> None:
    run(small_lib_path, "acquire", "add", "--doi", "10.5555/cli.ext")
    dl = str(tmp_path)

    def plan(*extra: str) -> dict[str, Any]:
        code, out, _ = run(small_lib_path, "acquire", "assist", "--watch-dir", dl, "--json", *extra)
        assert code == 0
        return json.loads(out)

    assert plan()["extension"] == "unpaired"
    assert plan("--no-extension")["extension"] == "disabled"
    run(small_lib_path, "acquire", "extension", "pair")
    assert plan()["extension"] == "ready"
    assert plan("--no-extension")["extension"] == "disabled"
    code, out, _ = run(small_lib_path, "acquire", "assist", "--watch-dir", dl)
    assert "扩展：已配对" in out
    code, out, _ = run(small_lib_path, "acquire", "assist", "--watch-dir", dl, "--no-extension")
    assert "扩展：已关闭" in out


def test_assist_apply_no_extension_runs_without_receiver(
    small_lib_path: Path, tmp_path: Path
) -> None:
    run(small_lib_path, "acquire", "extension", "pair")
    code, out, _ = run(
        small_lib_path, "acquire", "assist", "--watch-dir", str(tmp_path), "--apply",
        "--no-extension", "--json",
    )  # fmt: skip
    assert code == 0 and json.loads(out)["status"] == "succeeded"  # 清单为空：直接结束


def test_assist_lines_show_via_and_pause_hint() -> None:
    res = AssistResult(
        items=[
            AssistItemResult(
                wanted_id="w1", status="caught", inbox_path="inbox/a.pdf", via="extension"
            ),
            AssistItemResult(
                wanted_id="w2", status="caught", file="b.pdf", inbox_path="inbox/b.pdf", via="watch"
            ),
            AssistItemResult(wanted_id="w3", status="left"),
        ],
        caught=2,
        left=1,
        watch_dir="d",
        paused=AcquirePaused(reason="challenge", at_wanted_id="w3", hint="请在 Edge 里处理"),
    )
    text = "\n".join(assist_result_lines(res))
    assert "浏览器扩展（extension）" in text and "b.pdf（watch）" in text
    assert "扩展已暂停（challenge）：请在 Edge 里处理" in text
    plan = AssistPlan(
        items=[AssistPlanItem(wanted_id="w", doi="d", title="t", landing_url="u")],
        skipped=[],
        watch_dir="d",
        extension="unpaired",
    )
    assert "未配对" in "\n".join(assist_plan_lines(plan))
