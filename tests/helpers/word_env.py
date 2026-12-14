"""Word 三入口测试共用：FakeWord 文档、替身 LLM、带 word 的 ServiceContext 工厂。"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from papernest.core.errors import word_unavailable
from papernest.services.context import ServiceContext
from papernest.services.papers import PaperSelection
from papernest.services.word.port import WordPort
from tests.fakes.word import FakeDoc, FakeWord, Para
from tests.unit.test_citations import CK1, CK2, CK3, StubLLM, verdicts

S1 = "Ruthenium oxide catalysts are stable in acid media over long periods."
S2 = "Their activity depends strongly on the surface structure of the oxide."
S3 = "Membrane conductivity reaches 0.12 S cm-1 at 80 C in the tested cell."
P_BODY = f"{S1} {S2} Zebrafish models were not used in this particular study."
SELECTION = PaperSelection(citekeys=[CK1, CK2, CK3])

__all__ = [
    "CK1",
    "CK2",
    "CK3",
    "P_BODY",
    "S1",
    "S2",
    "S3",
    "SELECTION",
    "make_llm",
    "make_sel_llm",
    "main_doc",
    "not_running",
    "prepare_word_library",
    "word_ctx_factory",
    "write_citemap",
]


def prepare_word_library(root: Path) -> Path:
    """给笔记补上方法要点与关键图表两节（自动建议的检索与判断要用）。"""
    for note in sorted((root / "notes").glob("*.md")):
        with note.open("a", encoding="utf-8", newline="\n") as f:
            f.write(f"\n## 方法要点\nMETHOD-{note.stem}。\n\n## 关键图表与数据\nruthenium 数据。\n")
    return root


def make_llm() -> StubLLM:
    claims = {
        "claims": [
            {"text": t, "needs_citation": True, "keyword_regex": "ruthenium"} for t in (S1, S3)
        ]
    }
    return StubLLM(segment=claims, judge=verdicts({CK1: "support"}))


def make_sel_llm() -> StubLLM:
    """选中一句引文献（10g）：句子模式只有一条论点。"""
    claims = {"claims": [{"text": S1, "needs_citation": True, "keyword_regex": "ruthenium"}]}
    return StubLLM(segment=claims, judge=verdicts({CK1: "support"}))


def main_doc(folder: Path, name: str = "论文.docx", *, on_disk: bool = True) -> FakeDoc:
    """一份有标题、两段正文、参考文献标题的虚构文档；落盘一个占位文件（纯文本副本要读它）。"""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if on_disk:
        path.write_bytes(b"fake docx bytes")
    return FakeDoc(
        name,
        [
            Para(["Introduction"], "标题 1"),
            P_BODY,
            f"The membrane section follows. {S3}",
            Para(["References"], "标题 1"),
            "Smith, J. Ruthenium acid stability. J. Am. Chem. Soc. 2021, 143, 1-10, long entry.",
        ],
        path=str(path) if on_disk else None,
    )


def write_citemap(doc: FakeDoc, keys: list[str], style: str = "numbered") -> Path:
    assert doc.info.path
    p = Path(doc.info.path)
    out = p.with_name(p.stem + ".citemap.json")
    out.write_text(
        json.dumps({"style": style, "map": {k: i + 1 for i, k in enumerate(keys)}}),
        encoding="utf-8",
    )
    return out


def not_running() -> WordPort:
    raise word_unavailable("not_running")


def word_ctx_factory(
    root: Path,
    word: FakeWord | Callable[[], WordPort],
    llm: StubLLM | None = None,
) -> Callable[[], ServiceContext]:
    getter: Callable[[], WordPort] = (lambda: word) if isinstance(word, FakeWord) else word

    def factory() -> ServiceContext:
        ctx = ServiceContext.open(root)
        ctx.llm = llm  # type: ignore[assignment]
        ctx.word = getter
        return ctx

    return factory
