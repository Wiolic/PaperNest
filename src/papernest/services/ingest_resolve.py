"""Crossref 核实（规格 05 第 6 节）：把抽取结果变成最终元数据 `Resolved`。

只查 Crossref，不调 LLM；每个查询最多发一次（样例回放对多余请求会直接失败）。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from papernest.adapters.base import WorkMeta
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import normalize_doi
from papernest.core.textsim import is_missing_title, title_similarity
from papernest.prompts.ingest_extract import IngestExtraction
from papernest.services.context import ServiceContext

UNAVAILABLE_WARNING = "Crossref 不可用，元数据未核实"


class Resolved(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    journal: str | None = None
    doi: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    source: Literal["crossref_doi", "crossref_title", "llm"]
    doi_status: Literal["verified", "unverified", "conflict", "none"]
    warnings: list[str] = Field(default_factory=list)
    crossref_doi_title: str | None = None  # 抽取到的 DOI 在 Crossref 上对应的标题
    # 以下为实现补充，供 doi_unverified 审核展示与裁决（见 STATUS 待决定）
    extracted_doi: str | None = None
    found_doi: str | None = None  # Crossref 按标题找到的 DOI
    found_title: str | None = None
    found_work: dict[str, Any] | None = None  # 按标题找到的 WorkMeta，use_doi 时可直接采信


def clean_year(year: int | None) -> int | None:
    return year if year is not None and 1800 <= year <= 2100 else None


def _llm_fields(ex: IngestExtraction, fallback_title: str) -> dict[str, Any]:
    title = ex.title if ex.title and not is_missing_title(ex.title) else fallback_title
    return {
        "title": title,
        "authors": list(ex.authors),
        "year": clean_year(ex.year),
        "journal": ex.journal,
        "doi": normalize_doi(ex.doi),
        "volume": None,
        "issue": None,
        "pages": None,
    }


def fields_from_work(ex: IngestExtraction, work: WorkMeta, fallback_title: str) -> dict[str, Any]:
    """采信 Crossref：title、doi、journal、year、authors、卷期页以它为准；缺的项退回 LLM 的值。"""
    base = _llm_fields(ex, fallback_title)
    authors = [a for a in (x.display() for x in work.authors) if a]
    return {
        "title": work.title or base["title"],
        "authors": authors or base["authors"],
        "year": clean_year(work.year) or base["year"],
        "journal": work.journal or base["journal"],
        "doi": normalize_doi(work.doi) or base["doi"],
        "volume": work.volume,
        "issue": work.issue,
        "pages": work.pages,
    }


class _Crossref:
    """包一层：未装配或 EXTERNAL_SERVICE 都视为不可用，其他错误照常抛。"""

    def __init__(self, ctx: ServiceContext, threshold: float) -> None:
        self.client = ctx.crossref
        self.threshold = threshold
        self.unavailable = self.client is None

    def by_doi(self, doi: str) -> WorkMeta | None:
        if self.client is None:
            return None
        try:
            return self.client.by_doi(doi)
        except PaperNestError as e:
            if e.code != ErrorCode.EXTERNAL_SERVICE:
                raise
            self.unavailable = True
            return None

    def search_title(self, title: str) -> tuple[WorkMeta, float] | None:
        if self.client is None or is_missing_title(title):
            return None
        try:
            m = self.client.search_title(title, threshold=self.threshold)
        except PaperNestError as e:
            if e.code != ErrorCode.EXTERNAL_SERVICE:
                raise
            self.unavailable = True
            return None
        return (m.work, m.similarity) if m else None


def resolve_metadata(ctx: ServiceContext, ex: IngestExtraction, fallback_title: str) -> Resolved:
    threshold = ctx.library.config.ingest.crossref_title_threshold
    cr = _Crossref(ctx, threshold)
    doi = normalize_doi(ex.doi)
    title = ex.title if ex.title and not is_missing_title(ex.title) else ""
    warnings: list[str] = list(ex.warnings)

    def done(
        source: Literal["crossref_doi", "crossref_title", "llm"],
        status: Literal["verified", "unverified", "conflict", "none"],
        fields: dict[str, Any],
        **extra: Any,
    ) -> Resolved:
        if cr.unavailable and UNAVAILABLE_WARNING not in warnings:
            warnings.append(UNAVAILABLE_WARNING)
        return Resolved(
            source=source,
            doi_status=status,
            warnings=warnings,
            extracted_doi=doi,
            **fields,
            **extra,
        )

    if doi:
        work = cr.by_doi(doi)
        by_doi_title = work.title if work else None
        if (
            work is not None
            and work.work_type == "journal-article"
            and title_similarity(work.title, title) >= threshold
        ):
            return done(
                "crossref_doi",
                "verified",
                fields_from_work(ex, work, fallback_title),
                crossref_doi_title=by_doi_title,
            )
        found = cr.search_title(title) if title else None
        if found is not None:
            fwork, _sim = found
            if normalize_doi(fwork.doi) == doi:
                return done(
                    "crossref_doi",
                    "verified",
                    fields_from_work(ex, fwork, fallback_title),
                    crossref_doi_title=fwork.title,
                )
            # 抽到的 DOI 可能张冠李戴（R01）：保留 LLM 元数据，交给审核
            warnings.append("抽取到的 DOI 与 Crossref 按标题找到的 DOI 不一致")
            return done(
                "llm",
                "conflict",
                _llm_fields(ex, fallback_title),
                crossref_doi_title=by_doi_title,
                found_doi=normalize_doi(fwork.doi),
                found_title=fwork.title,
                found_work=fwork.model_dump(mode="json"),
            )
        # 综述、学位论文常查不到（R12）：保留抽取的元数据，不进审核
        warnings.append("Crossref 未能核实该 DOI，元数据来自 LLM 抽取")
        return done(
            "llm", "unverified", _llm_fields(ex, fallback_title), crossref_doi_title=by_doi_title
        )

    found = cr.search_title(title) if title else None
    if found is not None:
        fwork, _sim = found
        return done("crossref_title", "verified", fields_from_work(ex, fwork, fallback_title))
    return done("llm", "none", _llm_fields(ex, fallback_title))
