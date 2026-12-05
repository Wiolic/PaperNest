"""知识类 CLI：cite、topic、paper regenerate、perf（规格 07 第 8 节）。LLM 用替身，不触网。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import keyring
import pytest
from typer.testing import CliRunner

from papernest.core.note_io import read_note
from papernest.interfaces.cli.main import app
from papernest.services import knowledge_ops
from papernest.services.context import ServiceContext
from tests.helpers.knowledge_env import NICKEL, RUTH, KnowledgeLLM, install_llm, prepare_library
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
def lib(small_lib_path: Path) -> Path:
    return prepare_library(small_lib_path)


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> KnowledgeLLM:
    fake = KnowledgeLLM()
    install_llm(monkeypatch, fake)
    return fake


def run(lib: Path, *args: str) -> tuple[int, str, str]:
    r = runner.invoke(app, ["--library", str(lib), *args])
    return r.exit_code, r.stdout, r.stderr


def j(out: str) -> Any:
    return json.loads(out)


def note_bytes(lib: Path, ck: str) -> bytes:
    return (lib / "notes" / f"{ck}.md").read_bytes()


# ---- cite ----


def test_cite_sentence_with_keywords_success(lib: Path, llm: KnowledgeLLM) -> None:
    code, out, _ = run(
        lib, "cite", "某句话需要引用。", "--keywords", "zebrafish", "--citekey", RUTH
    )
    assert code == 0, out
    assert f"{RUTH} — 《" in out and "[support]" in out  # format_cite_text 的旧格式
    assert llm.count("segment") == 0 and llm.count() >= 1  # 给了关键词就不调 P07


def test_cite_json_and_file_input(lib: Path, llm: KnowledgeLLM, tmp_path: Path) -> None:
    f = tmp_path / "para.txt"
    f.write_text("第一句。第二句。", encoding="utf-8")
    code, out, _ = run(lib, "cite", "--file", str(f), "--paragraph", "--json")
    assert code == 0, out
    body = j(out)
    assert body["status"] == "succeeded"
    assert body["report"]["claims"][0]["judged"]  # 论点与判断都在 JSON 里
    assert llm.count("segment") == 1


def test_cite_text_and_file_are_exclusive(lib: Path, llm: KnowledgeLLM, tmp_path: Path) -> None:
    code, out, _ = run(lib, "cite", "--json")
    assert code == 1 and j(out)["error"]["code"] == "invalid_argument"
    f = tmp_path / "a.txt"
    f.write_text("x", encoding="utf-8")
    code, out, _ = run(lib, "cite", "文字", "--file", str(f), "--json")
    assert code == 1 and j(out)["error"]["code"] == "invalid_argument"
    assert llm.count() == 0


def test_cite_over_20_calls_needs_yes_and_does_not_call_llm(lib: Path, llm: KnowledgeLLM) -> None:
    args = ("cite", "一段文字。" * 5, "--paragraph", "--max-candidates", "50")
    code, out, err = run(lib, *args, "--json")
    assert code == 1
    e = j(out)["error"]
    assert e["code"] == "confirmation_required"
    assert (
        e["details"]["estimated_calls"] > 20
        and str(e["details"]["estimated_calls"]) in e["message"]
    )
    assert "--yes" in e["message"]
    assert llm.count() == 0
    code, _, err = run(lib, *args)  # 人类可读：错误写 stderr，同样退出码 1
    assert code == 1 and "--yes" in err and llm.count() == 0
    code, out, _ = run(lib, *args, "--yes", "--json")
    assert code == 0 and j(out)["status"] == "succeeded" and llm.count() > 0


def test_cite_without_key_fails_cleanly(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_llm(monkeypatch, None)
    code, out, _ = run(lib, "cite", "句子", "--keywords", "zebrafish", "--json")
    assert code == 1
    assert j(out)["report"] is None  # 任务失败：没有结果
    code, _, err = run(lib, "cite", "句子", "--keywords", "zebrafish")
    assert code == 1 and "密钥" in err


# ---- topic ----


def test_topic_digest_and_requires_condition(lib: Path, llm: KnowledgeLLM) -> None:
    code, out, _ = run(lib, "topic", "digest", "--tag", "电催化", "--json")
    assert code == 0
    cks = [p["citekey"] for p in j(out)["papers"]]
    assert RUTH in cks and NICKEL in cks
    code, out, _ = run(lib, "topic", "digest")  # 不给条件：不能取全库
    assert code == 1
    code, out, _ = run(lib, "topic", "digest", "--json")
    assert code == 1 and j(out)["error"]["code"] == "invalid_argument"
    assert llm.count() == 0


def test_topic_draft_writes_only_exports(lib: Path, llm: KnowledgeLLM) -> None:
    before = {p.name: p.read_bytes() for p in (lib / "notes").glob("*.md")}
    code, out, _ = run(lib, "topic", "draft", "酸性 OER", "--citekey", RUTH, "--citekey", NICKEL)
    assert code == 0, out
    draft = lib / "exports" / "topics" / "酸性-OER.draft.md"
    assert draft.is_file() and "[[" in draft.read_text(encoding="utf-8")
    assert str(draft) in out
    assert llm.count("draft") == 1  # 1 次调用，不需要确认
    assert before == {p.name: p.read_bytes() for p in (lib / "notes").glob("*.md")}
    assert not (lib / "topics" / "酸性-OER.md").exists()


def test_topic_draft_without_condition_fails(lib: Path, llm: KnowledgeLLM) -> None:
    code, out, _ = run(lib, "topic", "draft", "x", "--json")
    assert code == 1 and j(out)["report"] is None
    assert llm.count() == 0


def test_topic_save_preview_then_apply_show_list_check_docx(
    lib: Path, llm: KnowledgeLLM, tmp_path: Path
) -> None:
    md = tmp_path / "t.md"
    md.write_text(f"# 综述\n\n正文引用 [[{RUTH}]] 与 [[no-such-key]]。\n", encoding="utf-8")
    target = lib / "topics" / "我的综述.md"
    code, out, _ = run(lib, "topic", "save", "我的综述", "--file", str(md), "--json")
    assert code == 0
    body = j(out)
    assert body["applied"] is False and body["plan"]["exists"] is False
    assert not target.exists()  # 预览不写
    code, out, _ = run(lib, "topic", "save", "我的综述", "--file", str(md), "--apply", "--json")
    assert code == 0 and j(out)["applied"] is True and target.is_file()
    code, out, _ = run(lib, "topic", "list", "--json")
    assert [t["slug"] for t in j(out)] == ["我的综述"]
    code, out, _ = run(lib, "topic", "show", "我的综述", "--json")
    assert RUTH in j(out)["markdown"]
    code, out, _ = run(lib, "topic", "check", "我的综述", "--json")
    chk = j(out)
    assert code == 0 and chk["missing"] == ["no-such-key"] and chk["ok"] is False
    code, out, _ = run(lib, "topic", "check", "--file", str(md))
    assert code == 0 and "no-such-key" in out
    # 覆盖时预览带差异
    md.write_text(f"# 综述\n\n改了。[[{RUTH}]]\n", encoding="utf-8")
    code, out, _ = run(lib, "topic", "save", "我的综述", "--file", str(md), "--json")
    plan = j(out)["plan"]
    assert plan["exists"] is True and plan["added_lines"] >= 1
    code, out, _ = run(lib, "topic", "docx", "我的综述", "--json")
    assert code == 0
    assert (lib / "exports" / "topics" / "我的综述.docx").is_file()
    assert j(out)["export_path"] == "topics/我的综述.docx"


def test_topic_errors(lib: Path, llm: KnowledgeLLM, tmp_path: Path) -> None:
    code, out, _ = run(lib, "topic", "show", "不存在", "--json")
    assert code == 1 and j(out)["error"]["code"] == "source_missing"
    code, out, _ = run(lib, "topic", "docx", "不存在", "--json")
    assert code == 1 and j(out)["error"]["code"] == "source_missing"
    code, out, _ = run(lib, "topic", "check", "--json")  # 名字与 --file 都没给
    assert code == 1 and j(out)["error"]["code"] == "invalid_argument"
    code, out, _ = run(lib, "topic", "save", "x", "--file", str(tmp_path / "none.md"), "--json")
    assert code == 1 and j(out)["error"]["code"] == "source_missing"
    code, out, _ = run(lib, "topic", "list")
    assert code == 0 and "还没有" in out


# ---- paper regenerate ----


def test_regenerate_preview_is_default_and_changes_nothing(lib: Path, llm: KnowledgeLLM) -> None:
    before = note_bytes(lib, RUTH)
    code, out, _ = run(lib, "paper", "regenerate", "--citekey", RUTH, "--json")
    assert code == 0
    pv = j(out)
    assert [t["citekey"] for t in pv["plan"]["targets"]] == [RUTH]
    assert pv["estimated_calls"] == 1 and pv["many_calls"] is False and pv["notice"] is None
    assert note_bytes(lib, RUTH) == before and llm.count() == 0
    code, out, _ = run(lib, "paper", "regenerate", "--citekey", RUTH)
    assert code == 0 and "--apply" in out


def test_regenerate_preview_warns_when_over_20_calls(
    lib: Path, llm: KnowledgeLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(knowledge_ops, "LLM_CALL_NOTICE_THRESHOLD", 0)  # 样例库太小，降低阈值
    code, out, _ = run(lib, "paper", "regenerate", "--citekey", RUTH)
    assert code == 0
    assert any(ln.startswith("【注意】预计调用 LLM 1 次") for ln in out.splitlines())  # 单独一行
    code, out, _ = run(lib, "paper", "regenerate", "--citekey", RUTH, "--json")
    assert j(out)["many_calls"] is True and "预计调用 LLM 1 次" in j(out)["notice"]


def test_regenerate_apply_rewrites_note(lib: Path, llm: KnowledgeLLM) -> None:
    before = read_note(lib / "notes" / f"{RUTH}.md", [])
    code, out, _ = run(lib, "paper", "regenerate", "--citekey", RUTH, "--apply", "--json")
    assert code == 0, out
    assert j(out)["report"]["regenerated"] == [RUTH]
    after = read_note(lib / "notes" / f"{RUTH}.md", [])
    assert after.paper.title == before.paper.title  # 保护字段不动
    assert after.paper.type == "computational"  # 抽取字段被替换成替身回复
    assert llm.count("extract") >= 1


def test_regenerate_apply_without_key_fails(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_llm(monkeypatch, None)
    before = note_bytes(lib, RUTH)
    code, out, _ = run(lib, "paper", "regenerate", "--citekey", RUTH, "--apply", "--json")
    assert code == 1 and j(out)["status"] == "failed"
    assert note_bytes(lib, RUTH) == before


# ---- perf ----


def test_perf_extract_preview_then_apply_and_query(lib: Path, llm: KnowledgeLLM) -> None:
    csv = lib / "data" / "performance.csv"
    before = csv.read_bytes()
    code, out, _ = run(lib, "perf", "extract", "--citekey", RUTH, "--json")
    assert code == 0
    pv = j(out)
    assert pv["estimated_calls"] == pv["plan"]["estimated_calls"] and pv["many_calls"] is False
    assert csv.read_bytes() == before and llm.count() == 0

    code, out, _ = run(lib, "perf", "extract", "--citekey", NICKEL, "--force", "--apply", "--json")
    assert code == 0, out
    assert j(out)["report"]["rows_written"] == 1 and llm.count("perf") == 1

    code, out, _ = run(lib, "perf", "query", "--citekey", NICKEL, "--json")
    rows = j(out)
    assert code == 0 and [r["citekey"] for r in rows] == [NICKEL]
    assert rows[0]["overpotential_mV"] == 250
    code, out, _ = run(
        lib, "perf", "query", "--citekey", NICKEL, "--range", "overpotential_mV=:300"
    )
    assert code == 0 and "共 1 行" in out
    code, out, _ = run(
        lib, "perf", "query", "--citekey", NICKEL, "--range", "overpotential_mV=300:"
    )
    assert code == 0 and "共 0 行" in out


def test_perf_extract_preview_warns_when_over_20_calls(
    lib: Path, llm: KnowledgeLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(knowledge_ops, "LLM_CALL_NOTICE_THRESHOLD", 0)
    code, out, _ = run(lib, "perf", "extract", "--citekey", RUTH, "--force")
    assert code == 0
    assert any(ln.startswith("【注意】预计调用 LLM 1 次") for ln in out.splitlines())


def test_perf_query_errors(lib: Path, llm: KnowledgeLLM) -> None:
    for bad in ("overpotential_mV", "overpotential_mV=1-2", "overpotential_mV=a:2"):
        code, out, _ = run(lib, "perf", "query", "--range", bad, "--json")
        assert code == 1 and j(out)["error"]["code"] == "invalid_argument", bad
    code, out, _ = run(lib, "perf", "query", "--range", "no_such_col=1:2", "--json")
    assert code == 1 and j(out)["error"]["code"] == "invalid_argument"
    code, out, _ = run(lib, "perf", "query", "--test-type", "bogus", "--json")
    assert code == 1 and j(out)["error"]["code"] == "invalid_argument"


def test_job_resume_rebuilds_new_kinds(lib: Path, llm: KnowledgeLLM) -> None:
    """`job resume` 按种类名查注册表：性能抽取任务取消后能续跑并正常输出。"""
    sc = ServiceContext.open(lib)
    try:
        params = {"selection": {"citekeys": [NICKEL]}, "limit": 20, "force": True}
        rec = sc.state.job_create("performance", params)
        sc.state.job_update(rec.id, status="running")
        sc.state.job_update(rec.id, status="cancelled", message="已取消")
    finally:
        sc.close()
    code, out, _ = run(lib, "job", "resume", rec.id)
    assert code == 0, out
    assert "写入 1 行" in out and llm.count("perf") == 1
