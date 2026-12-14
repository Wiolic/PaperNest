"""题录入库（规格 10e 第 3–5 节）：没有 PDF 的条目，来源是 DOI、查新候选或 RIS/BibTeX 文件。

`plan_ingest_meta` 同步、不触网、不调 LLM；`apply_ingest_meta` 提交任务 `ingest_meta`。
任务逐条：核对（Crossref → OpenAlex）→ 摘要 → 查重 → 可选的 P12 简版笔记 → 写笔记。
审核 `meta_check` 的裁决也复用这里的 `ingest_from_review`。
"""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import re
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from papernest.adapters.base import WorkMeta
from papernest.core import citekey as ck_mod
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import (
    ABSTRACT_HEADING,
    Note,
    Section,
    Status,
    is_valid_doi,
    normalize_doi,
)
from papernest.core.note_io import dump_note, order_new_sections
from papernest.core.state import JobRecord
from papernest.core.textsim import is_missing_title, strip_html, title_similarity
from papernest.core.vocab import Vocab
from papernest.prompts import abstract_note
from papernest.prompts.abstract_note import AbstractExtraction
from papernest.prompts.ingest_extract import IngestExtraction
from papernest.services import dedupe
from papernest.services.context import ServiceContext
from papernest.services.ingest import CountingLLM
from papernest.services.ingest_commit import (
    _fallback_condensed,
    _has_alnum,
    build_note,
    citekey_abbr,
    known_citekeys,
    log_internal_error,
)
from papernest.services.ingest_resolve import Resolved, clean_year
from papernest.services.ingest_si import CREDENTIAL_CODES
from papernest.services.jobs import (
    JobHandle,
    JobKind,
    JobRunner,
    current_runner,
    register,
    run_foreground,
    scrub_text,
)
from papernest.services.refparse import (
    RefEntryType,
    RefRecord,
    clean_abstract,
    entry_type_from_crossref,
    entry_type_from_openalex,
    parse_refs,
)

TASK_KIND = "ingest_meta"
PLAN_TTL = timedelta(hours=1)
CONFIRM_THRESHOLD = 20  # 超过这个 LLM 调用数要 confirm（与引文献等现有口径一致）
_PLAN_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_STOP_WORDS = frozenset(
    {"a", "an", "the", "of", "in", "on", "for", "and", "or", "to", "by", "with", "from", "at"}
)

__all__ = [
    "CONFIRM_THRESHOLD",
    "PLAN_TTL",
    "CreatedEntry",
    "DoiSource",
    "FileSource",
    "HitSource",
    "IngestMetaParams",
    "MetaCandidate",
    "MetaIngestReport",
    "MetaPlan",
    "MetaPlanItem",
    "MetaSource",
    "ReviewIngestResult",
    "apply_ingest_meta",
    "create_entry",
    "extract_abstract_note",
    "get_plan",
    "ingest_from_review",
    "plan_ingest_meta",
    "run_ingest_meta",
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- 来源（第 3.1 节） ----


class DoiSource(_Model):
    kind: Literal["doi"]
    dois: list[str]


class HitSource(_Model):
    kind: Literal["hit"]
    run_id: str
    keys: list[str]


class FileSource(_Model):
    """`path`（本机路径）或 `data_b64` + `filename`（REST 上传）二选一。"""

    kind: Literal["file"]
    path: str | None = None
    data_b64: str | None = None
    filename: str | None = None

    @model_validator(mode="after")
    def _one_form(self) -> FileSource:
        by_path = self.path is not None
        by_data = self.data_b64 is not None
        if by_path == by_data:
            raise ValueError("file 来源要么给 path，要么给 data_b64 与 filename")
        if by_data and not self.filename:
            raise ValueError("给 data_b64 时必须同时给 filename")
        if by_path and (self.data_b64 is not None or self.filename is not None):
            raise ValueError("给 path 时不能再给 data_b64 或 filename")
        return self


MetaSource = Annotated[DoiSource | HitSource | FileSource, Field(discriminator="kind")]
_SOURCE_ADAPTER: TypeAdapter[Any] = TypeAdapter(MetaSource)


# ---- 候选与计划 ----


class MetaCandidate(_Model):
    """三种来源统一后的一条题录；任务逐条核对时被改写，审核 payload 里也存它。"""

    key: str
    origin: Literal["doi", "hit", "file"]
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    journal: str | None = None
    journal_short: str | None = None  # Crossref 的短刊名，只用于 citekey 缩写回退
    doi: str | None = None
    url: str | None = None
    accessed: date | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    abstract: str | None = None
    keywords: list[str] = Field(default_factory=list)
    entry_type: RefEntryType = "article"
    warnings: list[str] = Field(default_factory=list)
    hit_run_id: str | None = None
    hit_key: str | None = None


PlanVerdict = Literal["new", "duplicate", "invalid"]


class MetaPlanItem(_Model):
    key: str
    title: str | None = None  # DOI 粘贴在计划阶段还没有标题
    year: int | None = None
    journal: str | None = None
    doi: str | None = None
    entry_type: str | None = None
    has_abstract: bool = False
    verdict: PlanVerdict
    match: str | None = None  # 已在库的 citekey
    reason: str | None = None
    warnings: list[str] = Field(default_factory=list)
    selected_default: bool = False


class RefParseErrorItem(_Model):
    index: int
    line: int
    message: str


class MetaPlan(_Model):
    plan_id: str
    created_at: datetime
    expires_at: datetime
    source_kind: Literal["doi", "hit", "file"]
    items: list[MetaPlanItem]
    parse_errors: list[RefParseErrorItem] = Field(default_factory=list)
    write_notes: bool
    llm_calls: int  # 按 selected_default 的条数估计的 P12 调用次数
    network_calls_estimate: int
    warnings: list[str] = Field(default_factory=list)


class _StoredPlan(_Model):
    plan: MetaPlan
    candidates: dict[str, MetaCandidate] = Field(default_factory=dict)


class IngestMetaParams(_Model):
    plan_id: str
    selected: list[str] | None = None
    write_notes: bool | None = None


# ---- 报告 ----


class CreatedEntry(_Model):
    citekey: str
    note_basis: Literal["abstract", "metadata"]
    warnings: list[str] = Field(default_factory=list)


class MetaCreated(_Model):
    key: str
    citekey: str
    title: str
    note_basis: Literal["abstract", "metadata"]
    warnings: list[str] = Field(default_factory=list)


class MetaDuplicate(_Model):
    key: str
    title: str | None = None
    match: str | None = None  # 命中的 citekey；批内重复时为 None
    layer: Literal["doi", "url", "title", "batch"]
    detail: str = ""


class MetaReviewRef(_Model):
    key: str
    item_id: str
    reason: str


class MetaFailed(_Model):
    key: str
    reason: str


class MetaIngestReport(_Model):
    created: list[MetaCreated] = Field(default_factory=list)
    duplicates: list[MetaDuplicate] = Field(default_factory=list)
    reviews: list[MetaReviewRef] = Field(default_factory=list)
    failed: list[MetaFailed] = Field(default_factory=list)
    invalid: list[MetaFailed] = Field(default_factory=list)
    llm_calls: int = 0
    warnings: list[str] = Field(default_factory=list)


# ---- 暂存（照 ingest_web 的写法，但每个计划只有一个 json） ----


def _cache_root(ctx: ServiceContext) -> Path:
    return ctx.library.state_dir / "cache" / "meta"


def _plan_file(ctx: ServiceContext, plan_id: str) -> Path:
    if not _PLAN_ID_RE.match(plan_id):
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"计划编号不合法：{plan_id!r}", {"plan_id": plan_id}
        )
    return _cache_root(ctx) / f"{plan_id}.json"


