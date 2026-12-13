"""网址入库（规格 10b 第 4、5 节）：`plan_ingest_urls` 抓取并分流，
`apply_ingest_urls` 提交 `ingest_url` 任务。

计划阶段同步执行、不调 LLM：归一网址 → 查库内 url 重复 → 抓取（同主机限速）→ 抽取 → 分流。
抓到的页面字节与抽取结果暂存 `.papernest/cache/web/<plan_id>/`，一小时内有效。任务阶段按用户选择
逐条入库：pdf 与网页快照都走现有的 `prepare_main`/`ingest_commit` 落盘，不另写提交逻辑。
"""

from __future__ import annotations

import hashlib
import re
import shutil
import time
import uuid
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field

from papernest.adapters.base import FetchedPage
from papernest.adapters.web import WebFetchError, validate_web_url
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import sha256_file
from papernest.core.models import normalize_doi, normalize_url
from papernest.core.state import JobRecord
from papernest.prompts import ingest_extract
from papernest.services import attach, web_extract
from papernest.services.acquire_wanted import wanted_from_dois
from papernest.services.context import ServiceContext
from papernest.services.ingest import (
    CountingLLM,
    add_to_inbox,
    build_system_prompt,
    extract_with_cache,
    extraction_cache_key,
    prepare_main,
)
from papernest.services.ingest_commit import (
    Applied,
    MainItem,
    PaperRequest,
    Prepared,
    apply_prepared,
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
from papernest.services.web_extract import WebExtract

if TYPE_CHECKING:
    from papernest.prompts.ingest_extract import IngestExtraction

__all__ = [
    "MAX_URLS",
    "PLAN_TTL",
    "IngestUrlParams",
    "IngestUrlReport",
    "UrlIngestPlan",
    "UrlPlanItem",
    "UrlResultItem",
    "apply_ingest_urls",
    "get_plan",
    "load_web_request",
    "plan_ingest_urls",
    "run_ingest_urls",
    "web_source_line",
]

MAX_URLS = 20
PLAN_TTL = timedelta(hours=1)
TASK_KIND = "ingest_url"
_PLAN_ID_RE = re.compile(r"^[0-9a-f]{12}$")

UrlRoute = Literal["pdf", "webpage", "paper_landing", "too_short", "failed", "invalid", "duplicate"]
_INGESTABLE: frozenset[str] = frozenset({"pdf", "webpage"})


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- 模型 ----


class UrlPlanItem(_Model):
    index: int  # 从 0 起，apply 的 selected 用它
    url: str  # 归一后的网址；非法的保留原文
    final_url: str | None = None  # 重定向后的最终地址（归一后）
    route: UrlRoute
    title: str | None = None
    site_name: str | None = None
    year: int | None = None
    reason: str | None = None  # 中文原因：失败、过短、非法、重复、落地页提示
    fail_reason: str | None = None  # 抓取失败时的机器可读原因（WebFetchError.reason）
    doi: str | None = None  # paper_landing 的 DOI 线索
    in_library: str | None = None  # 已在库里的 citekey（重复网址，或落地页 DOI 已在库）
    selectable: bool = False


class UrlIngestPlan(_Model):
    plan_id: str
    created_at: datetime
    expires_at: datetime
    items: list[UrlPlanItem]
    llm_calls: int  # 预计 P01 调用次数：webpage 与 pdf 各 1
    warnings: list[str] = Field(default_factory=list)


class IngestUrlParams(_Model):
    plan_id: str
    selected: list[int] | None = None  # None = 全部可入库的条目


UrlOutcome = Literal[
    "ingested", "duplicate", "attached", "review", "wanted", "in_library", "skipped", "error"
]


class UrlResultItem(_Model):
    index: int
    url: str
    route: str
    outcome: UrlOutcome
    citekey: str | None = None
    review_id: str | None = None
    review_kind: str | None = None
    message: str = ""
    warnings: list[str] = Field(default_factory=list)


class IngestUrlReport(_Model):
    results: list[UrlResultItem] = Field(default_factory=list)
    llm_calls: int = 0
    warnings: list[str] = Field(default_factory=list)


class _StoredPage(_Model):
    final_url: str
    content_type: str
    charset: str | None
    fetched_at: datetime
    extract: WebExtract
    body_file: str


class _StoredPlan(_Model):
    plan: UrlIngestPlan
    pages: dict[int, _StoredPage] = Field(default_factory=dict)


# ---- 来源行（P01 用户消息、重生成共用） ----


def web_source_line(site: str | None, url: str | None, accessed: date | str | None) -> str:
    """网页快照的来源行，放在 P01 用户消息最开头（规格 10b 第 4 节，文字固定）。"""
    return (
        f"来源：网页快照（{site or '未知网站'}，{url or ''}，访问于 {accessed or ''}）。"
        "这不是期刊论文，请按网页内容写笔记。"
    )


# ---- 暂存 ----


def _cache_root(ctx: ServiceContext) -> Path:
    return ctx.library.state_dir / "cache" / "web"


def _plan_dir(ctx: ServiceContext, plan_id: str) -> Path:
    if not _PLAN_ID_RE.match(plan_id):
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"计划编号不合法：{plan_id!r}", {"plan_id": plan_id}
        )
    return _cache_root(ctx) / plan_id


