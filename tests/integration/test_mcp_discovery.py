"""MCP：查新、清单、下载（规格 08 第 9 节）。机构下载、登录、清会话不对 agent 开放。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from papernest.interfaces.mcp.server import TOOL_NAMES
from tests.helpers.acquire_env import (
    FakeCrossref,
    FakeUnpaywall,
    crossref_work,
    mock_http,
    oa,
    pdf_for,
)
from tests.helpers.discovery_env import FIELD, TODAY, FakeOpenAlex, default_works
from tests.helpers.entry_env import DOI, freeze_today, install_fakes, make_hit, make_run
from tests.helpers.fake_browser import FakeBrowserSession
from tests.helpers.mcp_env import McpEnv, library_digest, make_env

TITLE = "A Fictional Title"
REFUSAL = "机构下载请在界面或命令行里由用户发起"


@pytest.fixture
def kit(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=pdf_for(DOI, TITLE))

    freeze_today(monkeypatch, TODAY)
    return install_fakes(
        monkeypatch,
        openalex=FakeOpenAlex(default_works()),
        unpaywall=FakeUnpaywall({DOI: oa(DOI)}),
        crossref=FakeCrossref({DOI: crossref_work(DOI, TITLE)}),
        http=mock_http(handler),
        browser=FakeBrowserSession(),
    )


@pytest.fixture
def env(small_lib_path: Path, kit: dict[str, Any]) -> Iterator[McpEnv]:
    e = make_env(small_lib_path)
    yield e
    e.runner.shutdown(wait=False)
    e.ctx.close()


def _wait(env: McpEnv, job_id: str) -> dict[str, Any]:
    res = env.ok("job_wait", job_id=job_id, timeout_seconds=30)
    assert res["finished"], res
    return res


def test_tool_names_registered() -> None:
    for name in (
        "discover_fields", "discover", "discover_runs", "discover_show", "discover_export",
        "discover_watermarks", "wanted_add", "wanted_list", "wanted_dismiss", "wanted_reset",
        "acquire", "acquire_status",
    ):  # fmt: skip
        assert name in TOOL_NAMES
    assert not {"acquire_login", "acquire_logout", "login", "logout"} & set(TOOL_NAMES)


def test_discover_fields_and_vocab_show(env: McpEnv) -> None:
    items = env.ok("discover_fields")["items"]
    assert [f["name"] for f in items] == [FIELD]
    assert env.ok("vocab_show", name="discovery")["text"]


def test_discover_preview_then_queued(env: McpEnv) -> None:
    before = library_digest(env.root)
    res = env.ok("discover", field=FIELD)
    assert res["applied"] is False and res["preview"]["mode"] == "backfill"
    assert library_digest(env.root) == before
    assert env.ok("discover_runs")["items"] == []

    queued = env.ok("discover", field=FIELD, apply=True)
    assert queued["applied"] is True and queued["status"] == "queued" and queued["job_id"]
    final = _wait(env, queued["job_id"])
    assert final["status"] == "succeeded"
    run_id = final["result"]["run_id"]

    assert [r["id"] for r in env.ok("discover_runs", field=FIELD)["items"]] == [run_id]
    shown = env.ok("discover_show", run_id=run_id)
    assert shown["run"]["id"] == run_id and len(shown["hits"]) >= 5
    new = env.ok("discover_show", run_id=run_id, status=["new"])["hits"]
    assert new and all(h["status"] == "new" for h in new)
    cat = shown["hits"][0]["category"]
    assert all(
        h["category"] == cat for h in env.ok("discover_show", run_id=run_id, category=cat)["hits"]
    )
    wm = env.ok("discover_watermarks")["items"]
    assert wm[0]["field"] == FIELD and wm[0]["last_scanned"] == TODAY.isoformat()

    exported = env.ok("discover_export", run_id=run_id)
    assert exported["xlsx_path"].startswith("exports/discovery/")
    assert (env.root / exported["xlsx_path"]).is_file() and exported["summary"].strip()


def test_discover_errors(env: McpEnv) -> None:
    assert env.err("discover_show", run_id="nope")["code"] == "not_found"
    assert env.err("discover_export", run_id="nope")["code"] == "not_found"
    assert env.err("discover", field="没有这个领域")["code"] == "invalid_argument"
    assert env.err("discover", field=FIELD, mode="bogus")["code"] == "invalid_argument"
    run_id = make_run(env.ctx)
    assert env.err("discover_show", run_id=run_id, status=["bogus"])["code"] == "invalid_argument"


def test_wanted_add_list_dismiss_reset(env: McpEnv) -> None:
    added = env.ok("wanted_add", dois=[DOI, "not-a-doi"], field=FIELD)
    [item] = added["added"]
    assert item["doi"] == DOI and added["invalid"] == ["not-a-doi"]
    assert [w["id"] for w in env.ok("wanted_list")["items"]] == [item["id"]]
    assert env.ok("wanted_list", status=["dismissed"])["items"] == []

    gone = env.ok("wanted_dismiss", ids=[item["id"]], reason="不相关")["items"]
    assert gone[0]["status"] == "dismissed"
    back = env.ok("wanted_reset", ids=[item["id"]])["items"]
    assert back[0]["status"] == "wanted"

    run_id = make_run(env.ctx, make_hit("10.5555/e.0009", "Another paper"))
    got = env.ok("wanted_add", run_id=run_id, keys=["doi:10.5555/e.0009"])
    assert len(got["added"]) == 1 and got["added"][0]["source_run"] == run_id
    hit_dismissed = env.ok("wanted_dismiss", run_id=run_id, keys=["doi:10.5555/e.0009"])
    assert hit_dismissed["items"][0]["status"] == "dismissed"


def test_wanted_argument_errors(env: McpEnv) -> None:
    assert env.err("wanted_add")["code"] == "invalid_argument"
    assert env.err("wanted_add", dois=[DOI], run_id="r", keys=["k"])["code"] == "invalid_argument"
    assert env.err("wanted_add", run_id="nope", keys=["k"])["code"] == "not_found"
    assert env.err("wanted_dismiss")["code"] == "invalid_argument"
    assert (
        env.err("wanted_dismiss", ids=["a"], run_id="r", keys=["k"])["code"] == "invalid_argument"
    )
    assert env.err("wanted_dismiss", ids=["w-nope"])["code"] == "not_found"
    assert env.err("wanted_list", status=["bogus"])["code"] == "invalid_argument"


@pytest.mark.parametrize("apply", [False, True])
def test_acquire_refuses_institutional(env: McpEnv, apply: bool) -> None:
    env.ok("wanted_add", dois=[DOI])
    before = library_digest(env.root)
    for routes in (["institutional"], ["oa", "institutional"]):
        err = env.err("acquire", routes=routes, apply=apply)
        assert err["code"] == "invalid_argument" and err["message"] == REFUSAL
    assert env.err("acquire", routes=["bogus"], apply=apply)["code"] == "invalid_argument"
    assert library_digest(env.root) == before
    assert env.ok("job_list")["items"] == []  # 没有提交任何任务


def test_acquire_preview_defaults_to_oa(env: McpEnv) -> None:
    env.ok("wanted_add", dois=[DOI])
    before = library_digest(env.root)
    res = env.ok("acquire")
    assert res["applied"] is False
    [item] = res["preview"]["items"]
    assert item["route"] == "oa"
    assert library_digest(env.root) == before
    assert env.ok("wanted_list")["items"][0]["status"] == "wanted"


def test_acquire_apply_downloads_and_submits_ingest(env: McpEnv) -> None:
    env.ok("wanted_add", dois=[DOI])
    queued = env.ok("acquire", apply=True)
    assert queued["status"] == "queued"
    final = _wait(env, queued["job_id"])
    assert final["status"] == "succeeded", final
    result = final["result"]
    assert result["downloaded"] == 1 and result["ingest_ready"] is True
    ing_id = result["ingest_job_id"]
    assert ing_id
    assert env.ok("job_show", job_id=ing_id)["job"]["kind"] == "ingest"
    _wait(env, ing_id)
    status = env.ok("acquire_status")
    assert status["today_oa"] >= 1 and status["browser_attached"] is True
    assert status["extension_paired"] is False and status["extension_port"] == 47615
    assert "token" not in json.dumps(status).lower()


def test_acquire_no_ingest(env: McpEnv) -> None:
    env.ok("wanted_add", dois=[DOI])
    queued = env.ok("acquire", no_ingest=True, apply=True)
    result = _wait(env, queued["job_id"])["result"]
    assert result["downloaded"] == 1 and result["ingest_job_id"] is None
    assert [j["kind"] for j in env.ok("job_list")["items"]] == ["acquire"]