def _expired(why: str, **details: Any) -> PaperNestError:
    """与 word、ingest_web 的 `plan_expired` 同形。"""
    return PaperNestError(
        ErrorCode.INVALID_ARGUMENT,
        f"计划已过期（{why}），请重新预览后再执行",
        {**details, "reason": "plan_expired", "why": why},
    )


def _load_plan(ctx: ServiceContext, plan_id: str) -> _StoredPlan:
    path = _plan_file(ctx, plan_id)
    if not path.is_file():
        raise _expired("找不到该计划，可能已用过或已清理", plan_id=plan_id)
    return _StoredPlan.model_validate_json(path.read_text(encoding="utf-8"))


def get_plan(
    ctx: ServiceContext, plan_id: str, *, now: Callable[[], datetime] = datetime.now
) -> MetaPlan:
    """取回暂存的计划（MCP 的 apply 预览用）；不存在或过期报 plan_expired。"""
    stored = _load_plan(ctx, plan_id)
    if now() >= stored.plan.expires_at:
        raise _expired("计划超过 1 小时", plan_id=plan_id)
    return stored.plan


def _sweep_stale(ctx: ServiceContext, now: datetime) -> None:
    """清掉过期或残缺的计划文件（.papernest 内部缓存，Library.trash 不收，直接删）。"""
    root = _cache_root(ctx)
    if not root.is_dir():
        return
    for f in root.glob("*.json"):
        try:
            stale = (
                _StoredPlan.model_validate_json(f.read_text(encoding="utf-8")).plan.expires_at
                <= now
            )
        except (OSError, ValueError):
            stale = True
        if stale:
            with suppress(OSError):
                f.unlink()


# ---- 候选构造 ----


def _work_authors(work: WorkMeta) -> list[str]:
    return [a for a in (x.display() for x in work.authors) if a]


def _clean_abs(text: str | None) -> str | None:
    return clean_abstract(text) if text else None


def _entry_type_of(work: WorkMeta) -> RefEntryType:
    if work.source == "crossref":
        return entry_type_from_crossref(work.work_type)
    return entry_type_from_openalex(work.work_type)


def _cand_from_work(
    work: WorkMeta, key: str, origin: Literal["doi", "hit", "file"]
) -> MetaCandidate:
    return MetaCandidate(
        key=key,
        origin=origin,
        title=strip_html(work.title) if work.title else None,
        authors=_work_authors(work),
        year=clean_year(work.year),
        journal=work.journal,
        journal_short=work.journal_short,
        doi=normalize_doi(work.doi),
        volume=work.volume,
        issue=work.issue,
        pages=work.pages,
        abstract=_clean_abs(work.abstract),
        entry_type=_entry_type_of(work),
    )


def _cand_from_record(rec: RefRecord) -> MetaCandidate:
    return MetaCandidate(
        key=f"file:{rec.index}",
        origin="file",
        title=rec.title,
        authors=list(rec.authors),
        year=rec.year,
        journal=rec.journal,
        doi=rec.doi,
        url=rec.url,
        accessed=rec.accessed,
        volume=rec.volume,
        issue=rec.issue,
        pages=rec.pages,
        abstract=rec.abstract,
        keywords=list(rec.keywords),
        entry_type=rec.entry_type,
        warnings=list(rec.warnings),
    )


def _read_file_source(src: FileSource) -> tuple[bytes, str]:
    if src.path is not None:
        p = Path(src.path)
        if not p.is_file():
            raise PaperNestError(ErrorCode.SOURCE_MISSING, f"找不到文件：{p}", {"path": str(p)})
        return p.read_bytes(), p.name
    assert src.data_b64 is not None and src.filename is not None
    try:
        return base64.b64decode(src.data_b64, validate=True), src.filename
    except (binascii.Error, ValueError) as e:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "上传内容不是合法的 base64") from e


