"""acquire CLI 冒烟（规格 08 第 9 节）。网络一律替身。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import keyring
import pytest
from typer.testing import CliRunner

from papernest.core.state import DiscoveryHit
from papernest.interfaces.cli.commands.job import _render_resumed
from papernest.interfaces.cli.main import app
from papernest.services.context import ServiceContext
from tests.helpers.acquire_env import (
    FakeCrossref,
    FakeUnpaywall,
    crossref_work,
    mock_http,
    oa,
    pdf_for,
)
from tests.unit.test_secrets import MemoryKeyring

runner = CliRunner()
DOI = "10.5555/cli.1"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("PAPERNEST_LLM_API_KEY", raising=False)
    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)
    old = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield
    keyring.set_keyring(old)


@pytest.fixture(autouse=True)
def _fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=pdf_for(DOI))

    monkeypatch.setattr("papernest.services.context.HttpClient", lambda **kw: mock_http(handler))
    monkeypatch.setattr(
        "papernest.adapters.crossref.CrossrefApi",
        lambda http: FakeCrossref({DOI: crossref_work(DOI, "A Fictional Title")}),
    )
    monkeypatch.setattr(
        "papernest.adapters.unpaywall.UnpaywallApi",
        lambda http, email="": FakeUnpaywall({DOI: oa(DOI)}),
    )


def run(lib: Path, *args: str) -> tuple[int, str, str]:
    r = runner.invoke(app, ["--library", str(lib), *args])
    return r.exit_code, r.stdout, r.stderr


def j(out: str) -> Any:
    return json.loads(out)


def test_add_doi_list_dismiss_reset(small_lib_path: Path) -> None:
    code, out, err = run(
        small_lib_path, "acquire", "add", "--doi", DOI, "--doi", "bad doi", "--json"
    )
    assert code == 0, (out, err)
    body = j(out)
    assert body["added"][0]["doi"] == DOI and body["invalid"] == ["bad", "doi"]
    wid = body["added"][0]["id"]
    code, out, _ = run(small_lib_path, "acquire", "list")
    assert code == 0 and wid in out and "[wanted]" in out
    code, out, _ = run(small_lib_path, "acquire", "dismiss", wid, "--reason", "x", "--json")
    assert code == 0 and j(out)[0]["status"] == "dismissed"
    code, out, _ = run(small_lib_path, "acquire", "list", "--status", "dismissed", "--json")
    assert [r["id"] for r in j(out)] == [wid]
    code, out, _ = run(small_lib_path, "acquire", "reset", wid)
    assert code == 0 and "已放回待下载 1 条" in out


def test_add_needs_exactly_one_mode(small_lib_path: Path) -> None:
    code, out, _ = run(small_lib_path, "acquire", "add", "--json")
    assert code == 1 and j(out)["error"]["code"] == "invalid_argument"
    code, out, _ = run(small_lib_path, "acquire", "add", "--run", "r-x", "--json")
    assert code == 1 and j(out)["error"]["code"] == "invalid_argument"
    code, out, _ = run(small_lib_path, "acquire", "add", "--run", "r-x", "--key", "k", "--json")
    assert code == 1 and j(out)["error"]["code"] == "not_found"


def test_add_from_hits_and_dismiss_by_hits(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    run_ = ctx.state.discovery_run_create("F", "backfill", "2022-01-01", None, {})
    ctx.state.discovery_hits_put(
        run_.id,
        [
            DiscoveryHit(run_id=run_.id, key="doi:10.5555/h.1", doi="10.5555/h.1", title="Hit one"),
            DiscoveryHit(run_id=run_.id, key="doi:10.5555/h.2", doi="10.5555/h.2", title="Hit two"),
        ],
    )
    ctx.close()
    code, out, _ = run(
        small_lib_path, "acquire", "add", "--run", run_.id, "--key", "doi:10.5555/h.1"
    )
    assert code == 0 and "已加入清单 1 条" in out
    code, out, _ = run(
        small_lib_path, "acquire", "dismiss", "--run", run_.id, "--key", "doi:10.5555/h.2", "--json"
    )
    assert code == 0 and j(out)[0]["status"] == "dismissed"


def test_run_preview_then_apply_oa(small_lib_path: Path) -> None:
    run(small_lib_path, "acquire", "add", "--doi", DOI)
    code, out, _ = run(small_lib_path, "acquire", "run")
    assert code == 0 and "开放获取" in out and "加 --apply" in out
    code, out, _ = run(small_lib_path, "acquire", "run", "--json")
    assert j(out)["items"][0]["route"] == "oa"
    code, out, err = run(small_lib_path, "acquire", "run", "--apply")
    assert code == 0, (out, err)
    assert "下载成功 1" in out and "设置密钥" in out
    code, out, _ = run(small_lib_path, "acquire", "run", "--apply", "--json")
    assert code == 0 and j(out)["status"] == "succeeded" and j(out)["ingest"] is None
    code, out, _ = run(small_lib_path, "acquire", "run", "--route", "bogus")
    assert code == 1


def test_status_and_job_resume_render(small_lib_path: Path) -> None:
    code, out, _ = run(small_lib_path, "acquire", "status")
    assert code == 0 and "机构下载：未开启" in out
    code, out, _ = run(small_lib_path, "acquire", "status", "--json")
    assert j(out)["institutional_enabled"] is False
    run(small_lib_path, "acquire", "add", "--doi", DOI)
    code, out, _ = run(small_lib_path, "acquire", "run", "--apply", "--json")
    result = j(out)["report"]
    assert "下载成功 1" in _render_resumed("acquire", result)


# ---- 协助下载（规格 08 第 13.2 节） ----


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    monkeypatch.setattr("papernest.adapters.desktop.open_url", seen.append)
    return seen


def test_assist_preview_then_apply(small_lib_path: Path, tmp_path: Path, opened: list[str]) -> None:
    dl = tmp_path / "dl"
    dl.mkdir()
    run(small_lib_path, "acquire", "add", "--doi", DOI)
    code, out, err = run(small_lib_path, "acquire", "assist", "--watch-dir", str(dl))
    assert code == 0, (out, err)
    assert f"https://doi.org/{DOI}" in out and str(dl) in out and "加 --apply" in out
    assert opened == []  # 预览不开浏览器
    code, out, _ = run(small_lib_path, "acquire", "assist", "--watch-dir", str(dl), "--json")
    assert j(out)["items"][0]["doi"] == DOI

    (dl / "paper.pdf").write_bytes(pdf_for(DOI))
    code, out, err = run(
        small_lib_path, "acquire", "assist", "--watch-dir", str(dl), "--apply", "--timeout", "1"
    )
    assert code == 0, (out, err)
    assert "接住 1 篇" in out and "设置密钥" in out  # 没有密钥：不自动入库
    assert opened == [f"https://doi.org/{DOI}"]
    assert (dl / "paper.pdf").exists()  # 下载目录的原文件不动
    code, out, _ = run(small_lib_path, "acquire", "list", "--json")
    assert j(out)[0]["status"] == "downloaded"


def test_assist_bad_args_and_missing_dir(
    small_lib_path: Path, tmp_path: Path, opened: list[str]
) -> None:
    code, out, _ = run(small_lib_path, "acquire", "assist", "--tabs", "0", "--json")
    assert code == 1 and j(out)["error"]["code"] == "invalid_argument"
    run(small_lib_path, "acquire", "add", "--doi", DOI)
    code, out, err = run(
        small_lib_path, "acquire", "assist", "--watch-dir", str(tmp_path / "nope"), "--apply"
    )
    assert code == 1 and "监视目录不存在" in err
    assert opened == []


def test_status_shows_watch_dir(small_lib_path: Path, tmp_path: Path) -> None:
    code, out, _ = run(small_lib_path, "acquire", "status")
    assert code == 0 and "watch_dir：" in out
    code, out, _ = run(small_lib_path, "acquire", "status", "--json")
    assert "watch_dir_exists" in j(out)
