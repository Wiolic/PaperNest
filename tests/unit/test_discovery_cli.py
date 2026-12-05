"""discover CLI 冒烟（规格 08 第 9 节）。OpenAlex 用替身，不触网。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import keyring
import pytest
from typer.testing import CliRunner

from papernest.interfaces.cli.main import app
from tests.helpers.discovery_env import FIELD, TODAY, FakeOpenAlex, default_works
from tests.unit.test_secrets import MemoryKeyring

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("PAPERNEST_LLM_API_KEY", raising=False)
    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)
    old = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield
    keyring.set_keyring(old)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeOpenAlex:
    f = FakeOpenAlex(default_works())
    monkeypatch.setattr("papernest.adapters.openalex.OpenAlexApi", lambda http, email="": f)
    monkeypatch.setattr("papernest.services.discovery._today", lambda: TODAY)
    return f


def run(lib: Path, *args: str) -> tuple[int, str, str]:
    r = runner.invoke(app, ["--library", str(lib), *args])
    return r.exit_code, r.stdout, r.stderr


def j(out: str) -> Any:
    return json.loads(out)


def test_fields_text_and_json(small_lib_path: Path) -> None:
    code, out, _ = run(small_lib_path, "discover", "fields")
    assert code == 0 and FIELD in out and "水位 无" in out
    code, out, _ = run(small_lib_path, "discover", "fields", "--json")
    body = j(out)
    assert (
        body[0]["name"] == FIELD
        and body[0]["journals"] == "top"
        and body[0]["last_scanned"] is None
    )


def test_run_defaults_to_preview(small_lib_path: Path, fake: FakeOpenAlex) -> None:
    code, out, _ = run(small_lib_path, "discover", "run", FIELD)
    assert code == 0, out
    assert "回溯" in out and "2022-01-01" in out and "加 --apply" in out
    assert fake.calls == [] and fake.count_calls  # 预览只数数，不取
    assert not (small_lib_path / "exports" / "discovery").exists()
    code, out, _ = run(small_lib_path, "discover", "run", FIELD, "--json")
    body = j(out)
    assert body["mode"] == "backfill" and body["from_date"] == "2022-01-01"
    assert body["advances_watermark"] is True and len(body["estimated"]) == 2


def test_run_apply_prints_summary_and_paths(small_lib_path: Path, fake: FakeOpenAlex) -> None:
    code, out, err = run(small_lib_path, "discover", "run", FIELD, "--apply")
    assert code == 0, (out, err)
    assert "共 5 条候选, 5 条需要下载" in out and ".xlsx" in out and "水位已推进" in out
    assert "检索式 1/2 · 期刊批 1/1 · 已取 3 条" in err  # 前台进度走 stderr
    files = sorted(p.name for p in (small_lib_path / "exports" / "discovery").iterdir())
    assert len(files) == 2 and files[0].endswith(".summary.txt") and files[1].endswith(".xlsx")


def test_run_apply_json_and_query_subset(small_lib_path: Path, fake: FakeOpenAlex) -> None:
    code, out, _ = run(
        small_lib_path, "discover", "run", FIELD, "--apply", "--json",
        "--query", "fictional acidic OER catalyst",
    )  # fmt: skip
    assert code == 0, out
    body = j(out)
    assert body["status"] == "succeeded" and body["report"]["advanced_watermark"] is False
    assert [c["search"] for c in fake.calls] == ["fictional acidic OER catalyst"]


def test_runs_show_export_and_watermark(small_lib_path: Path, fake: FakeOpenAlex) -> None:
    run(small_lib_path, "discover", "run", FIELD, "--apply")
    code, out, _ = run(small_lib_path, "discover", "runs", "--json")
    runs = j(out)
    assert code == 0 and len(runs) == 1 and runs[0]["status"] == "succeeded"
    rid = runs[0]["id"]
    code, out, _ = run(small_lib_path, "discover", "runs", "--field", "不存在")
    assert "没有查新记录" in out

    code, out, _ = run(small_lib_path, "discover", "show", rid)
    assert code == 0 and "命中 5 条" in out and "[new] [Ir-based]" in out
    code, out, _ = run(
        small_lib_path,
        "discover",
        "show",
        rid,
        "--status",
        "new",
        "--category",
        "Unclear",
        "--json",
    )
    body = j(out)
    assert [h["doi"] for h in body["hits"]] == ["10.5555/a.0005"]
    code, _, err = run(small_lib_path, "discover", "show", rid, "--status", "bogus")
    assert code == 1 and "未知的候选状态" in err

    code, out, _ = run(small_lib_path, "discover", "export", rid)
    assert code == 0 and "共 5 条候选" in out and "表格：" in out

    code, out, _ = run(small_lib_path, "discover", "watermark")
    assert code == 0 and f"{FIELD}  2026-12-05" in out
    code, out, _ = run(small_lib_path, "discover", "watermark", FIELD, "--json")
    assert j(out)[0]["last_scanned"] == "2026-12-05"


def test_watermark_set_preview_then_apply(small_lib_path: Path, fake: FakeOpenAlex) -> None:
    code, out, _ = run(
        small_lib_path, "discover", "watermark", FIELD, "--set", "2026-01-01", "--note", "校正"
    )
    assert code == 0 and "无 → 2026-01-01" in out and "加 --apply" in out
    code, out, _ = run(small_lib_path, "discover", "watermark", FIELD)
    assert "无" in out.splitlines()[0]  # 预览没写入
    code, out, _ = run(
        small_lib_path,
        "discover",
        "watermark",
        FIELD,
        "--set",
        "2026-01-01",
        "--note",
        "校正",
        "--apply",
    )
    assert code == 0 and "已改为 2026-01-01" in out
    code, out, _ = run(
        small_lib_path, "discover", "watermark", FIELD, "--set", "not-a-date", "--json"
    )
    assert code == 1 and j(out)["error"]["code"] == "invalid_argument"
    code, out, _ = run(small_lib_path, "discover", "watermark", "--set", "2026-01-01")
    assert code == 1


def test_errors_unknown_field_and_run(small_lib_path: Path, fake: FakeOpenAlex) -> None:
    code, out, err = run(small_lib_path, "discover", "run", "没有的领域")
    assert code == 1 and "找不到领域" in err and FIELD in err
    code, out, _ = run(small_lib_path, "discover", "show", "r-nope", "--json")
    assert code == 1 and j(out)["error"]["code"] == "not_found"
    code, out, _ = run(small_lib_path, "discover", "export", "r-nope", "--json")
    assert code == 1 and j(out)["error"]["code"] == "not_found"
    code, _, err = run(small_lib_path, "discover", "run", FIELD, "--mode", "weird")
    assert code == 1 and "--mode" in err
    code, _, err = run(small_lib_path, "discover", "run", FIELD, "--since", "yesterday")
    assert code == 1 and "YYYY-MM-DD" in err


def test_job_resume_renders_discover(small_lib_path: Path, fake: FakeOpenAlex) -> None:
    fake.cancel_on = "fictional acidic OER catalyst"
    code, out, err = run(small_lib_path, "discover", "run", FIELD, "--apply")
    assert code == 130 and "job resume" in err
    job_id = err.split("papernest job resume ")[1].split("`")[0]
    fake.cancel_on = None
    code, out, _ = run(small_lib_path, "job", "resume", job_id)
    assert code == 0 and "共 5 条候选" in out and ".xlsx" in out