# ---- 计划 ----


def plan_ingest_meta(
    ctx: ServiceContext,
    source: MetaSource | dict[str, Any],
    *,
    write_notes: bool | None = None,
    now: Callable[[], datetime] = datetime.now,
) -> MetaPlan:
    """解析来源、做一次本地查重（手上已有的 DOI 与网址），不触网、不调 LLM。"""
    src = _SOURCE_ADAPTER.validate_python(source) if isinstance(source, dict) else source
    write = write_notes if write_notes is not None else src.kind != "file"
    started = now()
    _sweep_stale(ctx, started)
    with ctx.library.write_lock():
        ctx.index.sync()  # 库内 DOI 与网址查重要看到最新的笔记

    cands: list[MetaCandidate] = []
    pre_invalid: dict[str, str] = {}  # 在构造阶段就判无效的 key → 原因
    pre_dup: dict[str, str | None] = {}  # 查新里已标记在库的 key → 命中 citekey
    parse_errors: list[RefParseErrorItem] = []
    warnings: list[str] = []

    if isinstance(src, DoiSource):
        seen_raw: set[str] = set()
        for chunk in src.dois:
            for tok in chunk.split():
                norm = normalize_doi(tok)
                if norm is None or not is_valid_doi(norm):
                    key = f"doi:{tok}"
                    if key not in pre_invalid:
                        pre_invalid[key] = f"不是合法的 DOI：{tok}"
                        cands.append(MetaCandidate(key=key, origin="doi"))
                    continue
                if norm in seen_raw:
                    continue
                seen_raw.add(norm)
                cands.append(MetaCandidate(key=f"doi:{norm}", origin="doi", doi=norm))
        if not cands:
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "没有给出 DOI")
    elif isinstance(src, HitSource):
        if not src.keys:
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "没有给出查新候选")
        hits = {h.key: h for h in ctx.state.discovery_hits_list(src.run_id)}
        if not hits:
            raise PaperNestError(
                ErrorCode.NOT_FOUND,
                f"找不到查新运行或它没有候选：{src.run_id}",
                {"run_id": src.run_id},
            )
        seen_keys: set[str] = set()
        for k in src.keys:
            if k in seen_keys:
                continue
            seen_keys.add(k)
            key = f"hit:{src.run_id}:{k}"
            h = hits.get(k)
            if h is None:
                pre_invalid[key] = "找不到这条查新候选"
                cands.append(MetaCandidate(key=key, origin="hit"))
                continue
            cand = MetaCandidate(
                key=key,
                origin="hit",
                title=h.title,
                authors=list(h.authors),
                year=clean_year(h.year),
                journal=h.journal,
                doi=normalize_doi(h.doi),
                abstract=_clean_abs(h.abstract),
                hit_run_id=src.run_id,
                hit_key=k,
            )
            cands.append(cand)
            if h.status == "wanted":
                pre_invalid[key] = "待下载条目不转题录，请先在待下载里处理"
            elif h.status == "dismissed":
                pre_invalid[key] = "这条候选已被忽略"
            elif h.status == "excluded":
                pre_invalid[key] = "这条候选已被排除"
            elif h.status == "in_inbox":
                pre_invalid[key] = "这条候选的文件已在收件箱里"
            elif h.status == "in_library":
                pre_dup[key] = h.matched_citekey
    else:
        data, fname = _read_file_source(src)
        parsed = parse_refs(data, fname)
        warnings.extend(parsed.warnings)
        parse_errors = [
            RefParseErrorItem(index=e.index, line=e.line, message=e.message) for e in parsed.errors
        ]
        cands = [_cand_from_record(r) for r in parsed.records]
        if not cands:
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "文件里没有可读的题录条目")

    items: list[MetaPlanItem] = []
    first_by_doi: dict[str, int] = {}
    first_by_url: dict[str, int] = {}
    for n, c in enumerate(cands, start=1):
        item = MetaPlanItem(
            key=c.key,
            title=c.title,
            year=c.year,
            journal=c.journal,
            doi=c.doi,
            entry_type=c.entry_type if c.title or c.origin != "doi" else None,
            has_abstract=bool(c.abstract),
            warnings=list(c.warnings),
            verdict="new",
        )
        flagged = pre_invalid.get(c.key)
        if c.key in pre_dup:
            item.verdict = "duplicate"
            item.match = pre_dup[c.key]
            item.reason = "查新里已标记为在库" + (f"（{item.match}）" if item.match else "")
        elif flagged is not None:
            item.verdict, item.reason = "invalid", flagged
        elif c.origin == "file" and c.entry_type == "webpage" and not c.url:
            item.verdict, item.reason = "invalid", "网页条目没有网址"
        elif c.origin == "file" and is_missing_title(c.title) and not c.doi:
            item.verdict, item.reason = "invalid", "没有标题也没有 DOI"
        else:
            lib_hit = ctx.index.find_by_doi(c.doi) if c.doi else []
            reason = f"DOI {c.doi} 已在库中" if lib_hit else ""
            if not lib_hit and c.url:
                lib_hit = ctx.index.find_by_url(c.url)
                reason = f"网址已在库中（{lib_hit[0]}）" if lib_hit else ""
            if lib_hit:
                item.verdict, item.match = "duplicate", lib_hit[0]
                item.reason = reason if "（" in reason else f"{reason}（{lib_hit[0]}）"
            elif c.doi and c.doi in first_by_doi:
                item.verdict = "duplicate"
                item.reason = f"与第 {first_by_doi[c.doi]} 条重复（同一个 DOI）"
            elif c.url and c.url in first_by_url:
                item.verdict = "duplicate"
                item.reason = f"与第 {first_by_url[c.url]} 条重复（同一个网址）"
        if item.verdict == "new":
            if c.doi:
                first_by_doi.setdefault(c.doi, n)
            if c.url:
                first_by_url.setdefault(c.url, n)
        item.selected_default = item.verdict == "new"
        items.append(item)

    chosen = [i for i in items if i.selected_default]
    llm_calls = len(chosen) if write else 0
    net = 0
    for i in chosen:
        c = next(x for x in cands if x.key == i.key)
        if c.entry_type == "webpage":
            continue
        if c.doi:
            net += 1  # Crossref
            if write and not c.abstract:
                net += 1  # 取摘要可能多发一次 OpenAlex
    plan_id = uuid.uuid4().hex[:12]
    created = now()
    plan = MetaPlan(
        plan_id=plan_id,
        created_at=created,
        expires_at=created + PLAN_TTL,
        source_kind=src.kind,
        items=items,
        parse_errors=parse_errors,
        write_notes=write,
        llm_calls=llm_calls,
        network_calls_estimate=net,
        warnings=warnings,
    )
    stored = _StoredPlan(plan=plan, candidates={c.key: c for c in cands})
    ctx.library.atomic_write(_plan_file(ctx, plan_id), stored.model_dump_json())
    return plan