def _expired(why: str, **details: Any) -> PaperNestError:
    """与 word 的 `plan_expired` 同形（invalid_argument + details.reason=plan_expired）。"""
    return PaperNestError(
        ErrorCode.INVALID_ARGUMENT,
        f"计划已过期（{why}），请重新预览后再执行",
        {**details, "reason": "plan_expired", "why": why},
    )


def _load_plan(ctx: ServiceContext, plan_id: str) -> _StoredPlan:
    path = _plan_dir(ctx, plan_id) / "plan.json"
    if not path.is_file():
        raise _expired("找不到该计划，可能已用过或已清理", plan_id=plan_id)
    return _StoredPlan.model_validate_json(path.read_text(encoding="utf-8"))


def get_plan(
    ctx: ServiceContext, plan_id: str, *, now: Callable[[], datetime] = datetime.now
) -> UrlIngestPlan:
    """取回暂存的计划（MCP 的 apply 预览用）；不存在或过期报 plan_expired。"""
    stored = _load_plan(ctx, plan_id)
    if now() >= stored.plan.expires_at:
        raise _expired("计划超过 1 小时", plan_id=plan_id)
    return stored.plan


def _sweep_stale(ctx: ServiceContext, now: datetime) -> None:
    """清掉超过有效期的计划目录。缓存目录属 .papernest 内部文件，Library.trash 不收，故直接删。"""
    root = _cache_root(ctx)
    if not root.is_dir():
        return
    for d in root.iterdir():
        plan_file = d / "plan.json"
        try:
            stored = _StoredPlan.model_validate_json(plan_file.read_text(encoding="utf-8"))
            stale = stored.plan.expires_at <= now
        except (OSError, ValueError):
            stale = True  # 残缺的目录（写到一半中断）
        if stale and d.is_dir():
            shutil.rmtree(d, ignore_errors=True)


# ---- 计划 ----


def _local_date(dt: datetime) -> date:
    return (dt.astimezone() if dt.tzinfo else dt).date()


