"""三层查重（规格 05 第 7 节，LEGACY_MAP R01）。"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from rapidfuzz import fuzz, process

from papernest.adapters.base import WorkMeta
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import is_valid_doi, normalize_doi
from papernest.core.textsim import is_missing_title, normalize_title, title_similarity
from papernest.services.context import ServiceContext


class DedupeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal["new", "duplicate", "suspect"]
    layer: Literal["doi", "url", "title"] | None = None
    match: str | None = None  # 命中的 citekey
    similarity: float | None = None
    reason: str = ""
    # 层三的补充信息：放行时的警告，以及供审核条目展示的两边 DOI、标题与 Crossref 核实结果
    warnings: list[str] = Field(default_factory=list)
    detail: dict[str, Any] = Field(default_factory=dict)


def _lookup(ctx: ServiceContext, doi: str) -> tuple[WorkMeta | None, bool]:
    """(Crossref 记录, Crossref 是否可用)。不可用指未装配或服务出错。"""
    if ctx.crossref is None:
        return None, False
    try:
        return ctx.crossref.by_doi(doi), True
    except PaperNestError as e:
        if e.code == ErrorCode.EXTERNAL_SERVICE:
            return None, False
        raise


def check(
    ctx: ServiceContext,
    *,
    doi: str | None,
    title: str,
    exclude: Collection[str] = (),
    url: str | None = None,
) -> DedupeResult:
    """判断一篇待入库文献是新的、重复的还是存疑的。

    `exclude`：审核裁决"作为新文献入库"时，排除被指认为重复的那些 citekey。
    """
    excluded = set(exclude)
    new_doi = normalize_doi(doi)

    # 网址：归一后完全相同即重复，与 DOI 相同同级（规格 10b 第 1 节）
    if url:
        url_hits = [ck for ck in ctx.index.find_by_url(url) if ck not in excluded]
        if url_hits:
            return DedupeResult(
                verdict="duplicate",
                layer="url",
                match=url_hits[0],
                similarity=None,
                reason=f"网址 {url} 已在库中（{url_hits[0]}）",
            )

    # 层一：DOI
    if new_doi is not None:
        hits = [ck for ck in ctx.index.find_by_doi(new_doi) if ck not in excluded]
        if hits:
            return DedupeResult(
                verdict="duplicate",
                layer="doi",
                match=hits[0],
                similarity=None,
                reason=f"DOI {new_doi} 已在库中（{hits[0]}）",
            )

    # 层二：标题。占位值（unknown、N/A 等）不参与比较
    if is_missing_title(title):
        return DedupeResult(verdict="new", reason="标题缺失，无法按标题查重")
    threshold = ctx.library.config.ingest.title_duplicate_threshold
    choices = {
        ck: normalize_title(t)
        for ck, t in ctx.index.all_titles()
        if ck not in excluded and not is_missing_title(t)
    }
    choices = {ck: n for ck, n in choices.items() if n}
    query = normalize_title(title)
    best = (
        process.extractOne(query, choices, scorer=fuzz.ratio, score_cutoff=threshold * 100)
        if query and choices
        else None
    )
    if best is None:
        return DedupeResult(verdict="new", reason="库里没有标题相近的文献")
    _norm, score, match = best
    sim = float(score) / 100

    row = ctx.index.get(match)
    old_doi = normalize_doi(row.doi) if row else None
    old_title = row.title if row else ""
    if new_doi is None or not is_valid_doi(new_doi) or old_doi is None or not is_valid_doi(old_doi):
        return DedupeResult(
            verdict="duplicate",
            layer="title",
            match=match,
            similarity=sim,
            reason=f"标题与 {match} 相似度 {sim:.2f}，且至少一方没有 DOI",
        )
    if new_doi == old_doi:
        return DedupeResult(
            verdict="duplicate",
            layer="title",
            match=match,
            similarity=sim,
            reason=f"标题与 {match} 相似度 {sim:.2f}，DOI 相同",
        )

    # 层三：标题相近而 DOI 不同，独立核实两边（R01）
    new_work, new_ok = _lookup(ctx, new_doi)
    old_work, old_ok = _lookup(ctx, old_doi)
    new_sim = title_similarity(title, new_work.title) if new_work else None
    old_sim = title_similarity(old_title, old_work.title) if old_work else None
    crossref_threshold = ctx.library.config.ingest.crossref_title_threshold
    detail: dict[str, Any] = {
        "new_doi": new_doi,
        "new_title": title,
        "new_crossref_title": new_work.title if new_work else None,
        "new_crossref_similarity": new_sim,
        "match_doi": old_doi,
        "match_title": old_title,
        "match_crossref_title": old_work.title if old_work else None,
        "match_crossref_similarity": old_sim,
        "crossref_available": new_ok and old_ok,
    }
    verified = (
        new_sim is not None
        and old_sim is not None
        and new_sim >= crossref_threshold
        and old_sim >= crossref_threshold
    )
    if verified:
        return DedupeResult(
            verdict="new",
            layer="title",
            match=match,
            similarity=sim,
            reason=f"与 {match} 标题相似但 DOI 不同，两边 DOI 均已核实",
            warnings=[f"与 {match} 标题相似但 DOI 不同，已核实为不同文献"],
            detail=detail,
        )
    why = (
        "Crossref 不可用，无法核实两边 DOI"
        if not (new_ok and old_ok)
        else "两边 DOI 未能同时通过 Crossref 核实"
    )
    return DedupeResult(
        verdict="suspect",
        layer="title",
        match=match,
        similarity=sim,
        reason=f"标题与 {match} 相似度 {sim:.2f} 但 DOI 不同；{why}",
        detail=detail,
    )
