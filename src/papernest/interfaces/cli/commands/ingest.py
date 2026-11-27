"""入库相关 CLI：ingest、inbox、review、job（规格 05 第 11 节）。

入口层只做参数与输出；业务在 services.ingest、services.review、services.jobs。
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import typer

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import JobRecord, ReviewItem
from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard
from papernest.services import review as review_service
from papernest.services.ingest import (
    IngestParams,
    IngestPlan,
    IngestReport,
    add_to_inbox,
    plan_ingest,
)
from papernest.services.jobs import get_kind, run_foreground

EXIT_CANCELLED = 130

inbox_app = typer.Typer(help="inbox（待入库文件夹）", no_args_is_help=True)
review_app = typer.Typer(help="审核队列", no_args_is_help=True)
job_app = typer.Typer(help="后台任务", no_args_is_help=True)

_ROLE = {"main": "主文献", "si": "SI", "weak_si": "弱信号 SI", "orphan_si": "孤儿 SI"}
_STATUS = {
    "pending": "待处理",
    "processed": "已处理",
    "awaiting_review": "等待审核",
    "claimed": "被占用",
    "skipped": "跳过",
}


def _render_plan(plan: IngestPlan) -> str:
    lines = [f"共 {len(plan.files)} 个文件，预计 LLM 调用约 {plan.llm_calls_estimate} 次"]
    for f in plan.files:
        extra = f"（{f.reason}）" if f.reason else ""
        lines.append(f"  [{_STATUS[f.status]}{extra}] {_ROLE[f.role]}  {f.path}")
    pending = len(plan.pending_mains)
    lines.append(f"待处理主文献 {pending} 篇；加 --apply 开始入库")
    return "\n".join(lines)


def _render_report(r: IngestReport) -> str:
    lines = [
        f"入库 {len(r.ingested)} 篇，重复 {len(r.duplicates)}，待审核 {len(r.review)}，"
        f"跳过 {len(r.skipped)}，出错 {len(r.errors)}，LLM 调用 {r.llm_calls} 次"
    ]
    for i in r.ingested:
        si = f"（SI {len(i.si)} 个）" if i.si else ""
        lines.append(f"  [入库] {i.citekey}  ← {i.source}{si}")
        lines += [f"      警告：{w}" for w in i.warnings]
    lines += [f"  [SI 绑定] {b.source} → {b.citekey}" for b in r.si_bound]
    lines += [f"  [重复] {d.source} = {d.match}（{d.layer}）" for d in r.duplicates]
    lines += [f"  [出错] {e.source}：{e.code} {e.message}" for e in r.errors]
    if r.review:
        lines.append("  待审核条目：" + ", ".join(r.review) + "（papernest review list）")
    return "\n".join(lines)


def _job_json(rec: JobRecord) -> dict[str, Any]:
    return {
        "job_id": rec.id,
        "status": rec.status,
        "report": rec.result,
        "error": rec.error,
    }


def _finish(rec: JobRecord, as_json: bool, text: str) -> None:
    """按任务终态输出并设置退出码：cancelled → 130，failed → 1。"""
    if as_json:
        typer.echo(_dump_json(_job_json(rec)))
    if rec.status == "cancelled":
        if not as_json:
            typer.echo(
                f"任务已取消（{rec.id}），可用 `papernest job resume {rec.id}` 续跑。", err=True
            )
        raise typer.Exit(EXIT_CANCELLED)
    if rec.status == "failed":
        err = rec.error or {}
        if not as_json:
            typer.echo(f"错误：{err.get('message', '任务失败')}", err=True)
        raise typer.Exit(1)
    if not as_json:
        typer.echo(text)


def _dump_json(obj: Any) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False, indent=2)


# ---- ingest ----


def ingest(
    ctx: typer.Context,
    paths: Annotated[
        list[Path] | None, typer.Argument(help="来源文件夹或文件；缺省为库的 inbox/")
    ] = None,
    limit: Annotated[
        int | None, typer.Option("--limit", min=1, help="最多处理多少篇主文献")
    ] = None,
    include_non_journal: Annotated[
        bool, typer.Option("--include-non-journal", help="非期刊材料也按文献入库")
    ] = False,
    apply: Annotated[bool, typer.Option("--apply", help="真正入库；缺省只输出预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """把来源文件夹里的 PDF 入库（先预览，--apply 才执行）。"""
    # 预览不调 LLM、不触网，不应依赖密钥或网络客户端
    with _guard(as_json), _context(ctx, library, "online" if apply else "offline") as sc:
        params = IngestParams(
            sources=list(paths or []),
            limit=limit,
            skip_non_journal=False if include_non_journal else None,
        )
        if not apply:
            plan = plan_ingest(sc, params)
            _emit(plan, as_json, lambda: _render_plan(plan))
            return
        rec = run_foreground(sc, "ingest", params.model_dump(mode="json"), console=not as_json)
        text = _render_report(IngestReport.model_validate(rec.result)) if rec.result else ""
        _finish(rec, as_json, text)


# ---- inbox ----


@inbox_app.command("add")
def inbox_add(
    ctx: typer.Context,
    files: Annotated[list[Path], typer.Argument(help="要放进 inbox 的文件")],
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """把文件复制进库的 inbox/（文件名会被净化，相同内容不重复）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        out: list[dict[str, str]] = []
        for f in files:
            if not f.is_file():
                raise PaperNestError(ErrorCode.SOURCE_MISSING, f"文件不存在：{f}", {"path": str(f)})
            dest = add_to_inbox(sc, f.name, f.read_bytes())
            out.append({"source": str(f), "inbox": str(dest)})
        _emit(out, as_json, lambda: "\n".join(f"{o['source']} → {o['inbox']}" for o in out))


