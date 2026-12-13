"""CLI：只有题录的条目（规格 10e 第 9 节）；`--json` 输出可解析，预览不改库。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from papernest.core.state import DiscoveryHit
from papernest.interfaces.cli.main import app
from papernest.services.context import ServiceContext

runner = CliRunner()
REFS = Path(__file__).resolve().parents[1] / "fixtures" / "refs"
CK = "2023-JACS-Nickel-Catalyst-Selective"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)


def run(lib: Path, *args: str) -> tuple[int, Any, str]:
    r = runner.invoke(app, ["--library", str(lib), *args])
    try:
        body = json.loads(r.stdout)
    except ValueError:
        body = None
    return r.exit_code, body, r.stdout


def test_ingest_meta_preview_doi(small_lib_path: Path) -> None:
    code, plan, _ = run(
        small_lib_path,
        "ingest",
        "meta",
        "--doi",
        "10.5555/cli.1",
        "--doi",
        "10.1000/fix.0001",
        "--json",
    )
    assert code == 0
    assert {i["doi"]: i["verdict"] for i in plan["items"]} == {
        "10.5555/cli.1": "new",
        "10.1000/fix.0001": "duplicate",
    }
    assert plan["write_notes"] is True


def test_ingest_meta_preview_file(small_lib_path: Path) -> None:
    code, plan, _ = run(
        small_lib_path, "ingest", "meta", "--file", str(REFS / "sample.bib"), "--json"
    )
    assert code == 0 and plan["write_notes"] is False and len(plan["items"]) >= 5
    code, _, out = run(small_lib_path, "ingest", "meta", "--json")
    assert code != 0  # 没给来源


def test_paper_attach_errors(small_lib_path: Path, tmp_path: Path) -> None:
    code, _, _ = run(small_lib_path, "paper", "attach", CK, str(tmp_path / "none.pdf"), "--json")
    assert code != 0


def test_paper_edit_clear_basis_dry_run(small_lib_path: Path) -> None:
    code, body, _ = run(small_lib_path, "paper", "edit", CK, "--clear-basis", "--dry-run", "--json")
    assert code == 0 and "clear_basis" in body, body


def test_acquire_add_citekey_exclusive(small_lib_path: Path) -> None:
    code, _, _ = run(
        small_lib_path, "acquire", "add", "--citekey", CK, "--doi", "10.5555/x", "--json"
    )
    assert code != 0


def test_discover_export_format(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        r = ctx.state.discovery_run_create("fictional", "backfill", None, None, {})
        ctx.state.discovery_hits_put(
            r.id,
            [
                DiscoveryHit(
                    run_id=r.id,
                    key="h1",
                    doi="10.7777/cli.1",
                    title="Fictional CLI",
                    abstract="Abs.",
                )
            ],
        )
    finally:
        ctx.close()
    code, body, out = run(small_lib_path, "discover", "export", r.id, "--format", "ris", "--json")
    assert code == 0, out
    assert any(str(v).endswith(".ris") for v in body.values()), body
