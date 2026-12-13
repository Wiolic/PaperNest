"""待下载清单（规格 08 第 5 节）：勾选进清单、贴 DOI、不要与复原、状态回写。

清单操作只改 `state.db`，不动库文件，所以不走 plan/apply（与审核裁决同类）。
去重复用查新那一套（`discovery_dedupe.classify_hits_status`，规格 4.4），DOI 缺失的判定
只有 `core.textsim` 里那一份，这里不另写。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from papernest.adapters.base import WorkMeta
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import EntryType, is_valid_doi, normalize_doi
from papernest.core.note_io import read_note
from papernest.core.state import DiscoveryHit, HitStatus, WantedItem, WantedStatus
from papernest.services.context import ServiceContext
from papernest.services.discovery_dedupe import Match, Verdict, classify_hits_status

__all__ = [
    "ReconcileResult",
    "WantedAddResult",
    "WantedSkip",
    "dismiss",
    "dismiss_hits",
    "list_wanted",
    "reconcile_wanted",
    "reset",
    "wanted_for_paper",
    "wanted_from_dois",
    "wanted_from_hits",
]

_RESETTABLE = frozenset({"failed", "dismissed", "wanted"})
_DISMISSABLE = frozenset({"wanted", "failed", "dismissed"})


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WantedSkip(_Model):
    key: str  # 命中 key，或规范化后的 DOI
    reason: Literal["in_library", "in_inbox", "wanted"]
    detail: str
    wanted_id: str | None = None


class WantedAddResult(_Model):
    added: list[WantedItem] = Field(default_factory=list)  # 含"不要"后又勾选而复原的条目
    skipped: list[WantedSkip] = Field(default_factory=list)
    invalid: list[str] = Field(default_factory=list)  # 贴 DOI 时不合法的原文
    warnings: list[str] = Field(default_factory=list)


class ReconcileResult(_Model):
    ingested: list[str] = Field(default_factory=list)  # wanted id
    dismissed: list[str] = Field(default_factory=list)
    failed: list[str] = Field(default_factory=list)


def _not_found(message: str, **details: Any) -> PaperNestError:
    return PaperNestError(ErrorCode.NOT_FOUND, message, details)


def _bad(message: str, **details: Any) -> PaperNestError:
    return PaperNestError(ErrorCode.INVALID_ARGUMENT, message, details)


def _get_all(ctx: ServiceContext, ids: list[str]) -> list[WantedItem]:
    ordered = list(dict.fromkeys(ids))
    if not ordered:
        raise _bad("没有指定任何待下载条目")
    items: list[WantedItem] = []
    missing: list[str] = []
    for wid in ordered:
        item = ctx.state.wanted_get(wid)
        if item is None:
            missing.append(wid)
        else:
            items.append(item)
    if missing:
        raise _not_found(f"找不到待下载条目：{'、'.join(missing)}", ids=missing)
    return items


def _sync_hits(ctx: ServiceContext, wanted_id: str, status: HitStatus) -> None:
    """把各次查新里指向该条目的命中行状态同步过去（规格 5.2 的"状态联动"）。"""
    for run in ctx.state.discovery_run_list(limit=1000):
        for h in ctx.state.discovery_hits_list(run.id):
            if h.wanted_id == wanted_id and h.status != status:
                ctx.state.discovery_hit_update(run.id, h.key, status=status)


def _revive(ctx: ServiceContext, item: WantedItem) -> WantedItem:
    """failed / dismissed → wanted；条目已是 wanted 时原样返回。"""
    if item.status == "wanted":
        return item
    out = ctx.state.wanted_update(item.id, status="wanted", detail=None, failure_reason=None)
    _sync_hits(ctx, item.id, "wanted")
    return out


def _mainless_doi_match(ctx: ServiceContext, verdict: Verdict) -> str | None:
    """ "库内但没有主文件"的 DOI 命中返回它的 citekey（规格 10e 第 6.3 节）。

    这样的条目不算"已在库"：下载接住后会自动挂回去。只认 DOI 命中（标题相似可能是另一篇）、
    只认非网页条目；以磁盘为准。
    """
    m = verdict.match
    if verdict.status != "in_library" or m is None or m.by != "doi" or not m.ref:
        return None
    lib = ctx.library
    if not lib.note_path(m.ref).is_file() or lib.main_file(m.ref) is not None:
        return None
    row = ctx.index.get(m.ref)
    if row is None or row.entry_type == EntryType.WEBPAGE.value:
        return None
    return m.ref


def _wanted_verdict(ctx: ServiceContext, doi: str | None) -> Verdict:
    """去掉"库里已有"这一层后，这个 DOI 在待下载清单与收件里的状态。"""
    rows = ctx.state.wanted_find(doi)
    for w in rows:
        if w.status == "dismissed":
            return Verdict("dismissed", Match("doi", w.id), wanted_id=w.id)
    for w in rows:
        if w.status == "ingested":  # 以前入库过的记录，条目现在又缺文件：不算在清单里
            continue
        if w.status == "downloaded":
            return Verdict("in_inbox", Match("doi", w.id))
        return Verdict("wanted", Match("doi", w.id), wanted_id=w.id)
    return Verdict("new")


def _effective(ctx: ServiceContext, verdict: Verdict) -> tuple[Verdict, str | None]:
    """库内无主文件的 DOI 命中按"不在库"重判；返回（判定，要预填的 citekey）。"""
    ck = _mainless_doi_match(ctx, verdict)
    if ck is None:
        return verdict, None
    row = ctx.index.get(ck)
    doi = row.doi if row else None
    return _wanted_verdict(ctx, doi), ck


def _skip_for(key: str, verdict: Verdict) -> WantedSkip | None:
    match = verdict.match
    if verdict.status == "in_library":
        who = f"：{match.ref}" if match and match.ref else ""
        return WantedSkip(key=key, reason="in_library", detail=f"已在库{who}")
    if verdict.status == "in_inbox":
        return WantedSkip(key=key, reason="in_inbox", detail="已在 inbox 或入库队列里")
    if verdict.status == "wanted":
        return WantedSkip(
            key=key, reason="wanted", detail="已在待下载清单里", wanted_id=verdict.wanted_id
        )
    return None


# ---- 勾选进清单（5.2） ----


def _hits_of(ctx: ServiceContext, run_id: str, keys: list[str]) -> list[DiscoveryHit]:
    if ctx.state.discovery_run_get(run_id) is None:
        raise _not_found(f"找不到查新记录：{run_id}", id=run_id)
    ordered = list(dict.fromkeys(keys))
    if not ordered:
        raise _bad("没有指定任何候选")
    by_key = {h.key: h for h in ctx.state.discovery_hits_list(run_id)}
    missing = [k for k in ordered if k not in by_key]
    if missing:
        raise _not_found(
            f"这次查新里没有这些候选：{'、'.join(missing)}", run_id=run_id, keys=missing
        )
    return [by_key[k] for k in ordered]


def _add_from_hit(
    ctx: ServiceContext,
    hit: DiscoveryHit,
    run_field: str,
    *,
    status: WantedStatus,
    citekey: str | None = None,
) -> WantedItem:
    return ctx.state.wanted_add(
        doi=hit.doi,
        title=hit.title,
        journal=hit.journal,
        year=hit.year,
        category=hit.category,
        source_field=run_field,
        status=status,  # type: ignore[arg-type]
        openalex_id=hit.openalex_id,
        authors=hit.authors,
        landing_url=hit.landing_url,
        oa_url=hit.oa_url,
        source_run=hit.run_id,
        citekey=citekey,
    )


def wanted_from_hits(ctx: ServiceContext, run_id: str, keys: list[str]) -> WantedAddResult:
    hits = _hits_of(ctx, run_id, keys)
    run = ctx.state.discovery_run_get(run_id)
    assert run is not None
    # 命中行里的状态是查新那一刻的；别的查新或手工操作可能已经改了，所以重新判一次
    verdicts = classify_hits_status(ctx, hits)
    out = WantedAddResult()
    for hit, v0 in zip(hits, verdicts, strict=True):
        v, prefill = _effective(ctx, v0)
        skip = _skip_for(hit.key, v)
        if skip is not None:
            out.skipped.append(skip)
            if v.status == "wanted" and v.wanted_id:
                ctx.state.discovery_hit_update(
                    run_id, hit.key, status="wanted", wanted_id=v.wanted_id
                )
            continue
        if v.status == "dismissed" and v.wanted_id:
            existing = ctx.state.wanted_get(v.wanted_id)
            assert existing is not None
            item = _revive(ctx, existing)
            if prefill and item.citekey != prefill:
                item = ctx.state.wanted_update(item.id, citekey=prefill)
        else:
            if v.status == "excluded":
                out.warnings.append(f"之前排除过、现在又想要：{hit.title or hit.key}")
            item = _add_from_hit(ctx, hit, run.field, status="wanted", citekey=prefill)
        ctx.state.discovery_hit_update(run_id, hit.key, status="wanted", wanted_id=item.id)
        out.added.append(item)
    return out


def dismiss_hits(
    ctx: ServiceContext, run_id: str, keys: list[str], reason: str = ""
) -> list[WantedItem]:
    """不进清单直接"不要"：建一条 dismissed 的清单行，以后查新据此标 dismissed。"""
    hits = _hits_of(ctx, run_id, keys)
    run = ctx.state.discovery_run_get(run_id)
    assert run is not None
    verdicts = classify_hits_status(ctx, hits)
    out: list[WantedItem] = []
    for hit, v in zip(hits, verdicts, strict=True):
        if v.status in ("in_library", "in_inbox"):
            continue  # 已经有了，"不要"没有意义
        if v.status in ("dismissed", "wanted") and v.wanted_id:
            row = ctx.state.wanted_get(v.wanted_id)
            if row is None or row.status not in _DISMISSABLE:
                continue
            item = dismiss(ctx, [row.id], reason)[0]
        else:
            item = _add_from_hit(ctx, hit, run.field, status="dismissed")
            if reason:
                item = ctx.state.wanted_update(item.id, detail=reason)
        ctx.state.discovery_hit_update(run_id, hit.key, status="dismissed", wanted_id=item.id)
        out.append(item)
    return out


# ---- 贴 DOI 列表（5.3） ----


def _crossref_lookup(ctx: ServiceContext, doi: str) -> tuple[WorkMeta | None, str]:
    """(记录, 未核实的原因)；查到了原因为空。网络失败、查不到、没联网都不抛错。"""
    if ctx.crossref is None:
        return None, "未联网"
    try:
        work = ctx.crossref.by_doi(doi)
    except PaperNestError as e:
        if e.code == ErrorCode.CANCELLED:
            raise
        return None, e.message
    return (work, "") if work is not None else (None, "Crossref 查无此 DOI")


def wanted_from_dois(
    ctx: ServiceContext, dois: list[str], *, field: str | None = None
) -> WantedAddResult:
    out = WantedAddResult()
    wanted: list[tuple[str, WorkMeta | None, str]] = []
    seen: set[str] = set()
    for raw in dois:
        for token in raw.split():
            doi = normalize_doi(token)
            if doi is None or not is_valid_doi(doi):
                out.invalid.append(token)
            elif doi not in seen:
                seen.add(doi)
                work, why = _crossref_lookup(ctx, doi)
                wanted.append((doi, work, why))
    if not wanted:
        return out
    probes = [
        DiscoveryHit(
            run_id="",
            key=f"doi:{doi}",
            doi=doi,
            # 没核实到的标题就是 DOI 本身，拿它去比标题相似度没有意义
            title=work.title if work is not None else None,
        )
        for doi, work, _why in wanted
    ]
    for (doi, work, why), v0 in zip(wanted, classify_hits_status(ctx, probes), strict=True):
        v, prefill = _effective(ctx, v0)
        skip = _skip_for(doi, v)
        if skip is not None:
            out.skipped.append(skip)
            continue
        if v.status == "dismissed" and v.wanted_id:  # 用户这次明确想要，等于复原
            existing = ctx.state.wanted_get(v.wanted_id)
            assert existing is not None
            revived = _revive(ctx, existing)
            if prefill and revived.citekey != prefill:
                revived = ctx.state.wanted_update(revived.id, citekey=prefill)
            out.added.append(revived)
            continue
        if v.status == "excluded":
            out.warnings.append(f"之前排除过、现在又想要：{doi}")
        out.added.append(
            ctx.state.wanted_add(
                doi=doi,
                title=work.title if work is not None else doi,
                journal=work.journal if work is not None else None,
                year=work.year if work is not None else None,
                source_field=field,
                detail=None if work is not None else f"未核实：{why}",
                authors=[n for n in (a.display() for a in work.authors) if n] if work else [],
                landing_url=(
                    work.url if work is not None and work.url else f"https://doi.org/{doi}"
                ),
                citekey=prefill,
            )
        )
    return out


# ---- 为库内条目找 PDF（10e 第 6.3 节） ----


def wanted_for_paper(ctx: ServiceContext, citekey: str) -> WantedAddResult:
    """把一篇没有主文件的库内条目加进待下载，`citekey` 预填为它；下载接住后自动挂回。"""
    lib = ctx.library
    if not lib.note_path(citekey).is_file():
        raise PaperNestError(
            ErrorCode.CITEKEY_NOT_FOUND, f"找不到文献：{citekey}", {"citekey": citekey}
        )
    paper = read_note(lib.note_path(citekey), lib.config.note.sections).paper
    if paper.entry_type == EntryType.WEBPAGE:
        raise _bad(f"{citekey} 是网页条目，没有 PDF 可找。", citekey=citekey)
    if lib.main_file(citekey) is not None:
        raise _bad(f"{citekey} 已有主文件，不需要再找 PDF。", citekey=citekey)
    doi = normalize_doi(paper.doi)
    if doi is None or not is_valid_doi(doi):
        raise _bad("没有 DOI，无法下载，请用“附上 PDF”。", citekey=citekey)
    out = WantedAddResult()
    v = _wanted_verdict(ctx, doi)
    skip = _skip_for(doi, v)
    if skip is not None:
        out.skipped.append(skip)
        return out
    if v.status == "dismissed" and v.wanted_id:
        existing = ctx.state.wanted_get(v.wanted_id)
        assert existing is not None
        item = _revive(ctx, existing)
        if item.citekey != citekey:
            item = ctx.state.wanted_update(item.id, citekey=citekey)
        out.added.append(item)
        return out
    out.added.append(
        ctx.state.wanted_add(
            doi=doi,
            title=paper.title,
            journal=paper.journal,
            year=paper.year,
            authors=list(paper.authors),
            landing_url=f"https://doi.org/{doi}",
            citekey=citekey,
        )
    )
    return out


# ---- 查询与状态变更 ----


def list_wanted(ctx: ServiceContext, status: list[WantedStatus] | None = None) -> list[WantedItem]:
    reconcile_wanted(ctx)
    return ctx.state.wanted_list(status)


def dismiss(ctx: ServiceContext, ids: list[str], reason: str = "") -> list[WantedItem]:
    items = _get_all(ctx, ids)
    bad = [i.id for i in items if i.status not in _DISMISSABLE]
    if bad:
        raise _bad(f"这些条目当前状态下不能标为不要：{'、'.join(bad)}", ids=bad)
    out: list[WantedItem] = []
    for item in items:
        if item.status == "dismissed":
            out.append(item)
            continue
        out.append(ctx.state.wanted_update(item.id, status="dismissed", detail=reason or None))
        _sync_hits(ctx, item.id, "dismissed")
    return out


def reset(ctx: ServiceContext, ids: list[str]) -> list[WantedItem]:
    """failed / dismissed → wanted。"""
    items = _get_all(ctx, ids)
    bad = [i.id for i in items if i.status not in _RESETTABLE]
    if bad:
        raise _bad(f"只有失败或不要的条目可以复原：{'、'.join(bad)}", ids=bad)
    return [_revive(ctx, i) for i in items]


# ---- 状态回写（5.4） ----


def reconcile_wanted(ctx: ServiceContext) -> ReconcileResult:
    """对 downloaded 与 failed 的行：台账 → 索引里的 DOI → 文件是否还在。"""
    out = ReconcileResult()
    rows = ctx.state.wanted_list(["downloaded", "failed"])
    if not rows:
        return out
    if any(r.doi for r in rows):
        with ctx.library.write_lock():  # 同 run_ingest：不同连接同时 sync 同一个索引会撞主键
            ctx.index.sync()
    for item in rows:
        entry = ctx.state.ledger_get(item.sha256) if item.sha256 else None
        if entry is not None and entry.outcome in ("ingested", "duplicate", "attached"):
            note = "已在库（入库时判为重复）" if entry.outcome == "duplicate" else None
            ctx.state.wanted_update(
                item.id, status="ingested", citekey=entry.citekey, failure_reason=None, detail=note
            )
            out.ingested.append(item.id)
            continue
        if entry is not None and entry.outcome == "excluded":
            ctx.state.wanted_update(item.id, status="dismissed", detail="入库时被用户排除")
            out.dismissed.append(item.id)
            continue
        # DOI 在库的兜底：命中的条目必须有主文件（没有主文件的是"找 PDF"的对象，不算入库）
        hits = [
            ck
            for ck in (ctx.index.find_by_doi(item.doi) if item.doi else [])
            if ctx.library.main_file(ck) is not None
        ]
        if hits:
            ctx.state.wanted_update(
                item.id, status="ingested", citekey=hits[0], failure_reason=None, detail=None
            )
            out.ingested.append(item.id)
            continue
        if (
            item.status == "downloaded"
            and entry is None
            and item.inbox_path
            and not (ctx.library.root / item.inbox_path).is_file()
        ):
            ctx.state.wanted_update(
                item.id,
                status="failed",
                failure_reason="missing_file",
                detail="inbox 里的文件不见了",
            )
            out.failed.append(item.id)
    return out