# ---- 提交任务 ----


def apply_ingest_meta(
    ctx: ServiceContext,
    plan_id: str,
    selected: list[str] | None = None,
    *,
    write_notes: bool | None = None,
    confirm: bool = False,
    runner: JobRunner | None = None,
    now: Callable[[], datetime] = datetime.now,
) -> JobRecord:
    """校验计划（存在、未过期、键合法、LLM 次数确认）后提交任务 `ingest_meta`。

    有执行器（参数或当前线程的）就后台提交；没有就在当前线程前台跑完（CLI 与测试）。
    """
    stored = _load_plan(ctx, plan_id)
    plan = stored.plan
    if now() >= plan.expires_at:
        raise _expired("计划超过 1 小时", plan_id=plan_id)
    by_key = {i.key: i for i in plan.items}
    if selected is not None:
        bad = [k for k in selected if k not in by_key]
        if bad:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                f"计划里没有这些条目：{bad}",
                {"plan_id": plan_id, "bad": bad},
            )
    keys = selected if selected is not None else [i.key for i in plan.items if i.selected_default]
    write = write_notes if write_notes is not None else plan.write_notes
    calls = sum(1 for k in dict.fromkeys(keys) if by_key[k].verdict == "new") if write else 0
    if calls > CONFIRM_THRESHOLD and not confirm:
        raise PaperNestError(
            ErrorCode.CONFIRMATION_REQUIRED,
            f"预计最多调用 LLM {calls} 次（超过 {CONFIRM_THRESHOLD} 次），需要确认后才会执行",
            {"estimated_calls": calls, "threshold": CONFIRM_THRESHOLD},
        )
    params = IngestMetaParams(
        plan_id=plan_id, selected=selected, write_notes=write_notes
    ).model_dump(mode="json")
    active = runner or current_runner()
    if active is not None:
        job_id = active.submit(TASK_KIND, params)
        record = active.state.job_get(job_id)
        assert record is not None
        return record
    return run_foreground(ctx, TASK_KIND, params, console=False)


# ---- 核对（第 3.2 节）与摘要（第 3.3 节） ----


@dataclass
class _Lookup:
    work: WorkMeta | None = None  # 第一个查到的记录（Crossref 优先）
    works: list[WorkMeta] = field(default_factory=list)  # 取摘要的顺序：Crossref → OpenAlex
    errors: list[str] = field(default_factory=list)
    asked_openalex: bool = False


def _crossref_by_doi(ctx: ServiceContext, doi: str, lk: _Lookup) -> None:
    if ctx.crossref is None:
        lk.errors.append("Crossref 未装配")
        return
    try:
        w = ctx.crossref.by_doi(doi)
    except PaperNestError as e:
        if e.code != ErrorCode.EXTERNAL_SERVICE:
            raise
        lk.errors.append(f"Crossref：{e.message}")
        return
    if w is not None:
        lk.works.append(w)


def _openalex_by_doi(ctx: ServiceContext, doi: str, lk: _Lookup) -> None:
    if ctx.openalex is None:
        return
    lk.asked_openalex = True
    try:
        w = ctx.openalex.work_by_doi(doi)
    except PaperNestError as e:
        if e.code != ErrorCode.EXTERNAL_SERVICE:
            raise
        lk.errors.append(f"OpenAlex：{e.message}")
        return
    if w is not None:
        lk.works.append(w)


def _lookup_doi(ctx: ServiceContext, doi: str) -> _Lookup:
    """Crossref → 查不到再 OpenAlex。"""
    lk = _Lookup()
    _crossref_by_doi(ctx, doi, lk)
    if not lk.works:
        _openalex_by_doi(ctx, doi, lk)
    lk.work = lk.works[0] if lk.works else None
    return lk


@dataclass
class _Verified:
    cand: MetaCandidate
    works: list[WorkMeta] = field(default_factory=list)
    asked_openalex: bool = False
    status: Literal["ok", "invalid", "failed", "review"] = "ok"
    reason: str = ""
    review_payload: dict[str, Any] | None = None


def _verify_doi_source(ctx: ServiceContext, cand: MetaCandidate) -> _Verified:
    assert cand.doi
    lk = _lookup_doi(ctx, cand.doi)
    if lk.work is None:
        if lk.errors:
            return _Verified(cand, status="failed", reason="查询失败：" + "；".join(lk.errors))
        return _Verified(cand, status="invalid", reason="查无此 DOI")
    found = _cand_from_work(lk.work, cand.key, "doi")
    found.doi = found.doi or cand.doi
    if is_missing_title(found.title):
        return _Verified(cand, status="invalid", reason="查到的记录没有标题")
    return _Verified(found, lk.works, lk.asked_openalex)


