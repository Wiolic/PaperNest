"""MCP：只有题录的条目（规格 10e 第 9 节）。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from papernest.core.state import DiscoveryHit
from tests.helpers.mcp_env import McpEnv, make_env

REFS = Path(__file__).resolve().parents[1] / "fixtures" / "refs"
CK = "2023-JACS-Nickel-Catalyst-Selective"


@pytest.fixture
def env(small_lib_path: Path) -> Iterator[McpEnv]:
    e = make_env(small_lib_path)
    yield e
    e.runner.shutdown(wait=False)
    e.ctx.close()


def test_ingest_meta_plan_doi_and_file(env: McpEnv) -> None:
    plan = env.ok("ingest_meta_plan", dois=["10.5555/mcp.1", "10.1000/fix.0001"])
    assert {i["doi"]: i["verdict"] for i in plan["items"]} == {
        "10.5555/mcp.1": "new",
        "10.1000/fix.0001": "duplicate",
    }
    plan = env.ok("ingest_meta_plan", file=str(REFS / "sample.ris"))
    assert plan["write_notes"] is False and len(plan["items"]) >= 5


def test_clear_basis_preview(env: McpEnv) -> None:
    res = env.ok("paper_clear_basis", citekey=CK)
    assert res


def test_discover_export_refs(env: McpEnv) -> None:
    run = env.ctx.state.discovery_run_create("fictional", "backfill", None, None, {})
    env.ctx.state.discovery_hits_put(
        run.id,
        [
            DiscoveryHit(
                run_id=run.id, key="h1", doi="10.7777/mcp.1", title="Fictional MCP", abstract="A."
            )
        ],
    )
    res = env.ok("discover_export_refs", run_id=run.id, format="bibtex")
    assert str(res["path"]).endswith(".bib")