def plan_ingest_urls(
    ctx: ServiceContext,
    urls: list[str],
    *,
    now: Callable[[], datetime] = datetime.now,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> UrlIngestPlan:
    """抓取并分流，不调 LLM。整批超过 20 个抛 invalid_argument；单条非法网址只在该条记 `invalid`。

    时钟与 sleep 可注入，测试用假时钟验证同主机间隔。
    """
    cleaned = [u.strip() for u in urls if u and u.strip()]
    if not cleaned:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "没有给出网址")
    if len(cleaned) > MAX_URLS:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"一次最多 {MAX_URLS} 个网址，收到 {len(cleaned)} 个",
            {"max": MAX_URLS, "got": len(cleaned)},
        )
    web_extract.ensure_available()
    fetcher = ctx.require_web()
    cfg = ctx.library.config.web
    started = now()
    _sweep_stale(ctx, started)
    with ctx.library.write_lock():
        ctx.index.sync()  # 库内 url 查重要看到最新的笔记

    plan_id = uuid.uuid4().hex[:12]
    pdir = _plan_dir(ctx, plan_id)
    items: list[UrlPlanItem] = []
    pages: dict[int, _StoredPage] = {}
    warnings: list[str] = []
    seen: dict[str, int] = {}
    last_fetch: dict[str, float] = {}  # 主机 → 上次抓取结束的 monotonic 时刻

    for i, raw in enumerate(cleaned):
        norm = None
        try:
            norm = normalize_url(validate_web_url(raw))
        except PaperNestError:
            norm = None
        if norm is None:
            reason = f"网址不合法（只支持 http/https，且要有主机名）：{raw}"
            items.append(UrlPlanItem(index=i, url=raw, route="invalid", reason=reason))
            warnings.append(f"第 {i + 1} 条{reason}")
            continue
        if norm in seen:
            items.append(
                UrlPlanItem(
                    index=i,
                    url=norm,
                    route="duplicate",
                    reason=f"与第 {seen[norm] + 1} 条网址重复",
                )
            )
            continue
        seen[norm] = i
        hit = ctx.index.find_by_url(norm)
        if hit:
            items.append(
                UrlPlanItem(
                    index=i,
                    url=norm,
                    route="duplicate",
                    in_library=hit[0],
                    reason=f"已在库中：{hit[0]}",
                )
            )
            continue

        host = (urlsplit(norm).hostname or "").lower()
        wait = (
            cfg.per_host_interval_s - (monotonic() - last_fetch[host]) if host in last_fetch else 0
        )
        if wait > 0:
            sleep(wait)
        try:
            page = fetcher.fetch(norm)
        except WebFetchError as e:
            last_fetch[host] = monotonic()
            items.append(
                UrlPlanItem(
                    index=i, url=norm, route="failed", reason=e.message, fail_reason=e.reason
                )
            )
            continue
        last_fetch[host] = monotonic()
        final = normalize_url(page.final_url) or norm
        dup = ctx.index.find_by_url(final) if final != norm else []
        if dup:
            items.append(
                UrlPlanItem(
                    index=i,
                    url=norm,
                    final_url=final,
                    route="duplicate",
                    in_library=dup[0],
                    reason=f"已在库中：{dup[0]}（重定向到 {final}）",
                )
            )
            continue
        try:
            ext = web_extract.extract_web(page)
        except PaperNestError as e:
            if e.code == ErrorCode.NOT_SUPPORTED:
                raise
            items.append(
                UrlPlanItem(
                    index=i,
                    url=norm,
                    final_url=final,
                    route="failed",
                    reason=f"页面解析失败：{e.message}",
                    fail_reason="extract_error",
                )
            )
            continue
        route = web_extract.classify_fetched(page, ext, min_text_chars=cfg.min_text_chars)
        item = UrlPlanItem(
            index=i,
            url=norm,
            final_url=final,
            route=route.kind,
            title=ext.title,
            site_name=ext.site_name,
            year=ext.year,
            reason=route.reason,
        )
        if route.kind in _INGESTABLE:
            item.selectable = True
            pdir.mkdir(parents=True, exist_ok=True)
            body_file = f"{i}.bin"
            ctx.library.atomic_write(pdir / body_file, page.body)
            pages[i] = _StoredPage(
                final_url=final,
                content_type=page.content_type,
                charset=page.charset,
                fetched_at=page.fetched_at,
                extract=ext,
                body_file=body_file,
            )
        elif route.kind == "paper_landing":
            doi = normalize_doi(route.doi_hint) if route.doi_hint else None
            item.doi = doi
            owned = ctx.index.find_by_doi(doi) if doi else []
            # 命中的条目没有主文件（非网页）时不算"已在库"：PDF 到手后自动挂回（10e 第 6.3 节）
            settled = [ck for ck in owned if attach.attachable(ctx, ck) != "attach"]
            if settled:
                item.in_library = settled[0]
                item.reason = f"已在库中：{settled[0]}"
            elif doi:
                item.selectable = True
                item.reason = (
                    "这是论文落地页，不当网页收；选中后加入「想要的文献」，请再去下载页取 PDF"
                )
                if owned:
                    item.reason += f"（库里的 {owned[0]} 只有题录，下好后会自动挂回）"
            else:
                item.reason = "这是论文落地页，但没有可识别的 DOI，无法加入「想要的文献」"
        items.append(item)

    created = now()
    plan = UrlIngestPlan(
        plan_id=plan_id,
        created_at=created,
        expires_at=created + PLAN_TTL,
        items=items,
        llm_calls=sum(1 for it in items if it.route in _INGESTABLE),
        warnings=warnings,
    )
    pdir.mkdir(parents=True, exist_ok=True)
    stored = _StoredPlan(plan=plan, pages=pages)
    ctx.library.atomic_write(pdir / "plan.json", stored.model_dump_json())  # 最后写，作为完成标志
    return plan