def _verify_hit(ctx: ServiceContext, cand: MetaCandidate, threshold: float) -> _Verified:
    out = cand.model_copy(deep=True)
    lk = _Lookup()
    if cand.doi:
        _crossref_by_doi(ctx, cand.doi, lk)
        if lk.works:
            cr = lk.works[0]
            if cr.title and cand.title and title_similarity(cand.title, cr.title) < threshold:
                out.warnings.append("Crossref 记录的标题与查新候选不一致，沿用查新题录")
            else:
                if cr.title:
                    out.title = strip_html(cr.title)
                out.authors = _work_authors(cr) or out.authors
                out.year = clean_year(cr.year) or out.year
                out.journal = cr.journal or out.journal
                out.journal_short = cr.journal_short or out.journal_short
                out.volume, out.issue, out.pages = cr.volume, cr.issue, cr.pages
                if cr.work_type:
                    out.entry_type = entry_type_from_crossref(cr.work_type)
        elif lk.errors:
            out.warnings.append("Crossref 未核实，沿用查新题录：" + "；".join(lk.errors))
    return _Verified(out, lk.works, False)


def _verify_file(ctx: ServiceContext, cand: MetaCandidate, threshold: float) -> _Verified:
    if not cand.doi or cand.entry_type == "webpage":
        return _Verified(cand.model_copy(deep=True))
    lk = _lookup_doi(ctx, cand.doi)
    if lk.work is None:
        why = "；".join(lk.errors) if lk.errors else "Crossref 与 OpenAlex 都查不到"
        out = cand.model_copy(deep=True)
        out.warnings.append(f"DOI 未核实：{why}")
        return _Verified(out, [], lk.asked_openalex)
    found = _cand_from_work(lk.work, cand.key, "file")
    found.doi = found.doi or cand.doi
    sim = 1.0 if is_missing_title(cand.title) else title_similarity(cand.title or "", lk.work.title)
    # 文件只补查到记录里为空的项
    found.abstract = found.abstract or cand.abstract
    found.url = cand.url
    found.accessed = cand.accessed
    found.keywords = list(cand.keywords)
    found.warnings = list(cand.warnings)
    if sim >= threshold:
        return _Verified(found, lk.works, lk.asked_openalex)
    return _Verified(
        cand,
        lk.works,
        lk.asked_openalex,
        status="review",
        reason="doi_mismatch",
        review_payload={
            "reason": "doi_mismatch",
            "candidate": cand.model_dump(mode="json"),
            "found": found.model_dump(mode="json"),
            "similarity": sim,
        },
    )


def _finalize_abstract(ctx: ServiceContext, v: _Verified, *, write_notes: bool) -> None:
    """取用顺序：来源自带 → Crossref → OpenAlex；只在前一项为空时才看后一项。

    为摘要单独多发的 OpenAlex 请求只在写简版笔记时发。
    """
    cand = v.cand
    text = _clean_abs(cand.abstract)
    for w in v.works:
        if text:
            break
        text = _clean_abs(w.abstract)
    if (
        not text
        and write_notes
        and cand.doi
        and cand.entry_type != "webpage"
        and not v.asked_openalex
    ):
        lk = _Lookup()
        _openalex_by_doi(ctx, cand.doi, lk)
        for w in lk.works:
            text = text or _clean_abs(w.abstract)
    cand.abstract = text


# ---- P12 ----


def _system_prompt(ctx: ServiceContext) -> str:
    cfg = ctx.library.config
    profile_path = ctx.library.root / "profile.md"
    profile = profile_path.read_text(encoding="utf-8-sig") if profile_path.is_file() else None
    tags = [(t.name, t.description) for t in ctx.vocab.tags]
    methods = [m.name for m in ctx.vocab.methods if not m.unreviewed][:120]
    return abstract_note.render_system(tags, profile, cfg.note.sections, cfg.note.language, methods)


def extract_abstract_note(
    ctx: ServiceContext,
    cand: MetaCandidate,
    *,
    job_id: str | None = None,
    system: str | None = None,
) -> AbstractExtraction:
    """P12。缓存以 sha256(user 消息) 为键（题录条目没有源文件哈希）。"""
    cfg = ctx.library.config
    model = cfg.llm.model_summarize
    user = abstract_note.render_user(
        title=cand.title or "",
        authors=cand.authors,
        year=cand.year,
        journal=cand.journal,
        entry_type=cand.entry_type,
        abstract=cand.abstract,
    )
    schema = abstract_note.schema_for([s.id for s in cfg.note.sections], bool(cand.abstract))
    key = hashlib.sha256(user.encode("utf-8")).hexdigest()
    cached = ctx.state.extract_cache_get(key, abstract_note.PROMPT_VERSION, model)
    if cached is not None:
        try:
            return schema.model_validate(cached)
        except ValueError:
            pass  # 缓存格式过期，重新抽取

    def on_event(msg: str) -> None:
        if job_id:
            ctx.state.job_log(job_id, scrub_text(f"[{cand.key}] LLM {msg}"))

    result = ctx.require_llm().complete_json(
        "summarize",
        system if system is not None else _system_prompt(ctx),
        user,
        schema,
        job_id=job_id,
        on_event=on_event,
    )
    ctx.state.extract_cache_put(
        key, abstract_note.PROMPT_VERSION, model, result.model_dump(mode="json")
    )
    return result


# ---- 建条目（第 5.3 节第 3、4 步） ----


