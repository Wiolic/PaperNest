"""word 命令组（规格 10 第 10 节）：FakeWord 注入，`--json` 与文字输出；不连 Word、不触网。"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import keyring
import pytest
from typer.testing import CliRunner

from papernest.interfaces.cli.main import app
from papernest.services.context import ServiceContext
from papernest.services.word.port import WordPort
from tests.fakes.word import FakeDoc, FakeWord, Para
from tests.helpers.word_env import (
    CK1,
    CK2,
    S1,
    main_doc,
    make_llm,
    make_sel_llm,
    not_running,
    prepare_word_library,
    write_citemap,
)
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
    return prepare_word_library(small_lib_path)


def inject(monkeypatch: pytest.MonkeyPatch, word: FakeWord | Callable[[], WordPort]) -> None:
    """CLI 里打开的 ServiceContext 一律带上 FakeWord 与替身 LLM（含 online 装配）。"""
    getter: Callable[[], WordPort] = (lambda: word) if isinstance(word, FakeWord) else word
    orig = ServiceContext.open
    llm = make_llm()

    def opened(root: Path, *, adapters: str = "none") -> ServiceContext:
        ctx = orig(root, adapters="none")
        ctx.llm = llm  # type: ignore[assignment]
        ctx.word = getter
        return ctx

    monkeypatch.setattr(ServiceContext, "open", staticmethod(opened))


@pytest.fixture
def env(
    monkeypatch: pytest.MonkeyPatch, lib: Path, tmp_path: Path
) -> tuple[Path, FakeWord, FakeDoc]:
    doc = main_doc(tmp_path / "docs")
    word = FakeWord([doc])
    inject(monkeypatch, word)
    return lib, word, doc


def run(lib: Path, *args: str) -> tuple[int, str, str]:
    r = runner.invoke(app, ["--library", str(lib), *args])
    return r.exit_code, r.stdout, r.stderr


def j(out: str) -> Any:
    return json.loads(out)


def test_status_and_styles(env: tuple[Path, FakeWord, FakeDoc]) -> None:
    lib, _, doc = env
    code, out, _ = run(lib, "word", "status", "--json")
    assert code == 0, out
    assert [d["name"] for d in j(out)["documents"]] == [doc.info.name]
    code, out, _ = run(lib, "word", "status")
    assert code == 0 and doc.info.name in out
    code, out, _ = run(lib, "word", "status", "--doc", "论文", "--json")
    assert code == 0 and j(out)["document"]["name"] == doc.info.name
    code, out, _ = run(lib, "word", "styles", "--json")
    assert code == 0 and "american-chemical-society" in {s["id"] for s in j(out)}


def test_insert_refresh_style_bibliography_here(env: tuple[Path, FakeWord, FakeDoc]) -> None:
    lib, _, doc = env
    code, out, _ = run(lib, "word", "insert", CK1, CK2, "--json")
    assert code == 0, out
    res = j(out)
    assert res["merged"] is False and res["refresh"]["document"] == doc.info.name
    code, out, _ = run(lib, "word", "insert", CK1)  # 文字输出写明文档
    assert code == 0 and f"文档：{doc.info.name}" in out
    code, out, _ = run(lib, "word", "refresh", "--json")
    assert code == 0 and j(out)["document"] == doc.info.name
    code, out, _ = run(lib, "word", "style", "ieee", "--doc", doc.info.key, "--json")
    assert code == 0 and j(out)["style"] == "ieee"
    code, out, _ = run(lib, "word", "bibliography-here", "--json")
    assert code == 0 and j(out)["references"] >= 1


def test_insert_no_merge_flag_and_errors(env: tuple[Path, FakeWord, FakeDoc]) -> None:
    lib, _, doc = env
    assert run(lib, "word", "insert", CK1, "--json")[0] == 0
    ctl = doc.cite_controls()[0]
    doc.put_cursor_after(ctl.handle)
    code, out, _ = run(lib, "word", "insert", CK2, "--no-merge", "--json")
    assert code == 0 and j(out)["merged"] is False and len(doc.cite_controls()) == 2
    code, out, _ = run(lib, "word", "insert", "2099-No-Such", "--json")
    assert code == 1 and j(out)["error"]["code"] == "citekey_not_found"
    code, out, _ = run(lib, "word", "style", "no-such-style", "--json")
    assert code == 1 and j(out)["error"]["code"] == "invalid_argument"


def test_word_not_running_json_error(monkeypatch: pytest.MonkeyPatch, lib: Path) -> None:
    inject(monkeypatch, not_running)
    code, out, _ = run(lib, "word", "status", "--json")
    assert code == 1
    e = j(out)["error"]
    assert e["code"] == "word_unavailable" and e["details"]["reason"] == "not_running"
    code, _, err = run(lib, "word", "refresh")
    assert code == 1 and "Word" in err


def test_autocite_estimate_and_confirmation(
    monkeypatch: pytest.MonkeyPatch, lib: Path, env: tuple[Path, FakeWord, FakeDoc]
) -> None:
    lib, _, _ = env
    code, out, _ = run(lib, "word", "autocite", "--estimate", "--json", "--citekey", CK1)
    assert code == 0, out
    est = j(out)
    assert est["chunks"] == 1 and est["needs_confirmation"] is False

    big = FakeDoc("大文档.docx", [f"{i} " + "word " * 900 for i in range(3)])
    inject(monkeypatch, FakeWord([big]))
    code, _, err = run(lib, "word", "autocite", "--citekey", CK1)
    assert code == 1 and "--yes" in err


def test_autocite_job_then_apply_uses_default_keys(env: tuple[Path, FakeWord, FakeDoc]) -> None:
    lib, _, doc = env
    code, out, _ = run(lib, "word", "autocite", "--json", "--citekey", CK1, "--citekey", CK2)
    assert code == 0, out
    rec = j(out)
    assert rec["status"] == "succeeded" and "apply" not in rec
    assert doc.cite_controls() == []  # 不加 --apply 不写文档

    code, out, _ = run(lib, "word", "autocite", "--apply", "--json", "--citekey", CK1)
    assert code == 0, out
    res = j(out)
    inserted = res["apply"]["inserted"]
    assert inserted and len(doc.cite_controls()) == len(inserted)
    assert res["apply"]["not_located"] == [] and len(doc.undo_records) == 1


def test_autocite_selection_only_without_selection_fails(
    env: tuple[Path, FakeWord, FakeDoc],
) -> None:
    lib, _, _ = env
    code, out, _ = run(lib, "word", "autocite", "--selection-only", "--json", "--citekey", CK1)
    assert code == 1
    assert j(out)["error"]["code"] == "invalid_argument"


def _sel_env(monkeypatch: pytest.MonkeyPatch, lib: Path, tmp_path: Path) -> tuple[Path, FakeDoc]:
    doc = main_doc(tmp_path / "docs")
    doc.set_cursor(1, 0, select=len(S1))
    word = FakeWord([doc])
    orig = ServiceContext.open
    llm = make_sel_llm()

    def opened(root: Path, *, adapters: str = "none") -> ServiceContext:
        ctx = orig(root, adapters="none")
        ctx.llm = llm  # type: ignore[assignment]
        ctx.word = lambda: word
        return ctx

    monkeypatch.setattr(ServiceContext, "open", staticmethod(opened))
    return lib, doc


def test_cite_selection_target(monkeypatch: pytest.MonkeyPatch, lib: Path, tmp_path: Path) -> None:
    lib, doc = _sel_env(monkeypatch, lib, tmp_path)
    code, out, _ = run(lib, "word", "cite-selection", "--target", "--json")
    assert code == 0, out
    assert j(out)["sentence"] == S1 and j(out)["anchor"]
    code, out, _ = run(lib, "word", "cite-selection", "--target")
    assert code == 0 and S1 in out and doc.info.name in out
    doc.set_cursor(0, 0, select=3)
    code, out, _ = run(lib, "word", "cite-selection", "--target", "--json")
    assert code == 1 and j(out)["error"]["code"] == "invalid_argument"


def test_cite_selection_lists_then_apply_inserts_first_support(
    monkeypatch: pytest.MonkeyPatch, lib: Path, tmp_path: Path
) -> None:
    lib, doc = _sel_env(monkeypatch, lib, tmp_path)
    code, out, _ = run(lib, "word", "cite-selection", "--citekey", CK1, "--citekey", CK2)
    assert code == 0, out
    assert f"support  {CK1}" in out and f"默认引用：{CK1}" in out and "--apply" in out
    assert doc.cite_controls() == []  # 不加 --apply 不写文档

    code, _, _ = run(lib, "word", "cite-selection", "--json", "--tag", "x", "--top", "--max", "20")
    assert code in (0, 1) and doc.cite_controls() == []  # 别名 --top/--max 可解析，且不写文档
    code, out, _ = run(lib, "word", "cite-selection", "--apply", "--json", "--citekey", CK1)
    assert code == 0, out
    res = j(out)
    assert res["apply"]["inserted"] is True and res["apply"]["at_caret"] is False
    assert len(doc.cite_controls()) == 1 and len(doc.undo_records) == 1


def test_cite_selection_confirmation(
    monkeypatch: pytest.MonkeyPatch, lib: Path, tmp_path: Path
) -> None:
    lib, doc = _sel_env(monkeypatch, lib, tmp_path)
    code, _, err = run(lib, "word", "cite-selection", "--max", "200")
    assert code == 1 and "--yes" in err


def test_plain_preview_and_apply(env: tuple[Path, FakeWord, FakeDoc]) -> None:
    lib, word, doc = env
    code, out, _ = run(lib, "word", "plain", "--json")
    assert code == 0, out
    plan = j(out)
    assert plan["doc_name"] == doc.info.name and not Path(plan["copy_path"]).exists()
    assert word.opened_files == []  # 预览不开副本
    code, out, _ = run(lib, "word", "plain", "--apply", "--json")
    assert code == 0, out
    assert Path(j(out)["path"]).is_file() and len(word.opened_files) == 1


def test_upgrade_legacy_preview_and_apply(
    monkeypatch: pytest.MonkeyPatch, lib: Path, tmp_path: Path
) -> None:
    doc = FakeDoc(
        "旧稿.docx",
        ["正文引用[1]与[2]。", Para(["References"], "标题 1"), "旧条目一", "旧条目二"],
        path=str(tmp_path / "旧稿.docx"),
    )
    inject(monkeypatch, FakeWord([doc]))
    code, out, _ = run(lib, "word", "upgrade-legacy", "--json")
    assert code == 1 and j(out)["error"]["code"] == "not_found"
    write_citemap(doc, [CK1, CK2])
    code, out, _ = run(lib, "word", "upgrade-legacy", "--json")
    assert code == 0 and len(j(out)["markers"]) == 2 and doc.cite_controls() == []
    code, out, _ = run(lib, "word", "upgrade-legacy", "--apply", "--json")
    assert code == 0, out
    assert j(out)["converted"] == 2 and len(doc.cite_controls()) == 2
