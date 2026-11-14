"""Crossref 客户端（规格 04 第 3.2 节）。"""

from __future__ import annotations

import re
import unicodedata
from datetime import timedelta
from typing import Any
from urllib.parse import quote

from papernest.adapters.base import AuthorName, TitleMatch, WorkMeta
from papernest.adapters.http import HttpClient
from papernest.core.models import normalize_doi
from papernest.core.textsim import is_missing_title, strip_html, title_similarity

BASE = "https://api.crossref.org/works"
# 只采信正式期刊文章；预印本（posted-content）等不采信
ADOPTED_TYPES = frozenset({"journal-article"})
_YEAR_KEYS = ("published-print", "published-online", "published", "issued")


def clean_text(s: str) -> str:
    return unicodedata.normalize("NFC", strip_html(s))


def select_year(message: dict[str, Any]) -> int | None:
    """出版年份的单一取值规则；不取 created（DOI 注册日期，可能早于正式发表）。"""
    for key in _YEAR_KEYS:
        try:
            year = message[key]["date-parts"][0][0]
        except (KeyError, IndexError, TypeError):
            continue
        if isinstance(year, int):
            return year
    return None


def _first(value: Any) -> str | None:
    if isinstance(value, list) and value:
        value = value[0]
    if isinstance(value, str) and value.strip():
        return clean_text(value)
    return None


def _authors(items: Any) -> list[AuthorName]:
    out: list[AuthorName] = []
    for a in items or []:
        if not isinstance(a, dict):
            continue
        given, family = a.get("given"), a.get("family")
        if given or family:
            out.append(AuthorName(given=given or None, family=family or None))
        elif a.get("name"):
            out.append(AuthorName(literal=a["name"]))
    return out


def to_work(message: dict[str, Any]) -> WorkMeta | None:
    title = _first(message.get("title"))
    if title is None:
        return None
    abstract = message.get("abstract")
    return WorkMeta(
        source="crossref",
        doi=normalize_doi(message.get("DOI")),
        title=title,
        authors=_authors(message.get("author")),
        year=select_year(message),
        journal=_first(message.get("container-title")),
        journal_short=_first(message.get("short-container-title")),
        volume=message.get("volume") or None,
        issue=message.get("issue") or None,
        pages=message.get("page") or message.get("article-number") or None,
        work_type=message.get("type") or "",
        issn=[s for s in message.get("ISSN") or [] if isinstance(s, str)],
        abstract=clean_text(abstract) if isinstance(abstract, str) and abstract.strip() else None,
        url=message.get("URL") or None,
    )


class CrossrefApi:
    def __init__(self, http: HttpClient) -> None:
        self._http = http

    def by_doi(self, doi: str) -> WorkMeta | None:
        norm = normalize_doi(doi)
        if norm is None:
            return None
        res = self._http.get_json(f"{BASE}/{quote(norm, safe='/')}", cache_ttl=timedelta(days=30))
        if res.status == 404 or not isinstance(res.data, dict):
            return None
        message = res.data.get("message")
        return to_work(message) if isinstance(message, dict) else None

    def search_title(self, title: str, *, threshold: float) -> TitleMatch | None:
        if is_missing_title(title):
            return None
        res = self._http.get_json(
            BASE,
            {"query.bibliographic": re.sub(r"\s+", " ", title).strip(), "rows": "5"},
            cache_ttl=timedelta(days=1),
        )
        if not isinstance(res.data, dict):
            return None
        items = (res.data.get("message") or {}).get("items") or []
        best: TitleMatch | None = None
        for item in items:
            if not isinstance(item, dict) or item.get("type") not in ADOPTED_TYPES:
                continue
            work = to_work(item)
            if work is None:
                continue
            sim = title_similarity(title, work.title)
            if best is None or sim > best.similarity:
                best = TitleMatch(work=work, similarity=sim)
        if best is not None and best.similarity >= threshold:
            return best
        return None