# ---- review ----


def _item_line(i: ReviewItem) -> str:
    src = i.payload.get("source", {}).get("original_name", "")
    return f"{i.id}  [{i.kind}]  {src}  {i.payload.get('message', '')}"


@review_app.command("list")
def review_list(
    ctx: typer.Context,
    kind: Annotated[str | None, typer.Option("--kind", help="只看某一类")] = None,
    all_: Annotated[bool, typer.Option("--all", help="包含已处理的")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """列出审核条目（缺省只列待处理）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        items = review_service.list_items(sc, status="all" if all_ else "open", kind=kind)
        _emit(
            [i.model_dump(mode="json") for i in items],
            as_json,
            lambda: "\n".join(_item_line(i) for i in items) or "没有待处理的审核条目。",
        )


@review_app.command("show")
def review_show(
    ctx: typer.Context,
    item_id: Annotated[str, typer.Argument(help="审核条目 id")],
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """查看一个审核条目的全部内容。"""
    with _guard(as_json), _context(ctx, library) as sc:
        item = review_service.get_item(sc, item_id)
        actions = review_service.ACTIONS[item.kind]

        def render() -> str:
            lines = [_item_line(item), f"状态：{item.status}　可选 action：{', '.join(actions)}"]
            lines += [f"  {k}: {v}" for k, v in item.payload.items() if k != "message"]
            return "\n".join(lines)

        _emit({**item.model_dump(mode="json"), "actions": actions}, as_json, render)


@review_app.command("resolve")
def review_resolve(
    ctx: typer.Context,
    item_id: Annotated[str, typer.Argument(help="审核条目 id")],
    action: Annotated[str, typer.Option("--action", help="裁决动作，见 review show")],
    citekey: Annotated[str | None, typer.Option("--citekey")] = None,
    doi: Annotated[str | None, typer.Option("--doi")] = None,
    year: Annotated[int | None, typer.Option("--year")] = None,
    journal: Annotated[str | None, typer.Option("--journal")] = None,
    journal_abbr: Annotated[str | None, typer.Option("--journal-abbr")] = None,
    condensed_title: Annotated[str | None, typer.Option("--condensed-title")] = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """裁决一个审核条目；会导致入库的裁决当场完成。"""
    with _guard(as_json), _context(ctx, library, "online") as sc:
        decision = {
            k: v
            for k, v in {
                "action": action,
                "citekey": citekey,
                "doi": doi,
                "year": year,
                "journal": journal,
                "journal_abbr": journal_abbr,
                "condensed_title": condensed_title,
            }.items()
            if v is not None
        }
        res = review_service.resolve(sc, item_id, decision, "user:cli")

        def render() -> str:
            lines = [f"已裁决 {res.item.id}（{action}）"]
            if res.citekey:
                lines.append(f"citekey：{res.citekey}")
            lines += [f"警告：{w}" for w in res.warnings]
            return "\n".join(lines)

        _emit(res, as_json, render)


# ---- job ----


def _job_line(r: JobRecord) -> str:
    return f"{r.id}  {r.kind}  {r.status}  {r.progress_done}/{r.progress_total}  {r.created_at}"


@job_app.command("list")
def job_list(
    ctx: typer.Context,
    status: Annotated[str | None, typer.Option("--status", help="按状态过滤")] = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """列出任务（新的在前）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        sc.state.mark_stale_jobs_interrupted()
        rows = sc.state.job_list(status=status)  # type: ignore[arg-type]
        _emit(
            [r.model_dump(mode="json") for r in rows],
            as_json,
            lambda: "\n".join(_job_line(r) for r in rows) or "没有任务。",
        )


@job_app.command("show")
def job_show(
    ctx: typer.Context,
    job_id: Annotated[str, typer.Argument(help="任务 id")],
    logs: Annotated[bool, typer.Option("--logs", help="同时输出日志")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """查看任务详情。"""
    with _guard(as_json), _context(ctx, library) as sc:
        rec = sc.state.job_get(job_id)
        if rec is None:
            raise PaperNestError(ErrorCode.JOB_NOT_FOUND, f"找不到任务：{job_id}", {"id": job_id})
        lines = sc.state.job_logs(job_id) if logs else []
        payload = rec.model_dump(mode="json")
        if logs:
            payload["logs"] = [x.model_dump(mode="json") for x in lines]

        def render() -> str:
            out = [_job_line(rec)]
            if rec.message:
                out.append(f"进度：{rec.message}")
            if rec.error:
                out.append(f"错误：{rec.error.get('code')} {rec.error.get('message')}")
            out += [f"[{x.seq}] {x.at} {x.text}" for x in lines]
            return "\n".join(out)

        _emit(payload, as_json, render)


@job_app.command("resume")
def job_resume(
    ctx: typer.Context,
    job_id: Annotated[str, typer.Argument(help="要续跑的任务 id")],
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """前台续跑一个中断、失败或已取消的任务（新建任务，参数复制）。"""
    with _guard(as_json), _context(ctx, library, "online") as sc:
        sc.state.mark_stale_jobs_interrupted()
        old = sc.state.job_get(job_id)
        if old is None:
            raise PaperNestError(ErrorCode.JOB_NOT_FOUND, f"找不到任务：{job_id}", {"id": job_id})
        if not get_kind(old.kind).resumable:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, f"任务种类 {old.kind} 不支持续跑", {"id": job_id}
            )
        if old.status not in ("interrupted", "failed", "cancelled"):
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                f"只有中断、失败或已取消的任务可以续跑（当前：{old.status}）",
                {"id": job_id, "status": old.status},
            )
        params = {**old.params, "resumed_from": job_id}
        rec = run_foreground(sc, old.kind, params, console=not as_json)
        text = _render_report(IngestReport.model_validate(rec.result)) if rec.result else ""
        _finish(rec, as_json, text)


def register(app: typer.Typer) -> None:
    app.command("ingest")(ingest)
    app.add_typer(inbox_app, name="inbox")
    app.add_typer(review_app, name="review")
    app.add_typer(job_app, name="job")
