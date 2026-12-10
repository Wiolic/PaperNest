"""10c 第 0 段的 CLI：paper edit、tag、triage。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from typer.testing import CliRunner, Result

from papernest.core.note_io import read_note, research_note_text
from papernest.interfaces.cli.main import app as cli_app
from papernest.services.context import ServiceContext
from tests.helpers.mcp_env import library_digest

runner = CliRunner()
CK = "2021-JACS-Ruthenium-Acid-Stability"
MEM_A = "2022-Nature-Hybrid-Membrane-Design"


def _run(lib: Path, *args: str) -> Result:
    return runner.invoke(cli_app, [*args, "--library", str(lib)])


def _json(r: Result) -> Any:
    assert r.exit_code == 0, r.output
    return json.loads(r.output)


def _note(lib: Path, ck: str):  # noqa: ANN202
    ctx = ServiceContext.open(lib)
    try:
        return read_note(ctx.library.note_path(ck), ctx.library.config.note.sections)
    finally:
        ctx.close()


def test_paper_edit_rating_tags_note(small_lib_path: Path) -> None:
    body = _json(
        _run(
            small_lib_path, "paper", "edit", CK, "--rating", "5",
            "--tag", "膜", "--tag", "新标签甲", "--note", "我的想法", "--json",
        )
    )  # fmt: skip
    assert body["plan"]["changed"] == ["rating", "tags", "research_note"]
    assert body["result"]["new_tags"] == ["新标签甲"]
    n = _note(small_lib_path, CK)
    assert n.paper.rating == 5 and n.paper.tags == ["膜", "新标签甲"]
    assert research_note_text(n) == "我的想法"


def test_paper_edit_dry_run_writes_nothing(small_lib_path: Path) -> None:
    before = library_digest(small_lib_path)
    r = _run(small_lib_path, "paper", "edit", CK, "--rating", "5", "--dry-run")
    assert r.exit_code == 0 and "预览" in r.output
    assert library_digest(small_lib_path) == before


def test_paper_edit_note_file_and_clear(small_lib_path: Path, tmp_path: Path) -> None:
    f = tmp_path / "n.txt"
    f.write_text("来自文件的笔记\n第二行\n", encoding="utf-8")
    assert _run(small_lib_path, "paper", "edit", CK, "--note-file", str(f)).exit_code == 0
    assert research_note_text(_note(small_lib_path, CK)) == "来自文件的笔记\n第二行"
    assert _run(small_lib_path, "paper", "edit", CK, "--clear-note").exit_code == 0
    assert research_note_text(_note(small_lib_path, CK)) == ""
    assert _run(small_lib_path, "paper", "edit", CK, "--no-tags").exit_code == 0
    assert _note(small_lib_path, CK).paper.tags == []
    assert _run(small_lib_path, "paper", "edit", CK, "--rating", "0").exit_code == 0
    assert _note(small_lib_path, CK).paper.rating is None


def test_paper_edit_rejects_conflicting_options(small_lib_path: Path) -> None:
    assert _run(small_lib_path, "paper", "edit", CK, "--tag", "a", "--no-tags").exit_code == 1
    assert _run(small_lib_path, "paper", "edit", CK, "--rating", "9").exit_code == 1


def test_tag_rename_preview_then_apply(small_lib_path: Path) -> None:
    before = library_digest(small_lib_path)
    r = _run(small_lib_path, "tag", "rename", "膜", "离子膜")
    assert r.exit_code == 0 and "预览" in r.output and MEM_A in r.output
    assert library_digest(small_lib_path) == before
    body = _json(_run(small_lib_path, "tag", "rename", "膜", "离子膜", "--apply", "--json"))
    assert body["plan"]["affected"] == 2 and len(body["result"]["written"]) == 2
    assert _note(small_lib_path, MEM_A).paper.tags == ["离子膜"]


def test_tag_merge_delete_color(small_lib_path: Path) -> None:
    _json(_run(small_lib_path, "tag", "merge", "单原子", "电催化", "--apply", "--json"))
    assert _note(small_lib_path, "2023-JACS-Nickel-Catalyst-Selective").paper.tags == ["电催化"]
    _json(_run(small_lib_path, "tag", "delete", "膜", "--apply", "--json"))
    assert _note(small_lib_path, MEM_A).paper.tags == []
    assert _run(small_lib_path, "tag", "color", "电催化", "#D97757").exit_code == 0
    assert _json(_run(small_lib_path, "tag", "colors", "--json")) == {"电催化": "#D97757"}
    assert _run(small_lib_path, "tag", "color", "电催化", "红色").exit_code == 1
    assert _run(small_lib_path, "tag", "color", "电催化").exit_code == 0
    assert _json(_run(small_lib_path, "tag", "colors", "--json")) == {}


def test_tag_rename_to_existing_fails(small_lib_path: Path) -> None:
    r = _run(small_lib_path, "tag", "rename", "膜", "电催化", "--apply")
    assert r.exit_code == 1 and "合并" in r.output


def test_triage_commands(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    ctx.state.triage_add(CK)
    ctx.close()
    rows = _json(_run(small_lib_path, "triage", "list", "--json"))
    assert [r["citekey"] for r in rows] == [CK]
    feed = _json(_run(small_lib_path, "triage", "feed", "--json"))
    assert feed["counts"]["total"] == 1 and feed["entries"][0]["kind"] == "new"
    assert _json(_run(small_lib_path, "triage", "clear", CK, "--json"))["cleared"] is True
    assert _json(_run(small_lib_path, "triage", "list", "--json")) == []
    assert _run(small_lib_path, "triage", "restore", CK).exit_code == 0
    assert _run(small_lib_path, "triage", "clear", "2000-X-Nope").exit_code == 1
