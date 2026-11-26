"""scripts/compare_ingest.py：两个虚构库的对比报告。"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

from papernest.core.library import Library
from papernest.core.note_io import read_note, write_note
from tests.conftest import SMALL

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "compare_ingest.py"
A = "2023-JACS-Nickel-Catalyst-Selective"
B = "2021-JACS-Ruthenium-Acid-Stability"


@pytest.fixture(scope="module")
def mod() -> ModuleType:
    spec = importlib.util.spec_from_file_location("compare_ingest", SCRIPT)
    assert spec and spec.loader
    m = importlib.util.module_from_spec(spec)
    sys.modules["compare_ingest"] = m
    spec.loader.exec_module(m)
    return m


@pytest.fixture
def libs(tmp_path: Path) -> tuple[Path, Path]:
    base, ev = tmp_path / "base", tmp_path / "eval"
    shutil.copytree(SMALL, base)
    shutil.copytree(SMALL, ev)
    lib = Library.open(ev)
    cfg = lib.config.note.sections
    # 评估库：A 改年份、期刊、tags、正文；B 改 citekey（文件名）与标题，DOI 不变
    na = read_note(lib.note_path(A), cfg)
    na.paper.year = 2022
    na.paper.journal = "Other Journal"
    na.paper.tags = ["电催化", "新标签"]
    na.sections[0].content = "评估库的总结。"
    write_note(lib.note_path(A), na)
    nb = read_note(lib.note_path(B), cfg)
    nb.paper.citekey = "2021-JACS-Ru-Acid"
    nb.paper.title = nb.paper.title + " revisited"
    write_note(lib.notes_dir / "2021-JACS-Ru-Acid.md", nb)
    lib.note_path(B).unlink()
    return base, ev


def test_auto_pairing_and_report(mod: ModuleType, libs: tuple[Path, Path], tmp_path: Path) -> None:
    out = tmp_path / "out" / "report.md"
    mod.run(libs[0], libs[1], None, out)
    text = out.read_text(encoding="utf-8")
    assert "按 DOI 对上" in text
    assert "按标题相似度对上" in text  # 笔记没有 DOI 的篇目只能靠标题
    sec_a = text.split(f"## {A}")[1].split("\n## ")[0]
    assert "| year | 2023 | 2022 | **不一致** |" in sec_a
    assert "| journal |" in sec_a and "Other Journal" in sec_a
    assert "仅评估库 新标签" in sec_a and "仅基准库 单原子" in sec_a
    assert "评估库的总结。" in sec_a
    assert "各小节字数" in sec_a
    sec_b = text.split("## 2021-JACS-Ru-Acid")[1].split("\n## ")[0]
    assert "对应方式：自动：按 DOI 对上" in sec_b
    assert (
        "| citekey | 2021-JACS-Ruthenium-Acid-Stability | 2021-JACS-Ru-Acid | **不一致** |" in sec_b
    )
    assert "| title |" in sec_b and "**不一致**" in sec_b
    assert "## 汇总" in text and "citekey 相同" in text
    n = len(Library.open(libs[1]).list_citekeys())
    assert f"共 {n} 篇待比，其中对上 {n} 篇" in text
    assert f"| year | {n - 1}/{n} |" in text


def test_map_file_and_unmatched(mod: ModuleType, libs: tuple[Path, Path], tmp_path: Path) -> None:
    m = tmp_path / "map.csv"
    m.write_text(f"base_citekey,eval_citekey\n{B},2021-JACS-Ru-Acid\nnope,{A}\n", encoding="utf-8")
    out = tmp_path / "r.md"
    mod.run(libs[0], libs[1], m, out)
    text = out.read_text(encoding="utf-8")
    assert "对应方式：对应表" in text
    assert "`nope` 在基准库不存在" in text
    assert "共 2 篇待比，其中对上 1 篇" in text
    assert "| year | 1/1 | 100% |" in text


def test_pipe_and_newline_escaped(mod: ModuleType) -> None:
    assert mod._cell("a|b\nc") == "a\\|b<br>c"
    assert mod._size(" a b\n c ") == 3


def test_unmatched_eval_note(mod: ModuleType, libs: tuple[Path, Path], tmp_path: Path) -> None:
    lib = Library.open(libs[1])
    cfg = lib.config.note.sections
    n = read_note(lib.note_path(A), cfg)
    n.paper.citekey = "2030-Nature-Brand-New"
    n.paper.title = "Completely different subject matter about whales"
    n.paper.doi = "10.5555/new.1"
    write_note(lib.notes_dir / "2030-Nature-Brand-New.md", n)
    out = tmp_path / "r.md"
    mod.run(libs[0], libs[1], None, out)
    text = out.read_text(encoding="utf-8")
    assert "未对上的评估库笔记：`2030-Nature-Brand-New`" in text
    assert "基准库里没有对应的笔记" in text


def test_out_inside_repo_refused(mod: ModuleType, libs: tuple[Path, Path]) -> None:
    with pytest.raises(SystemExit):
        mod.run(libs[0], libs[1], None, mod.REPO_ROOT / "report.md")


def test_main_cli(mod: ModuleType, libs: tuple[Path, Path], tmp_path: Path) -> None:
    out = tmp_path / "m.md"
    assert mod.main([str(libs[0]), str(libs[1]), "--out", str(out)]) == 0
    assert out.is_file()


def test_script_not_in_wheel() -> None:
    cfg = (SCRIPT.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert 'packages = ["src/papernest"]' in cfg and "scripts" not in cfg.split("[tool.hatch")[1]