# ---- 提交任务 ----


def apply_ingest_urls(
    ctx: ServiceContext,
    plan_id: str,
    selected: list[int] | None = None,
    *,
    runner: JobRunner | None = None,
    now: Callable[[], datetime] = datetime.now,
) -> JobRecord:
    """校验计划（存在、未过期、序号合法）后提交任务 `ingest_url`，返回任务记录。

    有执行器（参数或当前线程的）就后台提交；没有就在当前线程前台跑完（CLI 与测试）。
    """
    stored = _load_plan(ctx, plan_id)
    if now() >= stored.plan.expires_at:
        raise _expired("计划超过 1 小时", plan_id=plan_id)
    valid = {it.index for it in stored.plan.items}
    if selected is not None:
        bad = sorted(set(selected) - valid)
        if bad:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                f"计划里没有这些序号：{bad}",
                {"plan_id": plan_id, "bad": bad},
            )
    params = IngestUrlParams(plan_id=plan_id, selected=selected).model_dump(mode="json")
    active = runner or current_runner()
    if active is not None:
        job_id = active.submit(TASK_KIND, params)
        record = active.state.job_get(job_id)
        assert record is not None
        return record
    return run_foreground(ctx, TASK_KIND, params, console=False)


# ---- 单条入库 ----


def _web_resolved(ex: IngestExtraction, ext: WebExtract) -> Resolved:
    """抽取结果为准，空的项才用 P01 的值；doi 一律为空（规格 10b 第 4 节）。"""
    return Resolved(
        title=ext.title or ex.title or "unknown",
        authors=list(ext.authors or ex.authors),
        year=ext.year or clean_year(ex.year),
        journal=ext.site_name or ex.journal,
        doi=None,
        source="llm",
        doi_status="none",
        warnings=list(ex.warnings),
    )


def _extract_ref(sha: str, model: str) -> dict[str, Any]:
    return {
        "sha256": extraction_cache_key(sha),
        "prompt_version": ingest_extract.PROMPT_VERSION,
        "model": model,
    }


def prepare_webpage(
    ctx: ServiceContext, item: MainItem, ext: WebExtract, *, system: str, job_id: str | None
) -> Prepared:
    """网页快照的 P01：文字取抽取正文，用户消息开头加来源行；不核实 Crossref。"""
    cfg = ctx.library.config
    prefix = web_source_line(ext.site_name, item.url, item.accessed)
    ex = extract_with_cache(
        ctx,
        item.sha256,
        ext.text,
        system,
        [s.id for s in cfg.note.sections],
        job_id,
        name=item.name,
        prefix=prefix,
    )
    return Prepared(
        item=item,
        kind="ready",
        text=ext.text,
        extraction=ex,
        resolved=_web_resolved(ex, ext),
        extract_ref=_extract_ref(item.sha256, cfg.llm.model_summarize),
    )


