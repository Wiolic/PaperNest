"""查新候选的去重与状态判定（规格 08 第 4.4 节）。

按表自上而下判定，先中先得。DOI 一律经 `normalize_doi`，缺失占位值的定义只有
`core.textsim` 里那一份（`is_missing_doi`），这里不另写占位集合。标题预先归一化一次，
对全库做 rapidfuzz 比对。只标状态，不改任何库内文件（R05：疑似重复只报告）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from rapidfuzz import fuzz, process

from papernest.core.models import normalize_doi
from papernest.core.state import DiscoveryHit, HitStatus
from papernest.core.textsim import is_missing_title, normalize_title
from papernest.prompts import ingest_extract
from papernest.services.context import ServiceContext

__all__ = ["Match", "Pool", "Verdict", "classify_hits_status", "judge"]


@dataclass(frozen=True)
class Match:
    by: Literal["doi", "title"]
    ref: str | None  # citekey、wanted id，或台账行的 citekey（可能为空）
    similarity: float | None = None


@dataclass(frozen=True)
class Verdict:
    status: HitStatus
    match: Match | None = None
    wanted_id: str | None = None


class Pool:
    """一组可比对的对象（DOI、标题、引用标识）。"""

    def __init__(
        self,
        entries: list[tuple[str | None, str | None, str | None]],
        threshold: float,
        *,
        doi_lookup: Callable[[str], str | None] | None = None,
    ) -> None:
        # rapidfuzz 的 score_cutoff 在 1e-7 量级有精度毛病，恰好等于阈值的会被误排除；
        # 先放宽 1e-4 取候选，再用 _exact 精确判定（标题相似度的间隔远大于 1e-4）
        self._threshold = threshold * 100
        self._cutoff = max(0.0, self._threshold - 1e-4)
        self._by_doi: dict[str, str | None] = {}
        self._all: list[tuple[str, str | None]] = []  # (归一化标题, ref)
        self._nodoi: list[tuple[str, str | None]] = []
        self._doi_lookup = doi_lookup
        for doi, title, ref in entries:
            nd = normalize_doi(doi)
            if nd is not None:
                self._by_doi.setdefault(nd, ref)
            nt = "" if title is None or is_missing_title(title) else normalize_title(title)
            if nt:
                self._all.append((nt, ref))
                if nd is None:
                    self._nodoi.append((nt, ref))
        self._all_titles = [t for t, _ in self._all]
        self._nodoi_titles = [t for t, _ in self._nodoi]

    def __bool__(self) -> bool:
        return bool(self._by_doi or self._all or self._doi_lookup)

    def find(
        self,
        doi: str | None,
        ntitle: str,
        *,
        title_when: Literal["always", "no_doi"] = "always",
    ) -> Match | None:
        """`title_when="no_doi"`：只在某一边没有 DOI、无法按 DOI 比较时才比标题。"""
        if doi is not None:
            if doi in self._by_doi:
                return Match("doi", self._by_doi[doi])
            if self._doi_lookup is not None:
                hit = self._doi_lookup(doi)
                if hit is not None:
                    return Match("doi", hit)
        if not ntitle:
            return None
        if title_when == "no_doi" and doi is not None:
            titles, items = self._nodoi_titles, self._nodoi
        else:
            titles, items = self._all_titles, self._all
        if not titles:
            return None
        best = process.extractOne(ntitle, titles, scorer=fuzz.ratio, score_cutoff=self._cutoff)
        if best is None or best[1] < self._threshold - 1e-9:
            return None
        _t, score, idx = best
        return Match("title", items[idx][1], float(score) / 100)


def _lookup_cache(ctx: ServiceContext, sha: str) -> tuple[str | None, str | None] | None:
    """台账行 sha256 在抽取缓存里的 (doi, title)；没有缓存返回 None。"""
    model = ctx.library.config.llm.model_summarize
    cached = ctx.state.extract_cache_get(sha, ingest_extract.PROMPT_VERSION, model)
    if cached is None:
        return None
    doi, title = cached.get("doi"), cached.get("title")
    return (
        doi if isinstance(doi, str) else None,
        title if isinstance(title, str) else None,
    )


class _Context:
    """一次运行里反复用到的比对池，只构造一次。"""

    def __init__(self, ctx: ServiceContext) -> None:
        threshold = ctx.library.config.discovery.title_duplicate_threshold
        ctx.index.sync()  # 索引是派生数据，比对前先与 notes/ 对齐
        wanted = ctx.state.wanted_list()
        self.dismissed = Pool(
            [(w.doi, w.title, w.id) for w in wanted if w.status == "dismissed"], threshold
        )
        self.library = Pool(
            [(None, t, ck) for ck, t in ctx.index.all_titles()],
            threshold,
            doi_lookup=lambda d: next(iter(ctx.index.find_by_doi(d)), None),
        )
        excluded: list[tuple[str | None, str | None, str | None]] = []
        inbox: list[tuple[str | None, str | None, str | None]] = []
        for entry in ctx.state.ledger_list():
            if entry.outcome not in ("excluded", "pending_review", "in_progress"):
                continue
            meta = _lookup_cache(ctx, entry.sha256)
            if meta is None:
                continue
            row = (meta[0], meta[1], entry.citekey)
            (excluded if entry.outcome == "excluded" else inbox).append(row)
        inbox.extend((w.doi, w.title, None) for w in wanted if w.status == "downloaded")
        self.excluded = Pool(excluded, threshold)
        self.inbox = Pool(inbox, threshold)
        self.wanted = Pool(
            [(w.doi, w.title, w.id) for w in wanted if w.status != "dismissed"], threshold
        )


def judge(pools: _Context, hit: DiscoveryHit) -> Verdict:
    doi = normalize_doi(hit.doi)
    ntitle = "" if hit.title is None else normalize_title(hit.title)
    if m := pools.dismissed.find(doi, ntitle, title_when="no_doi"):
        return Verdict("dismissed", m, wanted_id=m.ref)
    if m := pools.library.find(doi, ntitle):
        return Verdict("in_library", m)
    if m := pools.excluded.find(doi, ntitle):
        return Verdict("excluded", m)
    if m := pools.inbox.find(doi, ntitle):
        return Verdict("in_inbox", m)
    if m := pools.wanted.find(doi, ntitle):
        return Verdict("wanted", m, wanted_id=m.ref)
    return Verdict("new")


def classify_hits_status(ctx: ServiceContext, hits: list[DiscoveryHit]) -> list[Verdict]:
    pools = _Context(ctx)
    return [judge(pools, h) for h in hits]
