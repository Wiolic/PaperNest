"""阶段 10 样式核对用的虚构条目与期望文字的读取、标记转换。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from papernest.core.models import Paper
from papernest.core.vocab import JournalEntry, Vocab
from papernest.services.word.csl import paper_to_csl
from papernest.services.word.render import Run

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "word"


def _paper(data: dict[str, Any]) -> Paper:
    base: dict[str, Any] = {
        "authors": [],
        "year": None,
        "journal": None,
        "doi": None,
        "volume": None,
        "issue": None,
        "pages": None,
        "entry_type": "article",
        "type": None,
        "tags": [],
        "keywords": [],
        "methods": "",
        "characterization": [],
        "characterization_unmapped": [],
        "system": "",
        "status": "unread",
        "rating": None,
        "related": [],
        "si_files": [],
        "added": datetime(2024, 1, 1, 0, 0, 0),
    }
    return Paper.model_validate({**base, **data})


def load_items() -> tuple[list[Paper], Vocab]:
    raw = yaml.safe_load((FIXTURES / "items.yaml").read_text(encoding="utf-8"))
    journals = [JournalEntry(**j) for j in raw["journals"]]
    vocab = Vocab(Path("."), [], journals, [], [])
    return [_paper(d) for d in raw["items"]], vocab


def load_csl_items() -> dict[str, dict[str, Any]]:
    papers, vocab = load_items()
    return {p.citekey: paper_to_csl(p, vocab) for p in papers}


def load_cites() -> list[list[str]]:
    raw = yaml.safe_load((FIXTURES / "cites.yaml").read_text(encoding="utf-8"))
    return [list(c) for c in raw["cites"]]


def runs_markup(runs: Sequence[Run]) -> str:
    """Runs → 期望文件使用的可读标记（见 expected/*.txt 头注释）。"""
    out = []
    for r in runs:
        t = r.text
        if r.small_caps:
            t = f"~{{{t}}}"
        if r.subscript:
            t = f"_{{{t}}}"
        if r.superscript:
            t = f"^{{{t}}}"
        if r.italic:
            t = f"*{t}*"
        if r.bold:
            t = f"**{t}**"
        out.append(t)
    return "".join(out)


def load_expected(style_id: str) -> tuple[list[str], list[str]]:
    section = ""
    cites: list[str] = []
    bib: list[str] = []
    for line in (
        (FIXTURES / "expected" / f"{style_id}.txt").read_text(encoding="utf-8").splitlines()
    ):
        if line.startswith("#") or not line.strip():
            continue
        if line in ("[citations]", "[bibliography]"):
            section = line
            continue
        _, _, text = line.partition(": ")
        (cites if section == "[citations]" else bib).append(text)
    return cites, bib