def load_web_request(
    ctx: ServiceContext, payload: dict[str, Any], job_id: str | None
) -> PaperRequest:
    """审核裁决用：从 payload 与 inbox 里的 HTML 快照还原 `PaperRequest`。"""
    src = payload["source"]
    web = src["web"]
    path = Path(src["path"])
    if not path.is_file():
        raise PaperNestError(ErrorCode.SOURCE_MISSING, f"源文件不存在：{path}", {"path": str(path)})
    page = FetchedPage(
        final_url=web["url"],
        status=200,
        content_type="text/html",
        charset=None,
        body=path.read_bytes(),
        fetched_at=datetime.now(),
    )
    ext = web_extract.extract_web(page)
    accessed = date.fromisoformat(web["accessed"]) if web.get("accessed") else None
    item = MainItem(
        path, src["sha256"], src["original_name"], [], url=web["url"], accessed=accessed,
        kind="webpage",
    )  # fmt: skip
    ref = payload.get("extract_ref")
    if ref is None:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "该条目没有抽取记录，无法入库")
    cfg = ctx.library.config
    section_ids = [s.id for s in cfg.note.sections]
    schema = ingest_extract.schema_for(section_ids)
    cached = ctx.state.extract_cache_get(ref["sha256"], ref["prompt_version"], ref["model"])
    extraction: IngestExtraction | None = None
    if cached is not None:
        try:
            extraction = schema.model_validate(cached)
        except ValueError:
            extraction = None
    if extraction is None:  # 缓存被清过：重新抽取一次
        extraction = extract_with_cache(
            ctx,
            item.sha256,
            ext.text,
            build_system_prompt(ctx),
            section_ids,
            job_id,
            prefix=web_source_line(ext.site_name, item.url, accessed),
        )
    raw = payload.get("resolved")
    resolved = Resolved.model_validate(raw) if raw is not None else _web_resolved(extraction, ext)
    return PaperRequest(
        item=item,
        extraction=extraction,
        resolved=resolved,
        text=ext.text,
        job_id=job_id,
        extract_ref=ref,
    )


def _pdf_name(url: str) -> str:
    last = unquote(urlsplit(url).path.rsplit("/", 1)[-1]).strip()
    stem = last[:-4] if last.lower().endswith(".pdf") else last
    return f"{stem or 'download'}.pdf"


def _result(it: UrlPlanItem, outcome: UrlOutcome, message: str = "", **kw: Any) -> UrlResultItem:
    return UrlResultItem(
        index=it.index, url=it.url, route=it.route, outcome=outcome, message=message, **kw
    )


def _from_applied(it: UrlPlanItem, a: Applied) -> UrlResultItem:
    if a.outcome == "ingested":
        return _result(it, "ingested", citekey=a.citekey, warnings=a.warnings)
    if a.outcome == "attached":
        return _result(
            it,
            "attached",
            f"已挂到 {a.citekey}",
            citekey=a.citekey,
            review_id=a.review_id,
            review_kind=a.review_kind,
            warnings=a.warnings,
        )
    if a.outcome == "duplicate":
        return _result(
            it,
            "duplicate",
            f"已在库中：{a.match}（{a.layer}）",
            citekey=a.match,
            warnings=a.warnings,
        )
    if a.outcome == "review":
        return _result(
            it,
            "review",
            "进入审核队列，请到审核页处理",
            review_id=a.review_id,
            review_kind=a.review_kind,
        )
    return _result(it, "error", a.error_message or "入库失败")


