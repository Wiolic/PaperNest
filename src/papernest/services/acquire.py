"""待下载清单与下载（规格 08 第 5、6 节）。

清单部分在 `acquire_wanted`，辅助件在 `acquire_support`，这里再导出，并实现下载：
路线选择（OA → 机构 → 手动）、校验、闸门与整批暂停、审计、任务 `acquire`。
机构路线只经 `ctx.browser`（BrowserSession 协议），本模块不碰 playwright。
"""

from __future__ import annotations

import hashlib
import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from papernest.adapters import secrets
from papernest.adapters.base import BrowserFetch, OaLocation, OaResult
from papernest.adapters.browser import find_edge, playwright_installed
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import AcquireOutcome, WantedItem
from papernest.services.acquire_extension import extension_dir
from papernest.services.acquire_support import (
    GATED_ROUTES,
    AcquireRuntime,
    build_filename,
    default_watch_dir,
    ingest_sources_for,
    safe_url,
    scrub_urls,
    validate_pdf,
)
from papernest.services.acquire_wanted import (
    ReconcileResult,
    WantedAddResult,
    WantedSkip,
    _revive,
    dismiss,
    dismiss_hits,
    list_wanted,
    reconcile_wanted,
    reset,
    wanted_from_dois,
    wanted_from_hits,
)
from papernest.services.autologin import AutologinSummary, autologin_summary
from papernest.services.context import ServiceContext
from papernest.services.ingest import add_to_inbox
from papernest.services.jobs import JobHandle, JobKind, register

__all__ = [
    "AcquireItemResult",
    "AcquirePaused",
    "AcquireParams",
    "AcquirePlan",
    "AcquirePlanItem",
    "AcquireResult",
    "AcquireRuntime",
    "AcquireStatus",
    "LogoutPlan",
    "LogoutResult",
    "ReconcileResult",
    "WantedAddResult",
    "WantedSkip",
    "acquire_status",
    "apply_logout",
    "dismiss",
    "dismiss_hits",
    "list_wanted",
    "open_login",
    "plan_acquire",
    "plan_logout",
    "reconcile_wanted",
    "reset",
    "run_acquire",
    "wanted_from_dois",
    "wanted_from_hits",
]

_log = logging.getLogger(__name__)
Route = Literal["oa", "institutional"]
FETCH_TIMEOUT_S = 60.0
_TOO_LARGE_PREFIX = "文件超过大小上限"  # adapters.http.get_bytes 的报错开头
_DOI_HOSTS = frozenset({"doi.org", "dx.doi.org"})
MAX_OA_CANDIDATES = 4
MANUAL_REASON = "无开放获取：运行 `acquire assist` 在你的浏览器里下载"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AcquireParams(_Model):
    wanted_ids: list[str] = Field(
        default_factory=list
    )  # 空 = 全部 wanted，按创建时间取前 batch_limit 个
    routes: list[Route] = Field(default_factory=lambda: ["oa", "institutional"])
    ingest_after: bool = True


class AcquirePlanItem(_Model):
    wanted_id: str
    doi: str | None
    title: str
    route: Route | Literal["manual", "skip"]
    reason: str
    oa_url: str | None = None  # 第一个候选地址
    landing_url: str | None = None
    oa_candidates: int = 0  # 候选 PDF 地址个数（最多 MAX_OA_CANDIDATES）


class AcquirePlan(_Model):
    items: list[AcquirePlanItem]
    institutional_today: int
    daily_limit: int
    estimated_minutes: float
    warnings: list[str] = Field(default_factory=list)


class AcquirePaused(_Model):
    reason: Literal["challenge", "login_required", "login_failed", "consecutive_failures"]
    at_wanted_id: str
    hint: str


class AcquireItemResult(_Model):
    wanted_id: str
    doi: str | None
    title: str
    route: Route | Literal["manual", "skip"]
    status: Literal["downloaded", "failed", "remaining", "manual", "skipped"]
    outcome: str | None = None
    detail: str = ""
    inbox_path: str | None = None  # 相对库根，正斜杠
    link: str | None = None  # 手动下载时给的链接


