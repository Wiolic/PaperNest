"""入库相关 CLI：ingest、inbox、review、job（规格 05 第 11 节）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import keyring
import pytest
from typer.testing import CliRunner

from papernest.adapters.pdf_text import PdfiumExtractor
from papernest.core.state import JobRecord
from papernest.interfaces.cli.main import app
from papernest.services.context import ServiceContext
from tests.helpers.ingest_env import FX, Env, make_env
from tests.helpers.ingest_fixture import FixtureLLM, make_crossref, tree_snapshot
from tests.unit.test_secrets import MemoryKeyring

runner = CliRunner()


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    monkeypatch.delenv("PAPERNEST_LLM_API_KEY", raising=False)
    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)
    old = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield
    keyring.set_keyring(old)


@pytest.fixture
def env(small_lib_path: Path, tmp_path: Path) -> Env:
    return make_env(small_lib_path, tmp_path)


def install_fakes(
    monkeypatch: pytest.MonkeyPatch, env: Env, *, with_llm: bool = True
) -> FixtureLLM:
    llm = FixtureLLM()

    def fake(self: ServiceContext, *, online: bool) -> None:
        self.pdf_text = PdfiumExtractor()
        if online:
            self.crossref = make_crossref()[0]
            self.llm = llm if with_llm else None

    monkeypatch.setattr(ServiceContext, "_install_adapters", fake)
    return llm


def run(env: Env, *args: str) -> tuple[int, str]:
    r = runner.invoke(app, ["--library", str(env.lib), *args])
    return r.exit_code, r.stdout


def j(out: str) -> Any:
    return json.loads(out)


def test_ingest_preview_changes_nothing(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    llm = install_fakes(monkeypatch, env)
    params = env.solo("c01", "c02", name="p")
    before = sorted(p.name for p in (env.lib / "notes").iterdir())
    code, out = run(env, "ingest", str(params.sources[0]), "--json")
    assert code == 0
    plan = j(out)
    assert len(plan["files"]) == 2 and plan["llm_calls_estimate"] == 2
    assert sorted(p.name for p in (env.lib / "notes").iterdir()) == before
    assert llm.count() == 0
    code, text = run(env, "ingest", str(params.sources[0]))
    assert code == 0 and "--apply" in text


def test_ingest_preview_works_without_key_and_offline(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无密钥时预览可用、库无变化；预览用离线适配器，--apply 才用在线的（裁决 81）。"""
    modes: list[bool] = []
    real = ServiceContext._install_adapters

    def spy(self: ServiceContext, *, online: bool) -> None:
        modes.append(online)
        real(self, online=online)

    monkeypatch.setattr(ServiceContext, "_install_adapters", spy)
    src = str(env.solo("c01", "c02", name="nokey").sources[0])

    def content() -> dict[str, tuple[int, int]]:  # state.db 打开即建，不算库内容变化
        return {k: v for k, v in tree_snapshot(env.lib).items() if not k.startswith(".papernest")}

    before = content()
    code, out = run(env, "ingest", src, "--json")
    assert code == 0, out
    assert len(j(out)["files"]) == 2
    assert modes == [False]
    assert content() == before
    code, out = run(env, "ingest", src, "--apply", "--json")
    assert code == 1 and j(out)["error"]["code"] == "credentials_missing"
    assert modes == [False, True]