def _ingest_one(
    ctx: ServiceContext,
    it: UrlPlanItem,
    page: _StoredPage,
    body: bytes,
    *,
    system: str,
    job_id: str,
) -> UrlResultItem:
    cfg = ctx.library.config
    url = page.final_url
    try:
        if it.route == "pdf":
            path = add_to_inbox(ctx, _pdf_name(url), body)
            main = MainItem(path, sha256_file(path), path.name, [], url=url)
            prep = prepare_main(
                ctx,
                main,
                system=system,
                job_id=job_id,
                skip_non_journal=cfg.ingest.skip_non_journal,
            )
        else:
            sha = hashlib.sha256(body).hexdigest()
            path = add_to_inbox(ctx, f"{sha[:12]}.html", body, subdir="web")
            main = MainItem(
                path,
                sha256_file(path),
                path.name,
                [],
                url=url,
                accessed=_local_date(page.fetched_at),
                kind="webpage",
            )
            prep = prepare_webpage(ctx, main, page.extract, system=system, job_id=job_id)
    except PaperNestError as e:
        if e.code in CREDENTIAL_CODES:
            raise
        return _result(it, "error", e.message)
    except Exception as e:  # noqa: BLE001 - 一条出错不中断整批
        return _result(it, "error", f"{type(e).__name__}: {e}")
    return _from_applied(it, apply_prepared(ctx, prep, job_id))


def run_ingest_urls(
    ctx: ServiceContext, params: IngestUrlParams, job: JobHandle
) -> IngestUrlReport:
    stored = _load_plan(ctx, params.plan_id)
    pdir = _plan_dir(ctx, params.plan_id)
    wanted_sel = (
        set(params.selected)
        if params.selected is not None
        else {it.index for it in stored.plan.items if it.selectable}
    )
    chosen = [it for it in stored.plan.items if it.index in wanted_sel]
    report = IngestUrlReport()
    real_llm = ctx.llm
    counting: CountingLLM | None = None
    ingestable = [it for it in chosen if it.selectable and it.route in _INGESTABLE]
    system = ""
    if ingestable:
        real_llm = ctx.require_llm()  # 没有密钥：在抓取到的任何东西落盘之前就失败
        system = build_system_prompt(ctx)
        counting = CountingLLM(real_llm)
        ctx.llm = counting
    job_id = job.job_id or "foreground"
    total = len(chosen)
    job.progress(0, total, "")
    try:
        for n, it in enumerate(chosen, start=1):
            job.check_cancelled()
            report.results.append(_run_item(ctx, it, stored, pdir, system, job_id, job))
            job.progress(n, total, it.url)
    finally:
        ctx.llm = real_llm
    if counting is not None:
        report.llm_calls = counting.calls
    shutil.rmtree(pdir, ignore_errors=True)  # 页面已移入 inbox 或库，暂存用完
    return report


def _run_item(
    ctx: ServiceContext,
    it: UrlPlanItem,
    stored: _StoredPlan,
    pdir: Path,
    system: str,
    job_id: str,
    job: JobHandle,
) -> UrlResultItem:
    if it.route in _INGESTABLE:
        page = stored.pages.get(it.index)
        if page is None or not (pdir / page.body_file).is_file():
            return _result(it, "error", "暂存的页面已丢失，请重新预览")
        body = (pdir / page.body_file).read_bytes()
        res = _ingest_one(ctx, it, page, body, system=system, job_id=job_id)
        job.log(scrub_text(f"[{it.url}] {res.outcome} {res.citekey or res.message}"))
        return res
    if it.route == "paper_landing":
        if it.in_library:
            return _result(it, "in_library", f"已在库中：{it.in_library}", citekey=it.in_library)
        if not it.doi:
            return _result(it, "skipped", it.reason or "没有 DOI，无法加入想要的文献")
        added = wanted_from_dois(ctx, [it.doi])
        if added.added:
            return _result(it, "wanted", f"已加入「想要的文献」：{it.doi}", warnings=added.warnings)
        why = added.skipped[0].detail if added.skipped else "未能加入"
        return _result(it, "skipped", f"没有加入想要的文献：{why}", warnings=added.warnings)
    return _result(it, "skipped", it.reason or f"该条目（{it.route}）不能入库")


register(JobKind(name=TASK_KIND, params_model=IngestUrlParams, fn=run_ingest_urls, resumable=False))