class AcquireResult(_Model):
    items: list[AcquireItemResult]
    downloaded: int = 0
    failed: int = 0
    remaining: int = 0  # 仍留在清单里的（暂停、额度、主机限额、被占用）
    manual: int = 0
    paused: AcquirePaused | None = None
    notes: list[str] = Field(default_factory=list)
    institutional_today: int = 0
    daily_limit: int = 0
    subdir: str | None = None
    new_files: list[str] = Field(default_factory=list)
    # 入库任务由入口层提交（服务层没有执行器）：ingest_ready 为真时用 ingest_sources 起入库任务
    ingest_ready: bool = False
    ingest_sources: list[str] = Field(default_factory=list)
    ingest_job_id: str | None = None
    ingest_hint: str | None = None


class AcquireStatus(_Model):
    institutional_enabled: bool
    browser_attached: bool
    browser_available: bool
    contact_email_set: bool
    today_institutional: int
    daily_limit: int
    batch_limit: int
    min_interval_seconds: int
    today_oa: int
    watch_dir: str = ""  # 协助下载监视的目录（已解析）
    watch_dir_exists: bool = False
    last_institutional_at: str | None
    wanted_counts: dict[str, int]
    playwright_installed: bool = False
    edge_path: str | None = None
    extension_paired: bool = False  # 凭据库里有扩展配对令牌（令牌本身从不外露）
    extension_port: int = 47615
    extension_dir: str | None = None  # 扩展目录（安装包内或源码仓库里）；找不到为 None
    autologin: AutologinSummary | None = None  # 自动登录摘要（规格 08c 第 6 节）；不含账号密码
    hints: list[str] = Field(default_factory=list)


class LogoutPlan(_Model):
    path: str
    exists: bool
    files: int
    message: str


class LogoutResult(_Model):
    path: str
    removed_files: int
    message: str


@dataclass
class _Routed:
    wanted: WantedItem
    item: AcquirePlanItem
    final_fail: bool = False  # manual 且应记为 failed/no_route
    candidates: list[str] = field(default_factory=list)  # OA 路线按序尝试的 PDF 地址


