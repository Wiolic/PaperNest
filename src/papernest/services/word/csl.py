"""Paper → CSL-JSON（规格 10 第 0.1、3.2 节）。纯函数。"""

from __future__ import annotations

from typing import Any

from papernest.core.models import Paper
from papernest.core.vocab import Vocab
from papernest.services.exports import has_cjk, split_person_name

# 与 exports 的 BibTeX/RIS 映射同表（规格 0.1）
_CSL_TYPE = {
    "article": "article-journal",
    "review": "article-journal",
    "conference": "paper-conference",
    "preprint": "article",
    "chapter": "chapter",
    "book": "book",
    "thesis": "thesis",
    "webpage": "webpage",
    # 第 1 段核对：映射为 article 时 Nature 把它当预印本输出残缺（"Preprint at."）
    "other": "document",
}
_PUBLISHER_TYPES = frozenset({"book", "thesis"})
_RANGE_SEP = ("-", "–", "—")


def _is_article_number(pages: str) -> bool:
    """无区间分隔符且含字母或长度 ≥ 5 视为文章号（规格 3.2）。"""
    p = pages.strip()
    if any(c in p for c in _RANGE_SEP):
        return False
    return any(c.isalpha() for c in p) or len(p) >= 5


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
        # 文章号两个字段都写：各样式按自己的宏取 page 或 number
        if _is_article_number(paper.pages):
            out["number"] = paper.pages
    if paper.doi:
        out["DOI"] = paper.doi
    # 其他类型有 DOI 时不写 URL，避免 APA 等样式把网址再印一遍（10b 第 1 节）
    if paper.url and (entry_type == "webpage" or not paper.doi):
        out["URL"] = paper.url
    if paper.accessed is not None:
        a = paper.accessed
        out["accessed"] = {"date-parts": [[a.year, a.month, a.day]]}
    if paper.year is not None:
        out["issued"] = {"date-parts": [[paper.year]]}
    # 多语言 layout（规格 3.3a）按它选变体；标题含中日韩字符视为中文
    out["language"] = "zh" if has_cjk(paper.title) else "en"
    return out