def _initials(journal: str) -> str | None:
    words = [w for w in re.findall(r"[A-Za-z0-9]+", journal) if w.lower() not in _STOP_WORDS]
    if not words:
        return None
    if len(words) == 1:
        return words[0]  # 单词刊名（Nature）不缩成一个字母
    return "".join(w[0].upper() for w in words)


def _meta_abbr(
    vocab: Vocab,
    entry_type: str,
    journal: str | None,
    short: str | None,
    suggested: str | None,
) -> tuple[str | None, str | None]:
    """citekey 的出处缩写位，返回 (缩写, 警告)。

    词表有就用 → 非 article/review 用固定词 → LLM 建议 → Crossref 短名 → 实词首字母。
    收编进词表一律 unreviewed；与已有缩写冲突时写 unknown 并给警告（不进审核）。
    """
    if entry_type not in ("article", "review"):
        return citekey_abbr(vocab, entry_type, journal, None, None), None
    if not journal:
        return None, None
    known = vocab.journal_abbr(journal)
    if known:
        return known, None
    abbr: str | None = None
    for raw in (suggested, short, _initials(journal)):
        cleaned = re.sub(r"[^A-Za-z0-9]", "", raw or "")
        if cleaned:
            abbr = cleaned
            break
    if abbr is None:
        return None, f"期刊「{journal}」没有可用的缩写，citekey 中段写 unknown"
    try:
        vocab.add_journal(journal, abbr, unreviewed=True)
    except PaperNestError as e:
        if e.code != ErrorCode.VOCAB_CONFLICT:
            raise
        return None, (
            f"期刊缩写 {abbr} 已被别的期刊占用（{e.message}），citekey 中段写 unknown，"
            "可事后用 maintenance.rename 或词表修改"
        )
    return abbr, None


def create_entry(
    ctx: ServiceContext,
    cand: MetaCandidate,
    ex: AbstractExtraction | None,
    *,
    extra_warnings: list[str] | None = None,
) -> CreatedEntry:
    """写一篇只有题录的笔记（不写 papers/、text/）并在收件登记"新入库"。

    `ex` 为 None 表示不调 LLM（第 4.1 节）。`cand.abstract` 已是清洗后的纯文本。
    """
    if is_missing_title(cand.title):
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "没有标题，无法建条目", {"key": cand.key})
    assert cand.title is not None
    lib = ctx.library
    warns = [*cand.warnings, *(extra_warnings or [])]
    entry_type: str = cand.entry_type
    if ex is not None and entry_type in ("article", "review"):
        entry_type = ex.entry_type  # LLM 只能在这两者之间改判
    accessed = cand.accessed
    if entry_type == "webpage" and accessed is None:
        accessed = date.today()
        warns.append("没有访问日期，已用导入当天")
    basis: Literal["abstract", "metadata"] = (
        "abstract" if (ex is not None and cand.abstract) else "metadata"
    )
    year = clean_year(cand.year)

    with lib.write_lock():
        ctx.index.sync()
        vocab = copy.deepcopy(ctx.vocab)  # 在副本上改，落盘成功后才替换并保存
        abbr, abbr_warn = _meta_abbr(
            vocab,
            entry_type,
            cand.journal,
            cand.journal_short,
            ex.journal_abbr if ex else None,
        )
        if abbr_warn:
            warns.append(abbr_warn)
        condensed = ex.condensed_title if ex else None
        if not _has_alnum(condensed):
            condensed = _fallback_condensed(cand.title)
        citekey = ck_mod.uniquify(
            ck_mod.build(year, abbr, condensed or "Paper"), known_citekeys(ctx)
        )
        if ex is not None:
            src_ex = IngestExtraction.model_construct(
                entry_type=ex.entry_type,
                type=ex.type,
                tags=list(ex.tags),
                keywords=list(ex.keywords),
                methods=ex.methods,
                characterization=list(ex.characterization),
                system=ex.system,
                sections=dict(ex.sections),
            )
        else:
            kws: list[str] = []
            seen: set[str] = set()
            for k in cand.keywords:
                k = k.strip()
                if k and k.casefold() not in seen:
                    seen.add(k.casefold())
                    kws.append(k)
            src_ex = IngestExtraction.model_construct(
                entry_type="article", type=None, tags=[], keywords=kws[:10], methods="",
                characterization=[], system="", sections={},
            )  # fmt: skip
        res = Resolved(
            title=cand.title,
            authors=list(cand.authors),
            year=year,
            journal=cand.journal,
            doi=normalize_doi(cand.doi),
            volume=cand.volume,
            issue=cand.issue,
            pages=cand.pages,
            source="crossref_doi" if cand.origin != "file" or not cand.doi else "llm",
            doi_status="unverified"
            if any("DOI 未核实" in w for w in warns)
            else ("none" if not cand.doi else "verified"),
        )
        note = build_note(
            ctx, vocab, src_ex, res, citekey, [],
            entry_type=entry_type, url=cand.url, accessed=accessed,
        )  # fmt: skip
        paper = note.paper.model_copy(update={"status": Status.UNREAD, "note_basis": basis})
        sections = list(note.sections)
        if cand.abstract:
            sections.append(Section(id=None, heading=ABSTRACT_HEADING, content=cand.abstract))
        note = Note(paper=paper, sections=order_new_sections(sections))
        lib.atomic_write(lib.note_path(citekey), dump_note(note))
        if (
            len(vocab.tags) != len(ctx.vocab.tags)
            or len(vocab.journals) != len(ctx.vocab.journals)
            or len(vocab.methods) != len(ctx.vocab.methods)
        ):
            try:
                vocab.save()
            except (OSError, PaperNestError) as e:
                warns.append(f"词表保存失败（新增项未写入）：{e}")
        ctx.vocab = vocab
        ctx.index.sync()
        ctx.state.triage_add(citekey)
    _mark_hit(ctx, cand, citekey, "meta_ingest")
    return CreatedEntry(citekey=citekey, note_basis=basis, warnings=warns)


