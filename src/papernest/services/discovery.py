"""查新服务（规格 08 第 4 节）：按"领域"用 OpenAlex 穷举"期刊 × 时间窗 × 检索式"。

流程：解析期刊 → 分页取回并按 key 合并（每完成一个 (检索式, 期刊批) 就落盘，续跑只做剩下的）
→ 与库内、inbox、待下载清单去重（`discovery_dedupe`）→ 分类（`core.vocab.classify`）
→ 导出（`discovery_export`）→ 推进水位。去重只标状态，不改库内任何文件。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from papernest.adapters.base import OpenAlexClient, WorkMeta
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import normalize_doi
from papernest.core.state import (
    DiscoveryHit,
    DiscoveryMode,
    DiscoveryRun,
    HitStatus,
    Watermark,
)
from papernest.core.textsim import is_missing_title, normalize_journal_name
from papernest.core.vocab import DiscoveryConfig, DiscoveryField, classify, load_discovery
from papernest.services.context import ServiceContext
from papernest.services.discovery_dedupe import classify_hits_status
from papernest.services.discovery_export import UNCLEAR, ExportedRun, write_export
from papernest.services.jobs import RESUMED_FROM, JobHandle, JobKind, register

__all__ = [
    "DiscoverParams",
    "DiscoverPlan",
    "DiscoverResult",
    "ExportedRun",
    "FieldInfo",
    "QueryEstimate",
    "ResolvedJournal",
    "WatermarkPlan",
    "apply_set_watermark",
    "export_run",
    "get_run",
    "get_watermark",
    "list_fields",
    "list_hits",
    "list_runs",
    "plan_discover",
    "plan_set_watermark",
    "run_discover",
    "watermarks",
]

MAX_SOURCE_IDS = 50  # OpenAlex filter 的 source id 上限，由服务层分批
PAGE_SIZE = 200
_HIT_STATUS_NAMES = frozenset(get_args(HitStatus))
_FAIL_PREFIX = "检索批失败："


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DiscoverParams(_Model):
    field: str
    mode: Literal["auto", "backfill", "incremental"] = "auto"  # auto：有水位走增量，没有走回溯
    since: date | None = None  # 显式起点，只覆盖 from_date
    queries: list[str] | None = None  # 只跑其中几条（调试检索式用），不推进水位


class ResolvedJournal(_Model):
    name: str
    source_id: str | None
    how: Literal["vocab", "override", "search", "unresolved"]


class QueryEstimate(_Model):
    query: str
    count: int
    too_wide: bool  # 超过 max_results_per_query


class DiscoverPlan(_Model):
    field: str
    mode: Literal["backfill", "incremental"]
    from_date: date
    to_date: date | None
    journals: list[ResolvedJournal]
    queries: list[str]
    estimated: list[QueryEstimate]
    requests_estimate: int
    advances_watermark: bool
    warnings: list[str] = Field(default_factory=list)


class DiscoverResult(_Model):
    run_id: str
    field: str
    mode: Literal["backfill", "incremental"]
    from_date: date
    counts: dict[str, Any]
    warnings: list[str] = Field(default_factory=list)
    xlsx_path: str
    summary_path: str
    advanced_watermark: bool


class FieldInfo(_Model):
    name: str
    description: str
    queries: list[str]
    journals: str | list[str]
    backfill_years: int
    search_scope: str
    work_types: list[str]
    classify_on: str
    categories: list[str]
    last_scanned: str | None


class WatermarkPlan(_Model):
    field: str
    old: str | None
    new: str
    note: str
    changed: bool


class _RunSpec(_Model):
    """写进 `discovery_runs.params_json` 的解析结果；续跑只读它，不重解析。"""

    journals: list[ResolvedJournal]
    queries: list[str]
    work_types: list[str]
    search_scope: Literal["title_abstract", "all"]
    advances_watermark: bool
    scan_date: date
    unresolved: list[str] = Field(default_factory=list)

    @property
    def batches(self) -> list[list[str]]:
        ids: list[str] = []
        for j in self.journals:
            if j.source_id and j.source_id not in ids:
                ids.append(j.source_id)
        return [ids[i : i + MAX_SOURCE_IDS] for i in range(0, len(ids), MAX_SOURCE_IDS)]


def _today() -> date:
    return date.today()


def _bad(message: str, **details: Any) -> PaperNestError:
    return PaperNestError(ErrorCode.INVALID_ARGUMENT, message, details)


# ---- 领域与配置 ----


def _config(ctx: ServiceContext) -> DiscoveryConfig:
    return load_discovery(ctx.library.root / "vocab")


def _find_field(cfg: DiscoveryConfig, name: str) -> DiscoveryField:
    found = cfg.field(name.strip())
    if found is None:
        names = "、".join(f.name for f in cfg.fields) or "（还没有定义领域）"
        raise _bad(
            f"找不到领域：{name}。已有领域：{names}",
            field=name,
            available=[f.name for f in cfg.fields],
        )
    return found


def list_fields(ctx: ServiceContext) -> list[FieldInfo]:
    out: list[FieldInfo] = []
    for f in _config(ctx).fields:
        wm = ctx.state.watermark_get(f.name)
        out.append(
            FieldInfo(
                name=f.name,
                description=f.description,
                queries=list(f.queries),
                journals=f.journals if f.journals == "top" else list(f.journals),
                backfill_years=f.backfill_years,
                search_scope=f.search_scope,
                work_types=list(f.work_types),
                classify_on=f.classify_on,
                categories=[c.name for c in f.categories],
                last_scanned=wm.last_scanned if wm else None,
            )
        )
    return out


def _category_order(field: DiscoveryField | None) -> list[str]:
    return [*(c.name for c in field.categories), UNCLEAR] if field else [UNCLEAR]


# ---- 期刊解析 ----


def _override_for(overrides: dict[str, str], names: list[str]) -> str | None:
    wanted = {normalize_journal_name(n) for n in names}
    for key, value in overrides.items():
        if normalize_journal_name(key) in wanted:
            return value.strip().rsplit("/", 1)[-1] or None
    return None


def _resolve_journals(
    ctx: ServiceContext, field: DiscoveryField, cfg: DiscoveryConfig, oa: OpenAlexClient
) -> tuple[list[ResolvedJournal], list[str]]:
    vocab = ctx.vocab
    names: list[tuple[str, list[str], bool]] = []  # (名, 别名, 词表里有)
    seen: set[str] = set()
    if field.journals == "top":
        raw = [(j.name, list(j.aliases), True) for j in vocab.journals if j.top]
        if not raw:
            raise _bad("词表里没有标记 top 的期刊，无法解析 `journals: top`")
    else:
        raw = []
        for item in field.journals:
            entry = vocab.journal(item)
            raw.append(
                (entry.name, list(entry.aliases), True) if entry else (item.strip(), [], False)
            )
    for name, aliases, in_vocab in raw:
        key = vocab.journal_key(name)
        if name and key not in seen:
            seen.add(key)
            names.append((name, aliases, in_vocab))

    resolved: list[ResolvedJournal] = []
    warnings: list[str] = []
    for name, aliases, in_vocab in names:
        override = _override_for(cfg.source_overrides, [name, *aliases])
        if override:
            resolved.append(ResolvedJournal(name=name, source_id=override, how="override"))
            continue
        ref = None
        for candidate in (name, *aliases):
            ref = oa.find_source(candidate)
            if ref is not None:
                break
        if ref is None:
            resolved.append(ResolvedJournal(name=name, source_id=None, how="unresolved"))
            warnings.append(
                f"期刊未能解析为 OpenAlex source，已跳过：{name}（可在 source_overrides 手填）"
            )
        else:
            resolved.append(
                ResolvedJournal(name=name, source_id=ref.id, how="vocab" if in_vocab else "search")
            )
    if not any(j.source_id for j in resolved):
        raise _bad(
            "所有期刊都没能解析为 OpenAlex source，无法查新", journals=[j.name for j in resolved]
        )
    return resolved, warnings


# ---- 时间窗 ----


def _parse_day(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _window(
    ctx: ServiceContext,
    field: DiscoveryField,
    params: DiscoverParams,
    today: date,
) -> tuple[DiscoveryMode, date, list[str]]:
    warnings: list[str] = []
    wm = ctx.state.watermark_get(field.name)
    last = _parse_day(wm.last_scanned) if wm else None
    mode: DiscoveryMode
    if params.mode == "auto":
        mode = "incremental" if last else "backfill"
    elif params.mode == "incremental" and last is None:
        mode = "backfill"
        warnings.append("该领域还没有水位，无法增量，已改为回溯")
    else:
        mode = params.mode
    if params.since is not None:
        start = params.since
    elif mode == "incremental":
        assert last is not None
        start = last - timedelta(days=ctx.library.config.discovery.overlap_days)
    else:
        start = date(today.year - field.backfill_years + 1, 1, 1)
    return mode, start, warnings


def _clean_query(q: str) -> str:
    return " ".join(q.replace(",", " ").split())


def _pick_queries(field: DiscoveryField, requested: list[str] | None) -> list[str]:
    if requested is None:
        return list(field.queries)
    picked: list[str] = []
    for q in requested:
        cq = _clean_query(q)
        if cq not in field.queries:
            raise _bad(
                f"检索式不在该领域的定义里：{q}",
                query=q,
                available=list(field.queries),
            )
        if cq not in picked:
            picked.append(cq)
    if not picked:
        raise _bad("没有指定任何检索式")
    return picked


def _types(field: DiscoveryField) -> list[str] | None:
    return list(field.work_types) or None


# ---- 预览 ----


def plan_discover(ctx: ServiceContext, params: DiscoverParams) -> DiscoverPlan:
    """只读网络、不写 state：解析期刊，并对每条检索式取 meta.count。"""
    oa = ctx.require_openalex()
    cfg = _config(ctx)
    field = _find_field(cfg, params.field)
    today = _today()
    mode, start, warnings = _window(ctx, field, params, today)
    queries = _pick_queries(field, params.queries)
    journals, jwarn = _resolve_journals(ctx, field, cfg, oa)
    warnings += jwarn
    if field.authors:
        warnings.append("领域定义里的 authors 本阶段不实现，已忽略")
    spec = _RunSpec(
        journals=journals,
        queries=queries,
        work_types=list(field.work_types),
        search_scope=field.search_scope,
        advances_watermark=params.queries is None,
        scan_date=today,
    )
    limit = ctx.library.config.discovery.max_results_per_query
    estimated: list[QueryEstimate] = []
    requests = 0
    for q in queries:
        total = 0
        for batch in spec.batches:
            n = oa.count_works(
                search=q,
                source_ids=batch,
                from_date=start,
                to_date=None,
                search_scope=field.search_scope,
                work_types=_types(field),
            )
            total += n
            requests += max(1, math.ceil(min(n, limit) / PAGE_SIZE))
        wide = total > limit
        estimated.append(QueryEstimate(query=q, count=total, too_wide=wide))
        if wide:
            warnings.append(
                f"检索式「{q}」约 {total} 条，超过上限 {limit}，运行时会截断（检索式过宽）"
            )
    return DiscoverPlan(
        field=field.name,
        mode=mode,
        from_date=start,
        to_date=None,
        journals=journals,
        queries=queries,
        estimated=estimated,
        requests_estimate=requests,
        advances_watermark=spec.advances_watermark,
        warnings=warnings,
    )


# ---- 执行 ----


def _find_resumable(ctx: ServiceContext, field: str, job: JobHandle) -> DiscoveryRun | None:
    if job.job_id is None:
        return None
    rec = ctx.state.job_get(job.job_id)
    old = rec.params.get(RESUMED_FROM) if rec else None
    if not old:
        return None
    for run in ctx.state.discovery_run_list(field=field, limit=500):
        if run.job_id == old and run.status != "succeeded":
            return run
    return None


def _to_hit(run_id: str, w: WorkMeta, doi: str | None, key: str, query: str) -> DiscoveryHit:
    return DiscoveryHit(
        run_id=run_id,
        key=key,
        doi=doi,
        openalex_id=w.openalex_id,
        title=w.title,
        authors=[n for n in (a.display() for a in w.authors) if n],
        journal=w.journal,
        year=w.year,
        publication_date=w.publication_date.isoformat() if w.publication_date else None,
        status="new",
        queries=[query],
        is_oa=w.is_oa,
        oa_url=w.oa_url,
        landing_url=w.landing_url or w.url,
        abstract=w.abstract,
    )


@dataclass
class _Progress:
    entries: list[dict[str, Any]]
    warnings: list[str]

    def fetched(self, query: str | None = None) -> int:
        return sum(e["fetched"] for e in self.entries if query is None or e["query"] == query)

    def done(self, query: str, batch: int) -> bool:
        return any(
            e["query"] == query and e["batch"] == batch and not e.get("failed")
            for e in self.entries
        )

    def truncated(self, query: str) -> bool:
        return any(e["query"] == query and e.get("truncated") for e in self.entries)


def _fetch_all(
    ctx: ServiceContext,
    run: DiscoveryRun,
    spec: _RunSpec,
    start: date,
    job: JobHandle,
    hits: dict[str, DiscoveryHit],
) -> _Progress:
    """逐 (检索式, 期刊批) 取回；失败的批在进度里带 failed 标记。"""
    oa = ctx.require_openalex()
    limit = ctx.library.config.discovery.max_results_per_query
    # 续跑：失败的批要重取，它们当时留下的警告一并作废
    entries = [e for e in run.progress if isinstance(e, dict) and not e.get("failed")]
    prog = _Progress(entries, [w for w in run.warnings if not w.startswith(_FAIL_PREFIX)])
    allowed = {t.casefold() for t in spec.work_types}
    batches = spec.batches
    total = len(spec.queries) * len(batches)
    for qi, q in enumerate(spec.queries, start=1):
        for bi, batch in enumerate(batches, start=1):
            if prog.done(q, bi):
                continue
            job.check_cancelled()
            before = prog.fetched(q)
            entry: dict[str, Any] = {"query": q, "batch": bi, "fetched": 0, "dropped": 0}
            changed: dict[str, DiscoveryHit] = {}
            if before >= limit:
                entry["truncated"] = True  # 同一检索式前面的批已取满
            else:
                try:
                    for w in oa.iter_works(
                        search=q,
                        source_ids=batch,
                        from_date=start,
                        to_date=None,
                        search_scope=spec.search_scope,
                        work_types=spec.work_types or None,
                        job=job,
                    ):
                        if before + entry["fetched"] >= limit:
                            entry["truncated"] = True
                            break
                        entry["fetched"] += 1
                        doi = normalize_doi(w.doi)
                        key = (
                            f"doi:{doi}"
                            if doi
                            else (f"openalex:{w.openalex_id}" if w.openalex_id else None)
                        )
                        if (
                            key is None
                            or is_missing_title(w.title)
                            or (allowed and w.work_type.casefold() not in allowed)
                        ):
                            entry["dropped"] += 1
                            continue
                        hit = hits.get(key)
                        if hit is None:
                            hit = _to_hit(run.id, w, doi, key, q)
                        elif q not in hit.queries:
                            hit = hit.model_copy(update={"queries": [*hit.queries, q]})
                        hits[key] = changed[key] = hit
                except PaperNestError as e:
                    if e.code != ErrorCode.EXTERNAL_SERVICE:
                        raise
                    entry["failed"] = True
                    prog.warnings.append(f"{_FAIL_PREFIX}检索式「{q}」第 {bi} 批：{e.message}")
            if entry.get("truncated") and not prog.truncated(q):
                prog.warnings.append(
                    f"检索式过宽：「{q}」超过 {limit} 条，已在 {limit} 条处停止这一条"
                )
            prog.entries.append(entry)
            if changed:
                ctx.state.discovery_hits_put(run.id, list(changed.values()))
            ctx.state.discovery_run_update(run.id, progress=prog.entries, warnings=prog.warnings)
            job.progress(
                len(prog.entries),
                total,
                f"检索式 {qi}/{len(spec.queries)} · 期刊批 {bi}/{len(batches)} · "
                f"已取 {prog.fetched()} 条",
            )
    return prog


def _finalize_hits(
    ctx: ServiceContext, run: DiscoveryRun, field: DiscoveryField | None, hits: list[DiscoveryHit]
) -> list[DiscoveryHit]:
    verdicts = classify_hits_status(ctx, hits)
    out: list[DiscoveryHit] = []
    for h, v in zip(hits, verdicts, strict=True):
        first = ctx.state.discovery_first_seen(run.field, h.key)
        update: dict[str, Any] = {
            "status": v.status,
            "wanted_id": v.wanted_id,
            "first_seen_run": first or run.id,
            "category": classify(
                h.title or "",
                h.abstract,
                field.categories if field else [],
                field.classify_on if field else "title",
            ),
        }
        if v.match is not None and v.status in ("in_library", "excluded", "in_inbox"):
            update["matched_citekey"] = v.match.ref
            update["matched_by"] = v.match.by
            update["similarity"] = v.match.similarity
        out.append(h.model_copy(update=update))
    return out


def _count(hits: list[DiscoveryHit], order: list[str]) -> dict[str, Any]:
    counts: dict[str, Any] = {"total": len(hits)}
    for s in ("new", "in_library", "in_inbox", "excluded", "wanted", "dismissed"):
        counts[s] = sum(1 for h in hits if h.status == s)
    cats: dict[str, int] = {}
    for h in hits:
        if h.status == "new":
            c = h.category or UNCLEAR
            cats[c] = cats.get(c, 0) + 1
    rank = {n: i for i, n in enumerate(order)}
    counts["by_category"] = dict(sorted(cats.items(), key=lambda kv: (rank.get(kv[0], 999), kv[0])))
    return counts


def _watermark_note(mode: str, start: date, counts: dict[str, Any]) -> str:
    head = "回溯" if mode == "backfill" else "增量"
    cats = "、".join(f"{k} {v}" for k, v in counts["by_category"].items())
    new = f"新 {counts['new']} 篇" + (f"（{cats}）" if cats else "")
    return f"{head} {start.isoformat()} 起；{new}，已在库 {counts['in_library']} 篇"


def _advance_watermark(
    ctx: ServiceContext, run: DiscoveryRun, spec: _RunSpec, counts: dict[str, Any], note: str
) -> None:
    """水位只增不减；history 追加规格 4.2 的元素（用 watermark_import 整行写入，
    因为 `watermark_put` 追加的是"被替换的旧水位"，与规格的 history 元素结构不同）。"""
    wm = ctx.state.watermark_get(run.field)
    old = _parse_day(wm.last_scanned) if wm else None
    new = max(old, spec.scan_date) if old else spec.scan_date
    history = list(wm.history) if wm else []
    history.append(
        {
            "date": spec.scan_date.isoformat(),
            "journals": [j.name for j in spec.journals if j.source_id],
            "note": note,
            "run_id": run.id,
            "mode": run.mode,
            "from_date": run.from_date,
            "to_date": None,
            "counts": counts,
        }
    )
    ctx.state.watermark_import(run.field, new.isoformat(), history)


def _start_run(
    ctx: ServiceContext, params: DiscoverParams, job: JobHandle
) -> tuple[DiscoveryRun, _RunSpec, DiscoveryField]:
    cfg = _config(ctx)
    field = _find_field(cfg, params.field)
    resumed = _find_resumable(ctx, field.name, job)
    if resumed is not None:
        spec = _RunSpec.model_validate(resumed.params)
        run = ctx.state.discovery_run_update(
            resumed.id, status="running", finished_at=None, job_id=job.job_id
        )
        job.log(f"续跑查新 {run.id}：已完成 {len(run.progress)} 个检索批")
        return run, spec, field
    today = _today()
    mode, start, _w = _window(ctx, field, params, today)
    queries = _pick_queries(field, params.queries)
    journals, _jw = _resolve_journals(ctx, field, cfg, ctx.require_openalex())
    spec = _RunSpec(
        journals=journals,
        queries=queries,
        work_types=list(field.work_types),
        search_scope=field.search_scope,
        advances_watermark=params.queries is None,
        scan_date=today,
        unresolved=[j.name for j in journals if j.source_id is None],
    )
    run = ctx.state.discovery_run_create(
        field.name,
        mode,
        start.isoformat(),
        None,
        spec.model_dump(mode="json"),
        job.job_id,
    )
    warnings = [*_w, *_jw]
    if field.authors:
        warnings.append("领域定义里的 authors 本阶段不实现，已忽略")
    run = ctx.state.discovery_run_update(run.id, warnings=warnings)
    return run, spec, field


def run_discover(ctx: ServiceContext, params: DiscoverParams, job: JobHandle) -> DiscoverResult:
    ctx.require_openalex()
    run, spec, field = _start_run(ctx, params, job)
    start = date.fromisoformat(run.from_date or spec.scan_date.isoformat())
    hits: dict[str, DiscoveryHit] = {h.key: h for h in ctx.state.discovery_hits_list(run.id)}
    status: Literal["succeeded", "failed", "cancelled"] = "failed"
    try:
        prog = _fetch_all(ctx, run, spec, start, job, hits)
        total_units = len(spec.queries) * len(spec.batches)
        failed_units = sum(1 for e in prog.entries if e.get("failed"))
        warnings = list(prog.warnings)
        dropped = sum(e.get("dropped", 0) for e in prog.entries)
        if dropped:
            warnings.append(f"丢弃 {dropped} 条（类型不在白名单、标题缺失或没有任何标识）")
        if total_units and failed_units * 2 > total_units:
            ctx.state.discovery_run_update(run.id, warnings=warnings)
            raise PaperNestError(
                ErrorCode.EXTERNAL_SERVICE,
                f"{failed_units}/{total_units} 个检索批失败，超过一半，查新失败（水位未推进）",
                {"failed": failed_units, "total": total_units},
            )
        final = _finalize_hits(ctx, run, field, list(hits.values()))
        ctx.state.discovery_hits_put(run.id, final)
        order = _category_order(field)
        counts = _count(final, order)
        run = ctx.state.discovery_run_update(run.id, counts=counts, warnings=warnings)
        exported = write_export(ctx, run, final, order, spec.scan_date)
        if spec.advances_watermark:
            _advance_watermark(ctx, run, spec, counts, _watermark_note(run.mode, start, counts))
        status = "succeeded"
        return DiscoverResult(
            run_id=run.id,
            field=run.field,
            mode=run.mode,
            from_date=start,
            counts=counts,
            warnings=warnings,
            xlsx_path=str(exported.xlsx_path),
            summary_path=str(exported.summary_path),
            advanced_watermark=spec.advances_watermark,
        )
    except PaperNestError as e:
        if e.code == ErrorCode.CANCELLED:
            status = "cancelled"
        raise
    finally:
        ctx.state.discovery_run_update(
            run.id, status=status, finished_at=datetime.now().replace(microsecond=0).isoformat()
        )


register(JobKind(name="discover", params_model=DiscoverParams, fn=run_discover, resumable=True))


# ---- 查询 ----

_RUN_END = {"interrupted", "cancelled", "failed"}


def _reconcile(ctx: ServiceContext, run: DiscoveryRun) -> DiscoveryRun:
    """运行还是 running、任务却已中断：把运行状态同步成任务的状态（"随任务"）。"""
    if run.status != "running" or not run.job_id:
        return run
    job = ctx.state.job_get(run.job_id)
    if job is not None and job.status in _RUN_END:
        return ctx.state.discovery_run_update(run.id, status=job.status)
    return run


def list_runs(ctx: ServiceContext, field: str | None = None, limit: int = 20) -> list[DiscoveryRun]:
    return [_reconcile(ctx, r) for r in ctx.state.discovery_run_list(field=field, limit=limit)]


def get_run(ctx: ServiceContext, run_id: str) -> DiscoveryRun:
    run = ctx.state.discovery_run_get(run_id)
    if run is None:
        raise PaperNestError(ErrorCode.NOT_FOUND, f"找不到查新记录：{run_id}", {"id": run_id})
    return _reconcile(ctx, run)


def list_hits(
    ctx: ServiceContext,
    run_id: str,
    *,
    status: list[HitStatus] | None = None,
    category: str | None = None,
) -> list[DiscoveryHit]:
    get_run(ctx, run_id)
    if status:
        bad = [s for s in status if s not in _HIT_STATUS_NAMES]
        if bad:
            raise _bad(f"未知的候选状态：{'、'.join(bad)}", status=bad)
    hits = ctx.state.discovery_hits_list(run_id, category=category)
    return [h for h in hits if not status or h.status in status]


def export_run(ctx: ServiceContext, run_id: str) -> ExportedRun:
    run = get_run(ctx, run_id)
    hits = ctx.state.discovery_hits_list(run_id)
    cfg = _config(ctx)
    try:
        spec = _RunSpec.model_validate(run.params)
        when = spec.scan_date
    except ValueError:
        when = date.fromisoformat(run.started_at[:10])
    return write_export(ctx, run, hits, _category_order(cfg.field(run.field)), when)


# ---- 水位 ----


def watermarks(ctx: ServiceContext) -> list[Watermark]:
    """discovery.yaml 里各领域的水位（没扫过的 last_scanned 为空），再加 state 里
    有、配置里没有的水位行（如迁移来而尚未写进 discovery.yaml 的领域）。"""
    stored = {w.field: w for w in ctx.state.watermark_list()}
    out = [
        stored.pop(f.name, None) or Watermark(field=f.name, last_scanned=None, history=[])
        for f in _config(ctx).fields
    ]
    return out + list(stored.values())


def get_watermark(ctx: ServiceContext, field: str) -> Watermark:
    return ctx.state.watermark_get(field) or Watermark(field=field, last_scanned=None, history=[])


def plan_set_watermark(
    ctx: ServiceContext, field: str, last_scanned: date, note: str
) -> WatermarkPlan:
    known = ctx.state.watermark_get(field) is not None
    if not known:
        _find_field(_config(ctx), field)
    old = get_watermark(ctx, field).last_scanned
    new = last_scanned.isoformat()
    return WatermarkPlan(field=field, old=old, new=new, note=note or "手工校正", changed=old != new)


def apply_set_watermark(
    ctx: ServiceContext, field: str, last_scanned: date, note: str
) -> Watermark:
    plan = plan_set_watermark(ctx, field, last_scanned, note)
    return ctx.state.watermark_put(field, plan.new, plan.note)
