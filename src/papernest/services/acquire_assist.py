"""协助下载（规格 08 第 13.2 节）：用户在自己的浏览器里点下载。

软件只做三件事：打开落地页、监视下载目录、接住。

软件不驱动浏览器、不读浏览器的 cookie 与数据、不点击任何东西。下载目录在库外，属于用户：
只复制进 inbox，原文件不删、不动。对不上清单的 PDF 记进 `unmatched_files`，也原样不动。
"""

from __future__ import annotations

import hashlib
import logging
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from papernest.adapters.pdf_text import find_dois
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import WantedItem
from papernest.services.acquire_support import (
    AcquireRuntime,
    build_filename,
    default_watch_dir,
    ingest_sources_for,
    safe_url,
    text_matches,
)
from papernest.services.acquire_wanted import _revive, reconcile_wanted
from papernest.services.context import ServiceContext
from papernest.services.ingest import add_to_inbox
from papernest.services.jobs import JobHandle, JobKind, register

__all__ = [
    "AssistItemResult",
    "AssistParams",
    "AssistPlan",
    "AssistPlanItem",
    "AssistResult",
    "plan_assist",
    "run_assist",
]

_log = logging.getLogger(__name__)
POLL_SECONDS = 2.0  # 扫描下载目录的间隔
OPEN_GAP_SECONDS = 3.0  # 两次打开网址的最短间隔
STALE_SECONDS = 5  # 修改时间早于任务开始这么久的文件视为旧文件
_PARTIAL_SUFFIXES = (".crdownload", ".part", ".tmp")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AssistParams(_Model):
    wanted_ids: list[str] = Field(
        default_factory=list
    )  # 空 = 全部 wanted 且有 DOI，取前 batch_limit
    watch_dir: str | None = None  # 缺省读 [acquire] watch_dir，再缺省 <用户主目录>/Downloads
    tabs: int = Field(default=3, ge=1, le=10)  # 同时打开的落地页数
    timeout_minutes: int = Field(default=30, ge=1, le=240)
    ingest_after: bool = True


class AssistPlanItem(_Model):
    wanted_id: str
    doi: str
    title: str
    landing_url: str


class AssistPlan(_Model):
    items: list[AssistPlanItem]
    skipped: list[str]
    watch_dir: str
    warnings: list[str] = Field(default_factory=list)


class AssistItemResult(_Model):
    wanted_id: str
    status: Literal["caught", "left"]
    file: str | None = None  # 下载目录里的文件名
    inbox_path: str | None = None  # 相对库根，正斜杠


class AssistResult(_Model):
    items: list[AssistItemResult]
    caught: int = 0
    left: int = 0
    unmatched_files: list[str] = Field(default_factory=list)  # 文件名；原样不动
    watch_dir: str = ""
    warnings: list[str] = Field(default_factory=list)
    ingest_ready: bool = False
    ingest_sources: list[str] = Field(default_factory=list)
    ingest_job_id: str | None = None
    ingest_hint: str | None = None


def _landing(doi: str) -> str:
    return f"https://doi.org/{doi}"


def _select(ctx: ServiceContext, params: AssistParams) -> tuple[list[WantedItem], list[str]]:
    """返回 (可协助的条目, skipped 说明)。可协助 = wanted/failed 且有 DOI。"""
    reconcile_wanted(ctx)
    skipped: list[str] = []
    if params.wanted_ids:
        ids = list(dict.fromkeys(params.wanted_ids))
        rows = [ctx.state.wanted_get(i) for i in ids]
        missing = [i for i, r in zip(ids, rows, strict=True) if r is None]
        if missing:
            raise PaperNestError(
                ErrorCode.NOT_FOUND, f"找不到待下载条目：{'、'.join(missing)}", {"ids": missing}
            )
        pool = [r for r in rows if r is not None]
    else:
        pool = ctx.state.wanted_list(["wanted"])
    items: list[WantedItem] = []
    limit = ctx.library.config.acquire.batch_limit
    for w in pool:
        if w.status not in ("wanted", "failed"):
            skipped.append(f"{w.id}：状态为 {w.status}，跳过")
        elif not w.doi:
            skipped.append(f"{w.id}：没有 DOI，无法按 DOI 打开与匹配")
        elif not params.wanted_ids and len(items) >= limit:
            continue  # 超出本批上限的留到下次；继续扫完，让无 DOI 的都进 skipped
        else:
            items.append(w)
    return items, skipped


