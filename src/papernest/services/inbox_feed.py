"""收件汇总（只读，10c 规格第 2.4 节）：把五种来源合成一条按时间倒序的列表。

| kind | 来源 |
|---|---|
| new | `triage` 未清除的 |
| review | 审核队列里 open 的 |
| hit | 最近一次查新运行里状态为 new、且 DOI 现在不在库里的候选 |
| want | 待下载清单里还没完成的（wanted / downloading / failed） |
| error | 入库台账里 outcome=error 的文件 |
"""

from __future__ import annotations

from typing import Any, Literal, get_args

from pydantic import BaseModel, Field

from papernest.services import triage
from papernest.services.context import ServiceContext

InboxKind = Literal["new", "review", "hit", "want", "error"]
ALL_KINDS: frozenset[str] = frozenset(get_args(InboxKind))

# 审核子类型的中文名（界面色块旁的小字）
REVIEW_SUB_KIND = {
    "duplicate": "疑似重复",
    "doi_unverified": "DOI 待核实",
    "si_pairing": "SI 配对",
    "metadata_missing": "元数据缺失",
    "non_journal": "非学术文献",
    "needs_ocr": "疑似扫描件",
    "meta_check": "题录待核对",
    "fulltext_rewrite": "按全文重写？",
}
_WANT_ACTIVE = ("wanted", "downloading", "failed")


class InboxEntry(BaseModel):
    kind: InboxKind
    key: str  # 各来源自己的主键：citekey / 审核 id / 查新 `run_id|hit key` / 待下载 id / sha256
    title: str
    subtitle: str = ""
    when: str  # ISO 时间，供排序与显示相对时间
    tags: list[str] = Field(default_factory=list)
    sub_kind: str | None = None
    # subtitle 里期刊与年份的原值（new/hit/want 有）：界面按词表换成简称再拼
    journal: str | None = None
    year: int | None = None


class InboxCounts(BaseModel):
    total: int
    by_kind: dict[str, int]


def _review_title(payload: dict[str, Any]) -> str:
    resolved = payload.get("resolved") or {}
    source = payload.get("source") or {}
    candidate = payload.get("candidate") or {}  # meta_check：来源题录
    for cand in (
        resolved.get("title"),
        candidate.get("title") if isinstance(candidate, dict) else None,
        payload.get("title"),
        source.get("original_name"),
        payload.get("message"),
    ):
        if isinstance(cand, str) and cand.strip():
            return cand.strip()
    return "（无标题）"


def _entries_new(ctx: ServiceContext) -> list[InboxEntry]:
    out = []
    for t in triage.list_triage(ctx):
        sub = " · ".join(x for x in (t.journal, str(t.year) if t.year else None) if x)
        out.append(
            InboxEntry(
                kind="new",
                key=t.citekey,
                title=t.title,
                subtitle=sub,
                when=t.added_at,
                tags=t.tags,
                journal=t.journal,
                year=t.year,
            )
        )
    return out


def _entries_review(ctx: ServiceContext) -> list[InboxEntry]:
    out = []
    for it in ctx.state.review_list("open"):
        msg = it.payload.get("message")
        out.append(
            InboxEntry(
                kind="review",
                key=it.id,
                title=_review_title(it.payload),
                subtitle=msg if isinstance(msg, str) else "",
                when=it.created_at,
                sub_kind=REVIEW_SUB_KIND.get(it.kind, it.kind),
            )
        )
    return out


def _entries_hit(ctx: ServiceContext) -> list[InboxEntry]:
    runs = ctx.state.discovery_run_list(limit=1)
    if not runs:
        return []
    run = runs[0]
    out = []
    for h in ctx.state.discovery_hits_list(run.id, status="new"):
        # 查新时比对过库，但之后才入库的文献（如从待下载入库）状态仍是 new：按 DOI 再比一次
        if h.doi and ctx.index.find_by_doi(h.doi):
            continue
        sub = " · ".join(x for x in (h.journal, str(h.year) if h.year else None) if x)
        out.append(
            InboxEntry(
                kind="hit",
                key=f"{run.id}|{h.key}",
                title=h.title or h.doi or h.key,
                subtitle=sub,
                journal=h.journal,
                year=h.year,
                when=h.publication_date or run.started_at,
                sub_kind=h.category,
            )
        )
    return out


def _entries_want(ctx: ServiceContext) -> list[InboxEntry]:
    out = []
    for w in ctx.state.wanted_list(list(_WANT_ACTIVE)):  # type: ignore[arg-type]
        sub = " · ".join(x for x in (w.journal, str(w.year) if w.year else None) if x)
        out.append(
            InboxEntry(
                kind="want",
                key=w.id,
                title=w.title or w.doi or w.id,
                subtitle=sub,
                journal=w.journal,
                year=w.year,
                when=w.updated_at,
                sub_kind="下载失败" if w.status == "failed" else None,
            )
        )
    return out


def _entries_error(ctx: ServiceContext) -> list[InboxEntry]:
    return [
        InboxEntry(
            kind="error",
            key=e.sha256,
            title=e.original_name,
            subtitle=e.detail or "",
            when=e.at,
        )
        for e in ctx.state.ledger_list("error")
    ]


_SOURCES = {
    "new": _entries_new,
    "review": _entries_review,
    "hit": _entries_hit,
    "want": _entries_want,
    "error": _entries_error,
}


def list_inbox(ctx: ServiceContext, kinds: set[InboxKind] | None = None) -> list[InboxEntry]:
    """按时间倒序；同一时刻按 kind、key 定序，输出确定。"""
    wanted = ALL_KINDS if kinds is None else set(kinds)
    entries: list[InboxEntry] = []
    for kind, fn in _SOURCES.items():
        if kind in wanted:
            entries.extend(fn(ctx))
    entries.sort(key=lambda e: (e.kind, e.key))
    entries.sort(key=lambda e: e.when, reverse=True)
    return entries


def inbox_counts(ctx: ServiceContext) -> InboxCounts:
    by = {k: len(fn(ctx)) for k, fn in _SOURCES.items()}
    return InboxCounts(total=sum(by.values()), by_kind=by)