def _day_start(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _institutional_ok(ctx: ServiceContext, routes: list[Route]) -> bool:
    return (
        "institutional" in routes
        and ctx.library.config.acquire.institutional
        and ctx.browser is not None
        and ctx.browser.is_available()
    )


def _host_of(url: str | None) -> str | None:
    host = urlsplit(url).hostname if url else None
    return None if not host or host in _DOI_HOSTS else host


# ---- 路线选择（6.2） ----

_SKIP_REASON = {
    "ingested": "已在库",
    "downloaded": "文件已在 inbox，等待入库",
    "dismissed": "已标为不要",
    "downloading": "被另一个任务占用",
}


def _select(ctx: ServiceContext, params: AcquireParams) -> list[WantedItem]:
    if params.wanted_ids:
        ids = list(dict.fromkeys(params.wanted_ids))
        rows = [ctx.state.wanted_get(i) for i in ids]
        missing = [i for i, r in zip(ids, rows, strict=True) if r is None]
        if missing:
            raise PaperNestError(
                ErrorCode.NOT_FOUND, f"找不到待下载条目：{'、'.join(missing)}", {"ids": missing}
            )
        return [r for r in rows if r is not None]
    limit = ctx.library.config.acquire.batch_limit
    return ctx.state.wanted_list(["wanted"])[:limit]


def _maker(w: WantedItem) -> Callable[..., _Routed]:
    def mk(
        route: Any, reason: str, cands: list[str] | None = None, landing: str | None = None
    ) -> _Routed:
        cands = cands or []
        return _Routed(
            w,
            AcquirePlanItem(
                wanted_id=w.id,
                doi=w.doi,
                title=w.title or "",
                route=route,
                reason=reason,
                oa_url=cands[0] if cands else None,
                landing_url=landing,
                oa_candidates=len(cands),
            ),
            candidates=cands,
        )

    return mk


def _oa_candidates(res: OaResult | None, openalex_url: str | None) -> list[str]:
    """规格 13.1：各 location 的 pdf_url（仓储在前）→ best 的 pdf_url → 查新时 OpenAlex 的地址。"""
    urls: list[str] = []
    if res is not None:
        urls += [loc.pdf_url for loc in res.locations if loc.pdf_url]
        if res.pdf_url:
            urls.append(res.pdf_url)
    if openalex_url:
        urls.append(openalex_url)
    return list(dict.fromkeys(urls))[:MAX_OA_CANDIDATES]


def _route_all(ctx: ServiceContext, params: AcquireParams) -> tuple[list[_Routed], list[str]]:
    reconcile_wanted(ctx)
    warnings: list[str] = []
    inst_ok = _institutional_ok(ctx, params.routes)
    email_warned = False
    out: list[_Routed] = []
    for w in _select(ctx, params):
        mk = _maker(w)

        if w.status not in ("wanted", "failed"):
            out.append(mk("skip", _SKIP_REASON.get(w.status, w.status)))
            continue
        if not w.doi:
            out.append(mk("manual", "没有 DOI，无法自动下载", landing=w.landing_url))
            out[-1].final_fail = "institutional" in params.routes
            continue
        landing = w.landing_url
        cands: list[str] = []
        reason = ""
        if "oa" in params.routes:
            res = None
            if ctx.unpaywall is None:
                if not any("未联网" in x for x in warnings):
                    warnings.append("未联网，跳过开放获取查询")
            else:
                try:
                    res = ctx.unpaywall.lookup(w.doi)
                except PaperNestError as e:
                    if e.code == ErrorCode.CANCELLED:
                        raise
                    if e.code == ErrorCode.CREDENTIALS_MISSING:
                        if not email_warned:
                            warnings.append("填写联系邮箱后才能查开放获取")
                            email_warned = True
                    else:
                        warnings.append(f"Unpaywall 查询失败（{w.doi}）：{e.message}")
            if res is not None:
                landing = res.landing_url or landing
            cands = _oa_candidates(res, w.oa_url)
            if cands:
                first = None
                if res is not None:
                    first = next((x for x in res.locations if x.pdf_url == cands[0]), None)
                    if first is None and cands[0] == res.pdf_url:
                        first = OaLocation(pdf_url=res.pdf_url, host_type=res.host_type)
                if first is not None:
                    reason = f"Unpaywall: {first.host_type or 'OA'} OA"
                else:
                    reason = "查新时 OpenAlex 给出的开放获取地址"
        if cands:
            out.append(mk("oa", reason, cands=cands, landing=landing))
        elif inst_ok:
            out.append(mk("institutional", "无开放获取，走机构订阅", landing=landing))
        else:
            out.append(mk("manual", MANUAL_REASON, landing=landing or f"https://doi.org/{w.doi}"))
            out[-1].final_fail = "institutional" in params.routes
    return out, warnings


def plan_acquire(
    ctx: ServiceContext, params: AcquireParams, *, runtime: AcquireRuntime | None = None
) -> AcquirePlan:
    rt = runtime or AcquireRuntime()
    cfg = ctx.library.config.acquire
    routed, warnings = _route_all(ctx, params)
    today = ctx.state.acquire_count(GATED_ROUTES, _day_start(rt.now()))
    inst = sum(1 for r in routed if r.item.route == "institutional")
    oa = sum(1 for r in routed if r.item.route == "oa")
    if inst and today + inst > cfg.daily_limit:
        warnings.append(f"今日机构额度剩 {max(0, cfg.daily_limit - today)} 篇，超出的会留在清单里")
    if inst > cfg.batch_limit:
        warnings.append(f"机构路线 {inst} 篇超过单批上限 {cfg.batch_limit}，超出的会留在清单里")
    minutes = inst * (cfg.min_interval_seconds + cfg.jitter_seconds / 2) / 60 + oa * 0.1
    return AcquirePlan(
        items=[r.item for r in routed],
        institutional_today=today,
        daily_limit=cfg.daily_limit,
        estimated_minutes=round(minutes, 1),
        warnings=warnings,
    )


def acquire_status(ctx: ServiceContext, *, runtime: AcquireRuntime | None = None) -> AcquireStatus:
    rt = runtime or AcquireRuntime()
    cfg = ctx.library.config.acquire
    start = _day_start(rt.now())
    avail = ctx.browser is not None and ctx.browser.is_available()
    last = ctx.state.acquire_last_at(GATED_ROUTES)
    counts: dict[str, int] = {}
    for w in ctx.state.wanted_list():
        counts[w.status] = counts.get(w.status, 0) + 1
    has_pw = playwright_installed()
    edge = find_edge()
    watch = default_watch_dir(ctx)
    ext_dir = extension_dir()
    hints: list[str] = []
    if not ctx.library.config.network.contact_email:
        hints.append("填写联系邮箱后才能查开放获取")
    # 没开机构下载的人不需要这两条提示；字段里照样报告
    if cfg.institutional and not has_pw:
        hints.append("未安装 playwright：运行 uv sync --extra acquire（不需要下载浏览器内核）")
    if cfg.institutional and edge is None:
        hints.append("未找到系统自带的 Edge：机构下载需要先安装 Microsoft Edge")
    if cfg.institutional and not avail and has_pw and edge is not None:
        hints.append("机构下载不可用：浏览器会话未装配（需要联网模式）")
    return AcquireStatus(
        institutional_enabled=cfg.institutional,
        browser_attached=ctx.browser is not None,
        browser_available=avail,
        contact_email_set=bool(ctx.library.config.network.contact_email),
        today_institutional=ctx.state.acquire_count(GATED_ROUTES, start),
        daily_limit=cfg.daily_limit,
        batch_limit=cfg.batch_limit,
        min_interval_seconds=cfg.min_interval_seconds,
        today_oa=ctx.state.acquire_count("oa", start),
        watch_dir=str(watch),
        watch_dir_exists=watch.is_dir(),
        last_institutional_at=last.isoformat() if last else None,
        wanted_counts=counts,
        playwright_installed=has_pw,
        edge_path=str(edge) if edge is not None else None,
        extension_paired=secrets.get_extension_token() is not None,
        extension_port=cfg.extension_port,
        extension_dir=str(ext_dir) if ext_dir is not None else None,
        autologin=autologin_summary(),
        hints=hints,
    )


def open_login(ctx: ServiceContext, url: str | None = None) -> None:
    """打开登录窗口（规格 7.2）；立即返回，用户在窗口里自己登录。"""
    browser = ctx.require_browser()
    if not browser.is_available():
        if not playwright_installed():
            msg = "机构下载需要 `uv sync --extra acquire`；不需要下载浏览器内核，使用系统自带 Edge"
        elif find_edge() is None:
            msg = "未找到系统自带的 Edge（Microsoft Edge）：机构下载需要先安装 Edge"
        else:
            msg = "浏览器会话当前不可用"
        raise PaperNestError(ErrorCode.NOT_SUPPORTED, msg, {"adapter": "浏览器会话"})
    browser.open_login(url or ctx.library.config.acquire.login_url or None)


def plan_logout(ctx: ServiceContext) -> LogoutPlan:
    """预览清除登录会话：只数文件，不动任何东西。"""
    path = ctx.library.browser_dir
    files = sum(1 for f in path.rglob("*") if f.is_file()) if path.is_dir() else 0
    return LogoutPlan(
        path=str(path),
        exists=path.is_dir(),
        files=files,
        message="将清除浏览器登录会话（直接删除，不进回收区）",
    )


def apply_logout(ctx: ServiceContext) -> LogoutResult:
    """先关浏览器，再直接删除会话目录（含 cookie，所以不走回收区）。"""
    if ctx.browser is not None:
        ctx.browser.close()
    removed = ctx.library.remove_browser_session()
    return LogoutResult(
        path=str(ctx.library.browser_dir),
        removed_files=removed,
        message=f"已清除浏览器登录会话（{removed} 个文件）",
    )


# ---- 执行（6.3） ----


@dataclass
class _Fetched:
    outcome: AcquireOutcome
    data: bytes | None = None
    detail: str = ""
    note: str | None = None


@dataclass
class _Batch:
    paused: AcquirePaused | None = None
    inst_done: int = 0
    consecutive_fail: int = 0
    inst_stop: bool = False
    notes: list[str] = field(default_factory=list)


def _attempt_oa_url(
    ctx: ServiceContext, r: _Routed, url: str, rt: AcquireRuntime, job: JobHandle, job_id: str
) -> _Fetched:
    """下载并校验一个候选地址，写一条 acquire_log。"""
    cfg = ctx.library.config.acquire
    max_bytes = cfg.max_pdf_mb * 1024 * 1024
    if ctx.http is None:
        raise PaperNestError(ErrorCode.NOT_SUPPORTED, "当前运行方式没有装配 HTTP 客户端")
    where = safe_url(url)
    host = urlsplit(url).hostname or ""
    t0 = rt.now()
    status: int | None = None
    data: bytes | None = None
    note: str | None = None
    outcome: AcquireOutcome
    try:
        res = ctx.http.get_bytes(url, max_bytes=max_bytes)
        status = res.status
        data = res.data if isinstance(res.data, bytes) else None
        outcome = "ok" if data is not None else "not_found"
    except PaperNestError as e:
        if e.code == ErrorCode.CANCELLED:
            raise
        st = e.details.get("status")
        status = st if isinstance(st, int) else None
        if e.message.startswith(_TOO_LARGE_PREFIX):
            outcome = "too_large"
        elif status in (401, 403):
            outcome = "no_access"
        else:
            outcome = "network"
        note = scrub_urls(e.message)
    size = len(data) if data is not None else None
    if outcome == "ok" and data is not None:
        v = validate_pdf(ctx, data, doi=r.wanted.doi, title=r.wanted.title, max_bytes=max_bytes)
        outcome, note = v.outcome, v.note
        if v.outcome != "ok":
            data = None
    ctx.state.acquire_log_add(
        route="oa",
        method="direct",
        outcome=outcome,
        job_id=job_id,
        wanted_id=r.wanted.id,
        host=host,
        http_status=status,
        bytes=size,
        detail=f"{where}" + (f"；{note}" if note else ""),
        at=t0,
    )
    job.log(f"开放获取 {where}：{outcome}" + (f"（{note}）" if note else ""))
    return _Fetched(outcome, data, note or "", note)


def _attempt_oa(
    ctx: ServiceContext, r: _Routed, rt: AcquireRuntime, job: JobHandle, job_id: str
) -> _Fetched:
    """规格 13.1：按序试候选地址，第一个校验通过的即成功；全败则返回最后一次的结果。"""
    urls = r.candidates or ([r.item.oa_url] if r.item.oa_url else [])
    last = _Fetched("not_found")
    for n, url in enumerate(urls[:MAX_OA_CANDIDATES], start=1):
        if n > 1:
            job.check_cancelled()
        last = _attempt_oa_url(ctx, r, url, rt, job, job_id)
        if last.outcome == "ok":
            return last
    return last


def _wait_interval(ctx: ServiceContext, rt: AcquireRuntime, job: JobHandle) -> None:
    """距上一次机构请求至少 min_interval + 随机抖动；1 秒一段，每段检查取消。"""
    last = ctx.state.acquire_last_at(GATED_ROUTES)
    if last is None:
        return
    cfg = ctx.library.config.acquire
    target = last + timedelta(seconds=cfg.min_interval_seconds + cfg.jitter_seconds * rt.random())
    announced = False
    while True:
        remaining = (target - rt.now()).total_seconds()
        if remaining <= 0:
            return
        job.check_cancelled()
        if not announced:
            job.log(f"为降低风控，等待约 {remaining:.0f} 秒后再请求出版商")
            announced = True
        rt.sleep(min(1.0, remaining))


def _gate(
    ctx: ServiceContext, rt: AcquireRuntime, job: JobHandle, batch: _Batch, host: str | None
) -> Literal["go", "stop", "defer"]:
    cfg = ctx.library.config.acquire
    now = rt.now()
    used = ctx.state.acquire_count(GATED_ROUTES, _day_start(now))
    if used >= cfg.daily_limit:
        batch.notes.append(f"今日额度已用完（{used}/{cfg.daily_limit}），剩余篇目留在清单")
        return "stop"
    if batch.inst_done >= cfg.batch_limit:
        batch.notes.append(f"本批机构请求已达上限 {cfg.batch_limit}，剩余篇目留在清单")
        return "stop"
    if host and (
        ctx.state.acquire_count(GATED_ROUTES, now - timedelta(minutes=60), host)
        >= cfg.per_host_hourly_limit
    ):
        return "defer"
    _wait_interval(ctx, rt, job)
    return "go"


_PAUSE_HINT = {
    "challenge": "出版商要求人机验证未完成，请在浏览器窗口处理后再运行",
    "login_required": "登录已失效，请在浏览器窗口重新登录后再运行",
    "consecutive_failures": "连续 3 篇机构下载失败，请检查登录状态与网络后再运行",
}


def _attempt_inst(
    ctx: ServiceContext,
    r: _Routed,
    rt: AcquireRuntime,
    job: JobHandle,
    job_id: str,
    batch: _Batch,
) -> _Fetched:
    cfg = ctx.library.config.acquire
    max_bytes = cfg.max_pdf_mb * 1024 * 1024
    browser = ctx.require_browser()
    doi = r.wanted.doi or ""
    t0 = rt.now()
    try:
        fetch = browser.fetch_pdf(
            doi,
            max_bytes=max_bytes,
            timeout_s=FETCH_TIMEOUT_S,
            challenge_wait_s=cfg.challenge_wait_minutes * 60.0,
            job=job,
        )
    except PaperNestError as e:
        if e.code == ErrorCode.CANCELLED:
            raise
        fetch = BrowserFetch(
            outcome="network", host="", final_url="", steps=[scrub_urls(e.message)]
        )
    batch.inst_done += 1
    for step in fetch.steps:
        job.log(scrub_urls(step))
    outcome: AcquireOutcome = fetch.outcome
    data = fetch.data
    note: str | None = None
    if outcome == "ok":
        if data is None:
            outcome = "no_pdf_link"
        else:
            v = validate_pdf(ctx, data, doi=r.wanted.doi, title=r.wanted.title, max_bytes=max_bytes)
            outcome, note = v.outcome, v.note
            if v.outcome != "ok":
                data = None
    else:
        data = None
    where = safe_url(fetch.final_url) if fetch.final_url else ""
    ctx.state.acquire_log_add(
        route="institutional",
        method=fetch.method or "direct",
        outcome=outcome,
        job_id=job_id,
        wanted_id=r.wanted.id,
        host=fetch.host or None,
        http_status=fetch.http_status,
        bytes=len(fetch.data) if fetch.data is not None else None,
        detail="；".join(p for p in (where, note) if p) or None,
        at=t0,
    )
    job.log(f"机构下载 {where or fetch.host}：{outcome}" + (f"（{note}）" if note else ""))
    return _Fetched(outcome, data, note or "", note)


def _pause(batch: _Batch, reason: Any, wanted_id: str) -> None:
    if batch.paused is None:
        batch.paused = AcquirePaused(
            reason=reason, at_wanted_id=wanted_id, hint=_PAUSE_HINT[reason]
        )


def _check_rate_limited(
    ctx: ServiceContext, params: AcquireParams, routed: list[_Routed], rt: AcquireRuntime
) -> None:
    """显式指定了篇目、全部走机构路线、而今日额度开始前就已用完：整次请求被拒。"""
    if not params.wanted_ids or not routed:
        return
    if not all(r.item.route == "institutional" for r in routed):
        return
    limit = ctx.library.config.acquire.daily_limit
    used = ctx.state.acquire_count(GATED_ROUTES, _day_start(rt.now()))
    if used >= limit:
        raise PaperNestError(
            ErrorCode.RATE_LIMITED,
            f"今日机构下载额度已用完（{used}/{limit}），请明天再试",
            {"used": used, "limit": limit},
        )


def run_acquire(
    ctx: ServiceContext,
    params: AcquireParams,
    job: JobHandle,
    *,
    runtime: AcquireRuntime | None = None,
) -> AcquireResult:
    rt = runtime or AcquireRuntime()
    cfg = ctx.library.config.acquire
    job_id = job.job_id or "foreground"
    routed, _warn = _route_all(ctx, params)
    _check_rate_limited(ctx, params, routed, rt)
    subdir = f"acquired-{rt.now().strftime('%Y%m%d')}"
    inst_ok = _institutional_ok(ctx, params.routes)
    results: dict[str, AcquireItemResult] = {}
    batch = _Batch()

    def res(
        r: _Routed, status: Any, outcome: str | None = None, detail: str = "", **kw: Any
    ) -> None:
        results[r.wanted.id] = AcquireItemResult(
            wanted_id=r.wanted.id,
            doi=r.wanted.doi,
            title=r.wanted.title or "",
            route=r.item.route,
            status=status,
            outcome=outcome,
            detail=detail,
            **kw,
        )

    todo: list[_Routed] = []
    for r in routed:
        if r.item.route == "skip":
            res(r, "skipped", detail=r.item.reason)
        elif r.item.route == "manual":
            link = r.item.landing_url
            if r.final_fail:
                ctx.state.wanted_update(
                    r.wanted.id, status="failed", failure_reason="no_route",
                    detail=f"{r.item.reason}；请手动下载：{link}" if link else r.item.reason,
                )  # fmt: skip
            res(r, "manual", "no_route" if r.final_fail else None, r.item.reason, link=link)
        else:
            todo.append(r)
    for r in todo:
        if r.wanted.status == "failed":
            _revive(ctx, r.wanted)
    claimed = set(ctx.state.wanted_claim([r.wanted.id for r in todo], job_id))
    for r in todo:
        if r.wanted.id not in claimed:
            res(r, "skipped", detail="被另一个任务占用")
    queue = deque(r for r in todo if r.wanted.id in claimed)
    deferred: list[_Routed] = []
    total = len(queue)
    done = 0

    def finish_fail(r: _Routed, f: _Fetched) -> None:
        ctx.state.wanted_update(
            r.wanted.id, status="failed", failure_reason=f.outcome,
            detail=f.detail or f.outcome, attempts=r.wanted.attempts + 1,
            last_attempt_at=rt.now().replace(microsecond=0).isoformat(),
        )  # fmt: skip
        res(r, "failed", f.outcome, f.detail)

    def finish_ok(r: _Routed, f: _Fetched) -> None:
        assert f.data is not None
        path = add_to_inbox(ctx, build_filename(r.wanted, f.data), f.data, subdir=subdir)
        rel = path.relative_to(ctx.library.root).as_posix()
        ctx.state.wanted_update(
            r.wanted.id, status="downloaded", inbox_path=rel,
            sha256=hashlib.sha256(f.data).hexdigest(), failure_reason=None,
            detail=f.note, attempts=r.wanted.attempts + 1,
            last_attempt_at=rt.now().replace(microsecond=0).isoformat(),
        )  # fmt: skip
        res(r, "downloaded", "ok", f.note or "", inbox_path=rel)

    def after_inst(r: _Routed, f: _Fetched) -> None:
        if f.outcome == "ok":
            batch.consecutive_fail = 0
            finish_ok(r, f)
            return
        batch.consecutive_fail += 1
        if f.outcome in ("challenge", "login_required"):
            _pause(batch, f.outcome, r.wanted.id)
            ctx.state.wanted_update(
                r.wanted.id, failure_reason=f.outcome,
                attempts=r.wanted.attempts + 1,
                last_attempt_at=rt.now().replace(microsecond=0).isoformat(),
            )  # fmt: skip
            res(r, "remaining", f.outcome, _PAUSE_HINT[f.outcome])
            return
        finish_fail(r, f)
        if batch.consecutive_fail >= 3:
            _pause(batch, "consecutive_failures", r.wanted.id)

    def run_inst(r: _Routed) -> Literal["done", "defer"]:
        if batch.paused is not None or batch.inst_stop:
            res(r, "remaining", detail="机构下载已暂停或额度用尽，留在清单")
            return "done"
        verdict = _gate(ctx, rt, job, batch, _host_of(r.item.landing_url))
        if verdict == "stop":
            batch.inst_stop = True
            res(r, "remaining", detail="额度用尽，留在清单")
            return "done"
        if verdict == "defer":
            return "defer"
        after_inst(r, _attempt_inst(ctx, r, rt, job, job_id, batch))
        return "done"

    try:
        while queue:
            job.check_cancelled()
            r = queue.popleft()
            done += 1
            job.progress(done, total, (r.wanted.title or r.wanted.doi or "")[:60])
            if r.item.route == "oa":
                f = _attempt_oa(ctx, r, rt, job, job_id)
                if f.outcome == "ok":
                    finish_ok(r, f)
                    continue
                switch = (
                    f.outcome == "not_pdf"
                    and inst_ok
                    and bool(r.item.landing_url)
                    and batch.paused is None
                    and not batch.inst_stop
                )
                if switch:
                    verdict = _gate(ctx, rt, job, batch, _host_of(r.item.landing_url))
                    if verdict == "go":
                        job.log("开放获取地址不是 PDF，改走机构路线")
                        after_inst(r, _attempt_inst(ctx, r, rt, job, job_id, batch))
                        continue
                finish_fail(r, f)
            elif run_inst(r) == "defer":
                deferred.append(r)
        # 被主机限额推到队尾的：窗口滑动后可能已放行，再过一遍；仍被限的留在清单
        for r in deferred:
            job.check_cancelled()
            if batch.paused is not None or batch.inst_stop:
                res(r, "remaining", detail="机构下载已暂停或额度用尽，留在清单")
            elif run_inst(r) == "defer":
                res(r, "remaining", detail="该出版商主机每小时上限已到，留在清单")
                note = f"主机每小时上限 {cfg.per_host_hourly_limit} 已到，部分篇目留在清单"
                if note not in batch.notes:
                    batch.notes.append(note)
    finally:
        ctx.state.wanted_release(job_id)
        try:
            reconcile_wanted(ctx)
        except Exception:  # noqa: BLE001 - 回写失败不影响下载结果
            _log.warning("待下载清单回写失败", exc_info=True)

    items = [results[r.wanted.id] for r in routed if r.wanted.id in results]
    new_files = [i.inbox_path for i in items if i.status == "downloaded" and i.inbox_path]
    out = AcquireResult(
        items=items,
        downloaded=sum(1 for i in items if i.status == "downloaded"),
        failed=sum(1 for i in items if i.status == "failed"),
        remaining=sum(1 for i in items if i.status == "remaining"),
        manual=sum(1 for i in items if i.status == "manual"),
        paused=batch.paused,
        notes=batch.notes,
        institutional_today=ctx.state.acquire_count(GATED_ROUTES, _day_start(rt.now())),
        daily_limit=cfg.daily_limit,
        subdir=subdir if new_files else None,
        new_files=new_files,
    )
    if new_files and params.ingest_after:
        if ctx.llm is None:
            out.ingest_hint = "文件已在 inbox，设置密钥后运行入库"
        else:
            out.ingest_ready = True
            out.ingest_sources = ingest_sources_for(ctx, subdir, new_files)
    return out


register(JobKind(name="acquire", params_model=AcquireParams, fn=run_acquire, resumable=True))