def plan_assist(ctx: ServiceContext, params: AssistParams) -> AssistPlan:
    items, skipped = _select(ctx, params)
    watch = default_watch_dir(ctx, params.watch_dir)
    warnings: list[str] = []
    if not watch.is_dir():
        warnings.append(
            f"监视目录不存在：{watch}（运行时会报错；可用 --watch-dir 或配置 watch_dir）"
        )
    return AssistPlan(
        items=[
            AssistPlanItem(
                wanted_id=w.id,
                doi=w.doi or "",
                title=w.title or "",
                landing_url=_landing(w.doi or ""),
            )
            for w in items
        ],
        skipped=skipped,
        watch_dir=str(watch),
        warnings=warnings,
    )


def run_assist(
    ctx: ServiceContext,
    params: AssistParams,
    job: JobHandle,
    *,
    runtime: AcquireRuntime | None = None,
) -> AssistResult:
    rt = runtime or AcquireRuntime()
    cfg = ctx.library.config.acquire
    max_bytes = cfg.max_pdf_mb * 1024 * 1024
    watch = default_watch_dir(ctx, params.watch_dir)
    if not watch.is_dir():
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"监视目录不存在：{watch}", {"watch_dir": str(watch)}
        )
    job_id = job.job_id or "foreground"
    selected, _skipped = _select(ctx, params)
    # 记下原状态：failed 的先放回 wanted 才能被占用，结束时没接住的要还原，attempts 不加
    original = {w.id: w for w in selected}
    for w in selected:
        if w.status == "failed":
            _revive(ctx, w)
    claimed_ids = set(ctx.state.wanted_claim([w.id for w in selected], job_id))
    mine = [w for w in selected if w.id in claimed_ids]
    total = len(mine)
    out = AssistResult(items=[], watch_dir=str(watch))
    if not mine:
        return out

    subdir = f"acquired-{rt.now().strftime('%Y%m%d')}"
    start = rt.now()
    deadline = start + timedelta(minutes=params.timeout_minutes)
    stale_before = start - timedelta(seconds=STALE_SECONDS)
    pending: dict[str, WantedItem] = {w.id: w for w in mine}
    caught: dict[str, tuple[str, str]] = {}  # wanted_id -> (下载目录里的文件名, inbox 相对路径)
    to_open = deque(mine)
    opened: set[str] = set()
    last_open: list[datetime | None] = [None]
    sizes: dict[str, int] = {}  # 文件名 -> 上一次扫描的大小
    handled: set[str] = set()
    unmatched: list[str] = []

    def say_progress() -> None:
        job.progress(len(caught), total, f"已接住 {len(caught)}/{total}，等你在浏览器里点下载…")

    def open_next() -> None:
        w = to_open.popleft()
        last = last_open[0]
        if last is not None:
            gap = OPEN_GAP_SECONDS - (rt.now() - last).total_seconds()
            if gap > 0:
                rt.sleep(gap)
        url = _landing(w.doi or "")
        try:
            rt.open_url(url)
        except Exception as e:  # noqa: BLE001 - 打不开浏览器不应让整个任务失败
            out.warnings.append(f"没能打开浏览器：{e}")
            job.log(f"没能打开 {safe_url(url)}：{e}")
        else:
            job.log(f"已在浏览器打开 {safe_url(url)}")
        last_open[0] = rt.now()
        opened.add(w.id)

    def fill_window() -> None:
        while to_open and len(opened - set(caught)) < params.tabs:
            if to_open[0].id in caught:
                to_open.popleft()
                continue
            open_next()

    def stable_pdfs() -> list[Path]:
        """本轮"大小与上一轮一致"的新 PDF；第一次见到只记大小。"""
        ready: list[Path] = []
        try:
            entries = sorted(watch.iterdir(), key=lambda p: p.name)
        except OSError:
            return ready
        for p in entries:
            name = p.name
            low = name.lower()
            if name in handled or not low.endswith(".pdf") or low.endswith(_PARTIAL_SUFFIXES):
                continue
            try:
                if not p.is_file():
                    continue
                st = p.stat()
            except OSError:
                continue
            if datetime.fromtimestamp(st.st_mtime) < stale_before:
                handled.add(name)  # 旧文件：不看，也不再扫
                continue
            if sizes.get(name) != st.st_size:
                sizes[name] = st.st_size
                continue
            ready.append(p)
        return ready

    def examine(p: Path) -> None:
        handled.add(p.name)
        if p.stat().st_size > max_bytes:
            out.warnings.append(f"忽略过大的文件（超过 {cfg.max_pdf_mb} MB）：{p.name}")
            return
        data = p.read_bytes()
        text = ""
        scanned = False
        if data.startswith(b"%PDF-"):
            try:
                pdf = ctx.require_pdf_text().extract(p, max_pages=2)
                text = pdf.text()
                scanned = pdf.is_scanned or not text.strip()
            except PaperNestError as e:
                job.log(f"打不开 {p.name}：{e.message}")
                unmatched.append(p.name)
                return
        else:
            unmatched.append(p.name)
            return
        if scanned:
            unmatched.append(p.name)
            msg = f"{p.name} 抽不出文字（疑似扫描件），无法匹配：请用 inbox add 手动放入"
            out.warnings.append(msg)
            job.log(msg)
            return
        # DOI 命中优先：同领域标题相近的条目不应让一份 DOI 完全对得上的 PDF 落空
        dois = set(find_dois(text))
        hits = [w for w in pending.values() if w.doi and w.doi in dois]
        if not hits:
            hits = [w for w in pending.values() if text_matches(text, doi=None, title=w.title)]
        if len(hits) != 1:
            unmatched.append(p.name)
            job.log(f"{p.name}：{'对不上清单里的任何一篇' if not hits else '同时匹配多篇'}，不处理")
            return
        w = hits[0]
        path = add_to_inbox(ctx, build_filename(w, data), data, subdir=subdir)
        rel = path.relative_to(ctx.library.root).as_posix()
        ctx.state.wanted_update(
            w.id,
            status="downloaded",
            inbox_path=rel,
            sha256=hashlib.sha256(data).hexdigest(),
            failure_reason=None,
            detail=None,
            attempts=w.attempts + 1,
            last_attempt_at=rt.now().replace(microsecond=0).isoformat(),
        )
        ctx.state.acquire_log_add(
            route="assist",
            method="user",
            outcome="ok",
            job_id=job_id,
            wanted_id=w.id,
            host="doi.org",
            bytes=len(data),
            detail=f"文件 {p.name}",
            at=rt.now(),
        )
        del pending[w.id]
        caught[w.id] = (p.name, rel)
        job.log(f"已接住：{w.title or w.doi}（{p.name}）")
        say_progress()
        fill_window()

    try:
        say_progress()
        fill_window()
        while pending and rt.now() < deadline:
            job.check_cancelled()
            rt.sleep(POLL_SECONDS)
            for p in stable_pdfs():
                if p.name in handled:
                    continue
                examine(p)
                if not pending:
                    break
    except PaperNestError as e:
        if e.code != ErrorCode.CANCELLED:  # 取消视为正常结束，已接住的保留
            raise
    finally:
        ctx.state.wanted_release(job_id)
        for wid in pending:  # failed 的还原为 failed（release 把它们放成了 wanted）
            old = original[wid]
            if old.status == "failed":
                ctx.state.wanted_update(
                    wid,
                    status="failed",
                    failure_reason=old.failure_reason,
                    detail=old.detail,
                )
        try:
            reconcile_wanted(ctx)
        except Exception:  # noqa: BLE001 - 回写失败不影响接住的结果
            _log.warning("待下载清单回写失败", exc_info=True)

    for w in mine:
        if w.id in caught:
            name, rel = caught[w.id]
            out.items.append(
                AssistItemResult(wanted_id=w.id, status="caught", file=name, inbox_path=rel)
            )
        else:
            out.items.append(AssistItemResult(wanted_id=w.id, status="left"))
    out.caught, out.left = len(caught), len(pending)
    out.unmatched_files = unmatched
    new_files = [rel for _, rel in caught.values()]
    if new_files and params.ingest_after:
        if ctx.llm is None:
            out.ingest_hint = "文件已在 inbox，设置密钥后运行入库"
        else:
            out.ingest_ready = True
            out.ingest_sources = ingest_sources_for(ctx, subdir, new_files)
    return out


register(JobKind(name="acquire_assist", params_model=AssistParams, fn=run_assist, resumable=False))
