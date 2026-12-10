"""`papernest ingest url`（规格 10b 第 6 节）：全部替身，不触网。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from papernest.interfaces.cli.main import app
from papernest.services.context import ServiceContext
from tests.helpers.web_ingest_env import FakeWeb, WebLLM, html_page

runner = CliRunner()
DOC = "https://docs.example.org/guide"
SHELL = "https://spa.example.net/app"


@pytest.fixture(autouse=True)
def _fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    web = FakeWeb({DOC: html_page("tech_doc.html", DOC), SHELL: html_page("js_shell.html", SHELL)})
    llm = WebLLM()

    def fake(self: ServiceContext, *, online: bool) -> None:
        self.web = web
        if online:
            self.llm = llm  # type: ignore[assignment]

    monkeypatch.setattr(ServiceContext, "_install_adapters", fake)
    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)


def run(lib: Path, *args: str, input: str | None = None) -> tuple[int, str]:
    r = runner.invoke(app, ["--library", str(lib), *args], input=input)
    return r.exit_code, r.stdout


def test_json_without_yes_only_prints_plan(small_lib_path: Path) -> None:
    code, out = run(small_lib_path, "ingest", "url", DOC, SHELL, "--json")
    assert code == 0, out
    data: Any = json.loads(out)
    assert data["applied"] is False
    routes = {i["url"]: i["route"] for i in data["plan"]["items"]}
    assert routes == {DOC: "webpage", SHELL: "too_short"}
    assert not list((small_lib_path / "papers").glob("*Web*"))  # 没写库


def test_json_yes_ingests_webpage(small_lib_path: Path) -> None:
    code, out = run(small_lib_path, "ingest", "url", DOC, SHELL, "--yes", "--json")
    assert code == 0, out
    data: Any = json.loads(out)
    assert data["applied"] is True and data["status"] == "succeeded"
    [res] = data["report"]["results"]
    assert res["outcome"] == "ingested" and res["citekey"]
    assert (small_lib_path / "papers" / f"{res['citekey']}.html").is_file()


def test_interactive_confirm_no_cancels(small_lib_path: Path) -> None:
    code, out = run(small_lib_path, "ingest", "url", DOC, input="n\n")
    assert code == 0
    assert "已取消" in out and "网页" in out


def test_interactive_confirm_yes_ingests(small_lib_path: Path) -> None:
    code, out = run(small_lib_path, "ingest", "url", DOC, input="y\n")
    assert code == 0, out
    assert "[入库]" in out


def test_nothing_selectable_does_not_ask(small_lib_path: Path) -> None:
    code, out = run(small_lib_path, "ingest", "url", SHELL)
    assert code == 0 and "没有可入库的条目" in out


def test_too_many_urls_is_error(small_lib_path: Path) -> None:
    urls = [f"https://a.example.org/{i}" for i in range(21)]
    code, out = run(small_lib_path, "ingest", "url", *urls, "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "invalid_argument"


def test_review_resolve_accepts_title_option(small_lib_path: Path) -> None:
    code, out = run(
        small_lib_path, "review", "resolve", "x", "--action", "ingest", "--title", "T", "--json"
    )
    assert code == 1 and json.loads(out)["error"]["code"] == "review_not_found"
