"""OpenAlex 客户端（规格 04 第 3.3 节）；阶段 8 的查新只用这里的客户端与转换。"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any, Literal

from papernest.adapters.base import AuthorName, JobHandleLike, SourceRef, WorkMeta
from papernest.adapters.http import HttpClient
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import normalize_doi
from papernest.core.textsim import normalize_journal_name, strip_html

BASE = "https://api.openalex.org"
MAX_SOURCE_IDS = 50


def restore_abstract(index: Any) -> str | None:
    """倒排索引 {词: [位置…]} 还原成原文。"""
    if not isinstance(index, dict) or not index:
        return None
    slots: dict[int, str] = {}
    for word, positions in index.items():
        for p in positions or []:
            if isinstance(p, int):
                slots[p] = word
    if not slots:
        return None
    return " ".join(slots[i] for i in sorted(slots))


def _parse_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def to_work(d: dict[str, Any]) -> WorkMeta | None:
    title = d.get("title") or d.get("display_name")
    if not isinstance(title, str) or not title.strip():
        return None
    title = unicodedata.normalize("NFC", strip_html(title))
    loc = d.get("primary_location") or {}
    src = loc.get("source") or {}
    biblio = d.get("biblio") or {}
    first, last = biblio.get("first_page"), biblio.get("last_page")
    pages = None
    if first:
        pages = f"{first}-{last}" if last and last != first else str(first)
    authors = []
    for a in d.get("authorships") or []:
        name = (a.get("author") or {}).get("display_name")
        if name:
            authors.append(AuthorName(literal=name))
    year = d.get("publication_year")
    oa = d.get("open_access") or {}
    best = d.get("best_oa_location") or {}
    raw_id = d.get("id")
    is_oa = oa.get("is_oa")
    return WorkMeta(
        source="openalex",
        doi=normalize_doi(d.get("doi")),
        title=title,
        authors=authors,
        year=year if isinstance(year, int) else None,
        journal=src.get("display_name") or None,
        volume=biblio.get("volume") or None,
        issue=biblio.get("issue") or None,
        pages=pages,
        work_type=d.get("type") or "",
        issn=[s for s in src.get("issn") or [] if isinstance(s, str)],
        abstract=restore_abstract(d.get("abstract_inverted_index")),
        url=loc.get("landing_page_url") or None,
        openalex_id=raw_id.rsplit("/", 1)[-1] if isinstance(raw_id, str) and raw_id else None,
        publication_date=_parse_date(d.get("publication_date")),
        is_oa=is_oa if isinstance(is_oa, bool) else None,
        oa_url=best.get("pdf_url") or oa.get("oa_url") or None,
        landing_url=loc.get("landing_page_url") or None,
    )


class OpenAlexApi:
    def __init__(self, http: HttpClient, contact_email: str = "") -> None:
        self._http = http
        self._email = contact_email

    def _params(self, params: dict[str, str] | None = None) -> dict[str, str]:
        out = dict(params or {})
        if self._email:
            out["mailto"] = self._email
        return out

    def work_by_doi(self, doi: str) -> WorkMeta | None:
        norm = normalize_doi(doi)
        if norm is None:
            return None
        res = self._http.get_json(
            f"{BASE}/works/https://doi.org/{norm}",
            self._params(),
            cache_ttl=timedelta(days=30),
        )
        if res.status == 404 or not isinstance(res.data, dict):
            return None
        return to_work(res.data)

    def find_source(self, journal_name: str) -> SourceRef | None:
        want = normalize_journal_name(journal_name)
        res = self._http.get_json(
            f"{BASE}/sources",
            self._params({"search": journal_name}),
            cache_ttl=timedelta(days=30),
        )
        if not isinstance(res.data, dict):
            return None
        for item in res.data.get("results") or []:
            names = [item.get("display_name") or "", *(item.get("alternate_titles") or [])]
            if any(n and normalize_journal_name(n) == want for n in names):
                return SourceRef(
                    id=str(item["id"]).rsplit("/", 1)[-1],
                    display_name=item.get("display_name") or journal_name,
                    issn_l=item.get("issn_l") or None,
                )
        return None

    def _works_filter_params(
        self,
        *,
        search: str | None,
        source_ids: list[str],
        from_date: date | None,
        to_date: date | None,
        search_scope: Literal["title_abstract", "all"],
        work_types: list[str] | None,
    ) -> dict[str, str]:
        if len(source_ids) > MAX_SOURCE_IDS:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                f"一次最多查询 {MAX_SOURCE_IDS} 个期刊，请分批",
                {"count": len(source_ids)},
            )
        filters: list[str] = []
        if source_ids:
            filters.append("primary_location.source.id:" + "|".join(source_ids))
        if from_date:
            filters.append(f"from_publication_date:{from_date.isoformat()}")
        if to_date:
            filters.append(f"to_publication_date:{to_date.isoformat()}")
        params: dict[str, str] = {}
        # filter 值里逗号是分隔符，检索式里的逗号要先去掉
        q = " ".join((search or "").replace(",", " ").split())
        if search and q:
            if search_scope == "title_abstract":
                filters.append("title_and_abstract.search:" + q)
            else:
                params["search"] = search
        if work_types:
            filters.append("type:" + "|".join(work_types))
        if filters:
            params["filter"] = ",".join(filters)
        return params

    def iter_works(
        self,
        *,
        search: str | None,
        source_ids: list[str],
        from_date: date | None,
        to_date: date | None,
        search_scope: Literal["title_abstract", "all"] = "title_abstract",
        work_types: list[str] | None = None,
        job: JobHandleLike | None = None,
    ) -> Iterator[WorkMeta]:
        base = self._works_filter_params(
            search=search,
            source_ids=source_ids,
            from_date=from_date,
            to_date=to_date,
            search_scope=search_scope,
            work_types=work_types,
        )
        # 不用 cursor 分页：无 API key 时 OpenAlex 对 cursor 第 2 页返回 401，page 分页正常。
        # page 分页上限是 page * per_page <= 10000，取满 10000 条即停（更多命中需缩小检索式）。
        per_page = 200
        max_pages = 10000 // per_page
        fetched = 0
        for page in range(1, max_pages + 1):
            params = {"per-page": str(per_page), "page": str(page), **base}
            res = self._http.get_json(f"{BASE}/works", self._params(params))
            data = res.data if isinstance(res.data, dict) else {}
            results = data.get("results") or []
            for item in results:
                work = to_work(item) if isinstance(item, dict) else None
                if work is not None:
                    yield work
            fetched += len(results)
            count = (data.get("meta") or {}).get("count")
            if not results:
                return
            if isinstance(count, int):
                if fetched >= count:
                    return
            elif len(results) < per_page:
                return
            if page < max_pages and job is not None:
                job.check_cancelled()

    def count_works(
        self,
        *,
        search: str | None,
        source_ids: list[str],
        from_date: date | None,
        to_date: date | None,
        search_scope: Literal["title_abstract", "all"] = "title_abstract",
        work_types: list[str] | None = None,
    ) -> int:
        base = self._works_filter_params(
            search=search,
            source_ids=source_ids,
            from_date=from_date,
            to_date=to_date,
            search_scope=search_scope,
            work_types=work_types,
        )
        res = self._http.get_json(
            f"{BASE}/works",
            self._params({"per-page": "1", **base}),
            cache_ttl=timedelta(hours=1),
        )
        data = res.data if isinstance(res.data, dict) else {}
        count = (data.get("meta") or {}).get("count")
        return count if isinstance(count, int) else 0