def _mark_hit(ctx: ServiceContext, cand: MetaCandidate, citekey: str | None, by: str) -> None:
    """查新候选记为已在库（`matched_by` 建条目时为 meta_ingest，重复时为命中层）。"""
    if not (cand.hit_run_id and cand.hit_key and citekey):
        return
    with suppress(PaperNestError):
        ctx.state.discovery_hit_update(
            cand.hit_run_id,
            cand.hit_key,
            status="in_library",
            matched_citekey=citekey,
            matched_by=by,
        )


# ---- 审核 meta_check ----


def _open_review(
    ctx: ServiceContext,
    plan_id: str | None,
    cand: MetaCandidate,
    payload: dict[str, Any],
    write_notes: bool,
    job_id: str | None,
) -> str:
    full = {
        **payload,
        "plan_id": plan_id,
        "key": cand.key,
        "write_notes": write_notes,
        "message": (
            "文件里的 DOI 与查到的记录标题不一致，请选择采用哪一边。"
            if payload["reason"] == "doi_mismatch"
            else "与库内已有条目标题相似但 DOI 不同，请确认是否重复。"
        ),
    }
    return ctx.state.review_add("meta_check", full, job_id).id


class ReviewIngestResult(_Model):
    citekey: str | None = None
    duplicate_of: str | None = None
    note_basis: str | None = None
    warnings: list[str] = Field(default_factory=list)


def ingest_from_review(
    ctx: ServiceContext, payload: dict[str, Any], use: str | None, *, job_id: str | None = None
) -> ReviewIngestResult:
    """`meta_check` 裁决"入库"：同步建条目；`write_notes` 时调一次 P12（缓存命中不重复调）。

    `doi_mismatch` 必须给 `use`（found | candidate）；`candidate` 整条按文件题录，DOI 也用文件里的
    （10e 验收裁决：用户选"按文件的"就是信文件，DOI 不丢）。
    `suspect_duplicate` 是用户明确要入库，不再查重；`use` 对它没有意义，给了就忽略并提示。
    """
    reason = payload.get("reason")
    cand = MetaCandidate.model_validate(payload["candidate"])
    warns: list[str] = []
    if reason == "doi_mismatch":
        if use == "found":
            cand = MetaCandidate.model_validate(payload["found"])
        elif use == "candidate":
            cand = cand.model_copy(deep=True)
            cand.warnings.append("已按审核采用文件里的题录与 DOI（DOI 查到的记录标题与文件不一致）")
        else:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                "doi_mismatch 条目要用 use 指明采用哪一边：found 或 candidate",
                {"actions": ["found", "candidate"]},
            )
        verdict = dedupe.check(ctx, doi=cand.doi, title=cand.title or "", url=cand.url)
        if verdict.verdict == "duplicate":
            _mark_hit(ctx, cand, verdict.match, verdict.layer or "title")
            return ReviewIngestResult(
                duplicate_of=verdict.match,
                warnings=[f"已在库中：{verdict.match}（{verdict.layer}），未入库"],
            )
        warns.extend(verdict.warnings)
    elif use is not None:
        warns.append("suspect_duplicate 条目不需要 use，已忽略")
    ex = extract_abstract_note(ctx, cand, job_id=job_id) if payload.get("write_notes") else None
    created = create_entry(ctx, cand, ex, extra_warnings=warns)
    return ReviewIngestResult(
        citekey=created.citekey, note_basis=created.note_basis, warnings=created.warnings
    )


# ---- 任务（第 5.3 节） ----


