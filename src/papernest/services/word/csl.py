"""Paper → CSL-JSON（规格 10 第 0.1、3.2 节）。纯函数。"""

from __future__ import annotations

from typing import Any

from papernest.core.models import Paper
from papernest.core.vocab import Vocab
from papernest.services.exports import split_person_name

# 与 exports 的 BibTeX/RIS 映射同表（规格 0.1）
_CSL_TYPE = {
    "article": "article-journal",
    "review": "article-journal",
    "conference": "paper-conference",
    "preprint": "article",
    "chapter": "chapter",
    "book": "book",
    "thesis": "thesis",
    "other": "article",
}
_PUBLISHER_TYPES = frozenset({"book", "thesis"})


def paper_to_csl(paper: Paper, journals: Vocab) -> dict[str, Any]:
    entry_type = str(paper.entry_type)
    out: dict[str, Any] = {
        "id": paper.citekey,
        "type": _CSL_TYPE.get(entry_type, "article-journal"),
        "title": paper.title,
    }
    if entry_type == "preprint":
        out["genre"] = "Preprint"
    if paper.authors:
        out["author"] = [dict(split_person_name(a)) for a in paper.authors if a.strip()]
    if paper.journal:
        if entry_type in _PUBLISHER_TYPES:
            out["publisher"] = paper.journal
        else:
            out["container-title"] = paper.journal
            entry = journals.journal(paper.journal)
            if entry and entry.iso_abbr:
                out["container-title-short"] = entry.iso_abbr
    if paper.volume:
        out["volume"] = paper.volume
    if paper.issue:
        out["issue"] = paper.issue
    if paper.pages:
        out["page"] = paper.pages
    if paper.doi:
        out["DOI"] = paper.doi
    if paper.year is not None:
        out["issued"] = {"date-parts": [[paper.year]]}
    return out