def test_ingest_apply_json_and_second_run(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    llm = install_fakes(monkeypatch, env)
    src = str(env.solo("c01", "c04", "c04_si", name="a").sources[0])
    code, out = run(env, "ingest", src, "--apply", "--json")
    assert code == 0, out
    d = j(out)
    assert d["status"] == "succeeded" and len(d["report"]["ingested"]) == 2
    ck = FX.by_id("c04").expect["citekey"]
    assert (env.lib / "notes" / f"{ck}.md").is_file()
    assert llm.count() == 2
    code, out = run(env, "ingest", src, "--apply", "--json")
    assert code == 0 and j(out)["report"]["llm_calls"] == 0
    code, text = run(env, "ingest", src, "--apply", "--limit", "1")
    assert code == 0 and "入库 0 篇" in text


def test_ingest_include_non_journal_flag(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    install_fakes(monkeypatch, env)
    src = str(env.solo("c13", name="nj").sources[0])
    code, out = run(env, "ingest", src, "--apply", "--json")
    assert j(out)["report"]["review"]
    code, out = run(env, "review", "list", "--json")
    assert [i["kind"] for i in j(out)] == ["non_journal"]


def test_ingest_without_key_fails_with_code(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    install_fakes(monkeypatch, env, with_llm=False)
    src = str(env.solo("c01", name="nk").sources[0])
    code, out = run(env, "ingest", src, "--apply", "--json")
    assert code == 1
    d = j(out)
    assert d["status"] == "failed" and d["error"]["code"] == "credentials_missing"
    code, text = run(env, "ingest", src, "--apply")
    assert code == 1


def test_cancelled_job_exits_130(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    install_fakes(monkeypatch, env)
    import papernest.interfaces.cli.commands.ingest as cli_ingest

    def fake_fg(ctx: Any, kind: str, params: dict[str, Any], *, console: bool) -> JobRecord:
        rec = ctx.state.job_create(kind, params)
        ctx.state.job_update(rec.id, status="running")
        ctx.state.job_update(rec.id, status="cancelled")
        out = ctx.state.job_get(rec.id)
        assert out is not None
        return out

    monkeypatch.setattr(cli_ingest, "run_foreground", fake_fg)
    code, out = run(env, "ingest", str(env.solo("c01", name="c").sources[0]), "--apply", "--json")
    assert code == 130 and j(out)["status"] == "cancelled"
    code, _ = run(env, "ingest", str(env.solo("c02", name="c2").sources[0]), "--apply")
    assert code == 130


def test_inbox_add(env: Env, tmp_path: Path) -> None:
    f = tmp_path / "up" / "My Paper.PDF"
    f.parent.mkdir()
    f.write_bytes(b"%PDF-fake")
    code, out = run(env, "inbox", "add", str(f), "--json")
    assert code == 0
    dest = Path(j(out)[0]["inbox"])
    assert dest.parent == env.lib / "inbox" and dest.name == "My Paper.pdf"
    code, out = run(env, "inbox", "add", str(tmp_path / "nope.pdf"), "--json")
    assert code == 1 and j(out)["error"]["code"] == "source_missing"


def test_review_list_show_resolve_flow(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    llm = install_fakes(monkeypatch, env)
    src = str(env.solo("c14", "c12", name="r").sources[0])
    run(env, "ingest", src, "--apply", "--json")
    code, out = run(env, "review", "list", "--kind", "metadata_missing", "--json")
    items = j(out)
    assert code == 0 and len(items) == 1
    iid = items[0]["id"]
    code, out = run(env, "review", "show", iid, "--json")
    assert j(out)["actions"] == ["ingest", "skip", "exclude"]
    code, text = run(env, "review", "show", iid)
    assert iid in text and "action" in text
    code, out = run(env, "review", "resolve", iid, "--action", "ingest", "--year", "2024", "--json")
    assert code == 0, out
    assert j(out)["citekey"].startswith("2024-Joule-")
    assert llm.count("c14") == 1
    code, out = run(env, "review", "resolve", iid, "--action", "skip", "--json")
    assert code == 1 and j(out)["error"]["code"] == "review_closed"
    code, out = run(env, "review", "list", "--all", "--json")
    assert {i["status"] for i in j(out)} == {"resolved", "open"}
    code, out = run(env, "review", "show", "nope", "--json")
    assert code == 1 and j(out)["error"]["code"] == "review_not_found"
    ocr = [i for i in j(run(env, "review", "list", "--json")[1])][0]["id"]
    code, out = run(env, "review", "resolve", ocr, "--action", "bogus", "--json")
    assert code == 1 and j(out)["error"]["code"] == "invalid_argument"
    code, text = run(env, "review", "resolve", ocr, "--action", "keep")
    assert code == 0 and "已裁决" in text
    assert run(env, "review", "list")[1].strip() == "没有待处理的审核条目。"


def test_job_list_show_and_resume(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    src = str(env.solo("c02", name="j").sources[0])
    install_fakes(monkeypatch, env, with_llm=False)
    code, out = run(env, "ingest", src, "--apply", "--json")
    job_id = j(out)["job_id"]
    code, out = run(env, "job", "list", "--status", "failed", "--json")
    assert [r["id"] for r in j(out)] == [job_id]
    code, out = run(env, "job", "show", job_id, "--logs", "--json")
    assert j(out)["error"]["code"] == "credentials_missing" and "logs" in j(out)
    code, text = run(env, "job", "show", job_id)
    assert job_id in text and "credentials_missing" in text
    # 补上密钥后续跑
    install_fakes(monkeypatch, env, with_llm=True)
    code, out = run(env, "job", "resume", job_id, "--json")
    assert code == 0 and j(out)["status"] == "succeeded"
    assert len(j(out)["report"]["ingested"]) == 1
    # 已成功的任务不能续跑；不存在的任务
    code, out = run(env, "job", "resume", j(out)["job_id"], "--json")
    assert code == 1 and j(out)["error"]["code"] == "invalid_argument"
    code, out = run(env, "job", "show", "nope", "--json")
    assert code == 1 and j(out)["error"]["code"] == "job_not_found"
    code, out = run(env, "job", "resume", "nope", "--json")
    assert code == 1 and j(out)["error"]["code"] == "job_not_found"


def test_cli_full_sample_matches_cases_yaml(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """规格 13 节三条命令的替身版：预览、--apply --json、review list --json 与 cases.yaml 一致。"""
    llm = install_fakes(monkeypatch, env)
    srcs = [str(env.lib / "inbox"), str(env.src.external_root)]
    code, out = run(env, "ingest", *srcs, "--json")
    assert code == 0, out
    assert len(j(out)["files"]) == FX.totals["plan_files"]
    assert llm.count() == 0 and not env.ctx.state.ledger_list()

    code, out = run(env, "ingest", *srcs, "--apply", "--json")
    assert code == 0, out
    d = j(out)
    assert d["status"] == "succeeded" and d["error"] is None
    rep = d["report"]
    assert len(rep["ingested"]) == FX.totals["ingested_papers"]
    assert rep["llm_calls"] == FX.totals["llm_calls"] == llm.count()
    assert not rep["errors"]
    got = {i["citekey"] for i in rep["ingested"]}
    want = {
        f.expect["citekey"]
        for f in FX.files
        if (f.expect.get("ledger") or {}).get("outcome") == "ingested" and "citekey" in f.expect
    }
    assert want <= got

    code, out = run(env, "review", "list", "--json")
    assert code == 0
    items = j(out)
    expected = [
        f.expect["review"] for f in FX.files if "review" in f.expect and f.expect["in_plan"]
    ]
    assert sorted(i["kind"] for i in items) == sorted(e["kind"] for e in expected)
    want_reasons = sorted((e["kind"], e["reason"]) for e in expected if "reason" in e)
    got_reasons = sorted(
        (i["kind"], i["payload"]["reason"]) for i in items if "reason" in i["payload"]
    )
    assert got_reasons == want_reasons
    assert sorted(rep["review"]) == sorted(i["id"] for i in items)