class _Runner:
    def __init__(
        self,
        ctx: ServiceContext,
        stored: _StoredPlan,
        write_notes: bool,
        job: JobHandle,
        report: MetaIngestReport,
    ) -> None:
        self.ctx = ctx
        self.plan = stored.plan
        self.cands = stored.candidates
        self.write = write_notes
        self.job = job
        self.report = report
        self.job_id = job.job_id
        cfg = ctx.library.config.ingest
        self.cross_thr = cfg.crossref_title_threshold
        self.dup_thr = cfg.title_duplicate_threshold
        self.system = _system_prompt(ctx) if write_notes else ""
        self.seen: list[tuple[str | None, str]] = []  # 本批已处理的 (doi, 标题)
        self.open_reviews = {
            (p.get("plan_id"), p.get("key")): it.id
            for it in ctx.state.review_list(status="open", kind="meta_check")
            for p in [it.payload]
        }

    def _fail(self, key: str, reason: str) -> None:
        self.report.failed.append(MetaFailed(key=key, reason=reason))

    def run_item(self, item: MetaPlanItem) -> None:
        ctx, rep = self.ctx, self.report
        cand = self.cands[item.key]
        if item.verdict == "invalid":
            rep.invalid.append(MetaFailed(key=item.key, reason=item.reason or "无效条目"))
            return
        if item.verdict == "duplicate":
            rep.duplicates.append(
                MetaDuplicate(
                    key=item.key,
                    title=item.title,
                    match=item.match,
                    layer="doi"
                    if item.match and cand.doi
                    else ("batch" if not item.match else "url"),
                    detail=item.reason or "",
                )
            )
            _mark_hit(ctx, cand, item.match, "doi" if cand.doi else "url")
            return
        prior = self.open_reviews.get((self.plan.plan_id, item.key))
        if prior:  # 续跑：上一次已开了审核
            rep.reviews.append(MetaReviewRef(key=item.key, item_id=prior, reason="resumed"))
            return
        # 续跑与运行期间新入库的：先按手上已有的 DOI / 网址在本地判一次，省网络请求
        with ctx.library.write_lock():
            ctx.index.sync()
        local = ctx.index.find_by_doi(cand.doi) if cand.doi else []
        layer: Literal["doi", "url"] = "doi"
        if not local and cand.url:
            local, layer = ctx.index.find_by_url(cand.url), "url"
        if local:
            rep.duplicates.append(
                MetaDuplicate(key=item.key, title=item.title, match=local[0], layer=layer)
            )
            _mark_hit(ctx, cand, local[0], layer)
            return

        # 核对
        if cand.origin == "doi":
            v = _verify_doi_source(ctx, cand)
        elif cand.origin == "hit":
            v = _verify_hit(ctx, cand, self.cross_thr)
        else:
            v = _verify_file(ctx, cand, self.cross_thr)
        if v.status == "invalid":
            rep.invalid.append(MetaFailed(key=item.key, reason=v.reason))
            return
        if v.status == "failed":
            self._fail(item.key, v.reason)
            return
        _finalize_abstract(ctx, v, write_notes=self.write)
        if v.status == "review":
            assert v.review_payload is not None
            found = MetaCandidate.model_validate(v.review_payload["found"])
            found.abstract = found.abstract or v.cand.abstract
            v.review_payload["found"] = found.model_dump(mode="json")
            v.review_payload["candidate"] = v.cand.model_dump(mode="json")
            rid = _open_review(
                ctx, self.plan.plan_id, v.cand, v.review_payload, self.write, self.job_id
            )
            rep.reviews.append(MetaReviewRef(key=item.key, item_id=rid, reason="doi_mismatch"))
            return
        final = v.cand
        title = final.title or ""

        # 批内去重：同 DOI 或标题相似 ≥ 阈值只留第一条
        for seen_doi, seen_title in self.seen:
            if (final.doi and seen_doi == final.doi) or (
                title and seen_title and title_similarity(title, seen_title) >= self.dup_thr
            ):
                rep.duplicates.append(
                    MetaDuplicate(
                        key=item.key, title=title, layer="batch", detail="同一批里已有相同的条目"
                    )
                )
                return
        self.seen.append((final.doi, title))

        # 查重（第 3.4 节）
        with ctx.library.write_lock():
            ctx.index.sync()
            verdict = dedupe.check(ctx, doi=final.doi, title=title, url=final.url)
        if verdict.verdict == "duplicate":
            rep.duplicates.append(
                MetaDuplicate(
                    key=item.key,
                    title=title,
                    match=verdict.match,
                    layer=verdict.layer or "title",
                    detail=verdict.reason,
                )
            )
            _mark_hit(ctx, final, verdict.match, verdict.layer or "title")
            return
        if verdict.verdict == "suspect":
            payload = {
                "reason": "suspect_duplicate",
                "candidate": final.model_dump(mode="json"),
                "match": {"citekey": verdict.match, "similarity": verdict.similarity},
                "similarity": verdict.similarity,
            }
            rid = _open_review(ctx, self.plan.plan_id, final, payload, self.write, self.job_id)
            rep.reviews.append(MetaReviewRef(key=item.key, item_id=rid, reason="suspect_duplicate"))
            return

        # P12（失败不建条目、不落半成品）
        ex: AbstractExtraction | None = None
        if self.write:
            ex = extract_abstract_note(ctx, final, job_id=self.job_id, system=self.system)
        created = create_entry(ctx, final, ex, extra_warnings=list(verdict.warnings))
        rep.created.append(
            MetaCreated(
                key=item.key,
                citekey=created.citekey,
                title=title,
                note_basis=created.note_basis,
                warnings=created.warnings,
            )
        )
        self.job.log(scrub_text(f"[{item.key}] 已建 {created.citekey}（{created.note_basis}）"))


def run_ingest_meta(
    ctx: ServiceContext, params: IngestMetaParams, job: JobHandle
) -> MetaIngestReport:
    stored = _load_plan(ctx, params.plan_id)
    plan = stored.plan
    write = params.write_notes if params.write_notes is not None else plan.write_notes
    by_key = {i.key: i for i in plan.items}
    keys = (
        list(dict.fromkeys(params.selected))
        if params.selected is not None
        else [i.key for i in plan.items if i.selected_default]
    )
    chosen = [by_key[k] for k in keys if k in by_key]
    report = MetaIngestReport()
    real_llm = ctx.llm
    counting: CountingLLM | None = None
    if write and any(i.verdict == "new" for i in chosen):
        real_llm = ctx.require_llm()  # 没有密钥：在建任何条目之前就失败
        counting = CountingLLM(real_llm)
        ctx.llm = counting
    runner = _Runner(ctx, stored, write, job, report)
    total = len(chosen)
    job.progress(0, total, "")
    try:
        for n, item in enumerate(chosen, start=1):
            job.check_cancelled()
            try:
                runner.run_item(item)
            except PaperNestError as e:
                if e.code == ErrorCode.CANCELLED or e.code in CREDENTIAL_CODES:
                    raise
                runner._fail(item.key, e.message)
                job.log(scrub_text(f"[{item.key}] 失败：{e.message}"))
            except Exception as e:  # noqa: BLE001 - 一条出错不中断整批
                log_internal_error(ctx, job.job_id, item.key)
                runner._fail(item.key, f"{type(e).__name__}: {e}")
            job.progress(n, total, item.title or item.key)
    finally:
        ctx.llm = real_llm
    if counting is not None:
        report.llm_calls = counting.calls
    with suppress(OSError):
        _plan_file(ctx, params.plan_id).unlink()  # 做完了；取消或中断时保留，供续跑
    return report


register(JobKind(name=TASK_KIND, params_model=IngestMetaParams, fn=run_ingest_meta, resumable=True))
