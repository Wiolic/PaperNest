"""维护类 CLI：默认预览、--apply 才执行；超过 5 项还要 --yes。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from typer.testing import CliRunner, Result

from papernest.interfaces.cli.main import app as cli_app
from tests.helpers.maint import NEW, OTHER, X2, X, note_citekeys, put_inbox, set_characterization
from tests.helpers.mcp_env import library_digest

runner = CliRunner()


def _run(lib: Path, *args: str) -> Result:
    return runner.invoke(cli_app, [*args, "--library", str(lib)])


def _json(r: Result) -> Any:
    assert r.exit_code == 0, r.output
    return json.loads(r.output)


def test_delete_preview_then_apply(small_lib_path: Path) -> None:
    before = library_digest(small_lib_path)
    r = _run(small_lib_path, "paper", "delete", OTHER)
    assert r.exit_code == 0 and "预览" in r.output and OTHER in r.output
    assert library_digest(small_lib_path) == before
    body = _json(_run(small_lib_path, "paper", "delete", OTHER, "--apply", "--json"))
    assert body["plan"]["citekeys"] == [OTHER] and body["result"]["deleted"] == [OTHER]
    assert not (small_lib_path / "notes" / f"{OTHER}.md").exists()


def test_delete_lists_topic_refs(small_lib_path: Path) -> None:
    (small_lib_path / "topics").mkdir(exist_ok=True)
    (small_lib_path / "topics" / "综述.md").write_text(f"# 综述\n\n见 [[{OTHER}]]。\n", "utf-8")
    r = _run(small_lib_path, "paper", "delete", OTHER)
    assert r.exit_code == 0 and "仍被综述引用" in r.output and "综述.md" in r.output


def test_delete_six_needs_yes(small_lib_path: Path) -> None:
    cks = note_citekeys(small_lib_path)[:6]
    before = library_digest(small_lib_path)
    r = _run(small_lib_path, "paper", "delete", *cks)  # 预览照常
    assert r.exit_code == 0 and "--yes" in r.output
    r = _run(small_lib_path, "paper", "delete", *cks, "--apply")
    assert r.exit_code == 1
    assert "超过 5 项，需加 --yes 确认" in r.output  # 预览与错误信息都在输出里
    assert library_digest(small_lib_path) == before
    r = _run(small_lib_path, "paper", "delete", *cks, "--yes")  # --yes 不带 --apply 无效果
    assert r.exit_code == 0 and library_digest(small_lib_path) == before
    r = _run(small_lib_path, "paper", "delete", *cks, "--apply", "--yes")
    assert r.exit_code == 0, r.output
    assert all(not (small_lib_path / "notes" / f"{c}.md").exists() for c in cks)


def test_delete_six_json_error(small_lib_path: Path) -> None:
    cks = note_citekeys(small_lib_path)[:6]
    r = _run(small_lib_path, "paper", "delete", *cks, "--apply", "--json")
    assert r.exit_code == 1
    assert json.loads(r.output)["error"]["code"] == "confirmation_required"


def test_delete_unknown_citekey(small_lib_path: Path) -> None:
    r = _run(small_lib_path, "paper", "delete", "2099-No-Such", "--json")
    assert r.exit_code == 1 and json.loads(r.output)["error"]["code"] == "citekey_not_found"


def test_rename_preview_then_apply(small_lib_path: Path) -> None:
    before = library_digest(small_lib_path)
    r = _run(small_lib_path, "paper", "rename", X, NEW)
    assert r.exit_code == 0 and "预览" in r.output and NEW in r.output
    assert library_digest(small_lib_path) == before
    body = _json(_run(small_lib_path, "paper", "rename", X, NEW, "--apply", "--json"))
    assert body["result"]["renamed"] == [{"old": X, "new": NEW}]
    assert (small_lib_path / "notes" / f"{NEW}.md").is_file()


def test_merge_preview_then_apply(small_lib_path: Path) -> None:
    before = library_digest(small_lib_path)
    r = _run(small_lib_path, "paper", "merge", X, X2)
    assert r.exit_code == 0 and "预览" in r.output
    assert library_digest(small_lib_path) == before
    body = _json(_run(small_lib_path, "paper", "merge", X, X2, "--apply", "--json"))
    assert body["result"]["loser"] == X2
    assert not (small_lib_path / "notes" / f"{X2}.md").exists()


def test_rename_journal_abbr_preview_then_apply(small_lib_path: Path) -> None:
    before = library_digest(small_lib_path)
    r = _run(small_lib_path, "vocab", "rename-journal-abbr", "JACS", "JAmChemSoc")
    assert r.exit_code == 0 and "预览" in r.output and "JAmChemSoc" in r.output
    assert library_digest(small_lib_path) == before
    args = ["vocab", "rename-journal-abbr", "JACS", "JAmChemSoc", "--apply", "--json"]
    body = _json(_run(small_lib_path, *args))
    assert body["result"]["vocab_changed"] is True
    assert (small_lib_path / "notes" / "2023-JAmChemSoc-Nickel-Catalyst-Selective.md").is_file()


def test_normalize_characterization_preview_then_apply(small_lib_path: Path) -> None:
    set_characterization(small_lib_path, X, ["xrd"], [])
    before = library_digest(small_lib_path)
    r = _run(small_lib_path, "vocab", "normalize-characterization", "--citekey", X)
    assert r.exit_code == 0 and "预览" in r.output
    assert library_digest(small_lib_path) == before
    args = ["vocab", "normalize-characterization", "--citekey", X, "--apply", "--json"]
    body = _json(_run(small_lib_path, *args))
    assert body["result"]["changed"] == [X]
    assert library_digest(small_lib_path) != before


def test_inbox_clear_preview_and_apply(small_lib_path: Path) -> None:
    put_inbox(small_lib_path, 2)
    before = library_digest(small_lib_path)
    r = _run(small_lib_path, "inbox", "clear")
    assert r.exit_code == 0 and "预览" in r.output and library_digest(small_lib_path) == before
    r = _run(small_lib_path, "inbox", "clear", "--apply")
    assert r.exit_code == 0, r.output
    assert not list((small_lib_path / "inbox").glob("*.pdf"))


def test_inbox_clear_six_needs_yes(small_lib_path: Path) -> None:
    files = put_inbox(small_lib_path, 6)
    r = _run(small_lib_path, "inbox", "clear", "--apply")
    assert r.exit_code == 1 and "超过 5 项，需加 --yes 确认" in r.output
    assert all(f.exists() for f in files)
    r = _run(small_lib_path, "inbox", "clear", "--apply", "--yes", "--json")
    assert r.exit_code == 0, r.output
    assert len(json.loads(r.output)["result"]["moved"]) == 6
    assert not any(f.exists() for f in files)


def test_trash_list_and_restore(small_lib_path: Path) -> None:
    r = _run(small_lib_path, "trash", "list")
    assert r.exit_code == 0 and "空" in r.output
    _run(small_lib_path, "paper", "delete", OTHER, "--apply")
    entries = _json(_run(small_lib_path, "trash", "list", "--json"))
    assert len(entries) == 1
    trash_id = entries[0]["trash_id"]
    assert trash_id in _run(small_lib_path, "trash", "list").output
    before = library_digest(small_lib_path)
    r = _run(small_lib_path, "trash", "restore", trash_id)
    assert r.exit_code == 0 and "预览" in r.output
    assert library_digest(small_lib_path) == before
    body = _json(_run(small_lib_path, "trash", "restore", trash_id, "--apply", "--json"))
    assert f"notes/{OTHER}.md" in body["result"]["restored"]
    assert (small_lib_path / "notes" / f"{OTHER}.md").is_file()
