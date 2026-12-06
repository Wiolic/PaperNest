"""job list / show / cancel / resume（规格 05 第 11 节、06 第 4 节）。"""

from __future__ import annotations

from typing import Annotated

import typer

from papernest.core.state import JobRecord
from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard
from papernest.interfaces.cli.commands._knowledge import perf_result_lines, regen_result_lines
from papernest.interfaces.cli.commands.acquire import result_lines as acquire_result_lines
from papernest.interfaces.cli.commands.discover import result_lines as discover_result_lines
from papernest.interfaces.cli.commands.ingest import _finish, _render_report
from papernest.services import jobs
from papernest.services.acquire import AcquireResult
from papernest.services.discovery import DiscoverResult
from papernest.services.ingest import IngestReport
from papernest.services.job_kinds import ensure_registered
from papernest.services.jobs import run_foreground
from papernest.services.performance import PerfResult
from papernest.services.regenerate import RegenResult

job_app = typer.Typer(help="后台任务", no_args_is_help=True)

ensure_registered()  # 续跑按种类名查注册表：所有任务种类的服务模块都得已被 import


def _render_resumed(kind: str, result: dict[str, object] | None) -> str:
    """续跑后的人类可读输出；没有专门渲染的种类（cite、topic_draft）只提示用 --json 看结果。"""
    if not result:
        return ""
    if kind == "ingest":
        return _render_report(IngestReport.model_validate(result))
    if kind == "regenerate":
        return "\n".join(regen_result_lines(RegenResult.model_validate(result)))
    if kind == "performance":
        return "\n".join(perf_result_lines(PerfResult.model_validate(result)))
    if kind == "discover":
        return "\n".join(discover_result_lines(DiscoverResult.model_validate(result)))
    if kind == "acquire":
        res = AcquireResult.model_validate(result)
        lines = acquire_result_lines(res)
        if res.ingest_ready:
            lines.append("续跑不会自动入库；用 `papernest ingest <路径> --apply` 入库：")
            lines += [f"  {p}" for p in res.ingest_sources]
        return "\n".join(lines)
    return "任务已完成；加 --json 查看结果。"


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
        rows = jobs.list_jobs(sc, status=status)
        _emit(
            [r.model_dump(mode="json") for r in rows],
            as_json,
            lambda: "\n".join(_job_line(r) for r in rows) or "没有任务。",
        )


@job_app.command("show")
def job_show(
    ctx: typer.Context,
    job_id: Annotated[str, typer.Argument(help="任务 id")],
    logs: Annotated[bool, typer.Option("--logs", "--log", help="同时输出日志")] = False,
    after: Annotated[int, typer.Option("--after", min=0, help="只输出此序号之后的日志")] = 0,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """查看任务详情（--log 同时输出日志，--after 只要新的）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        rec = jobs.get_job(sc, job_id)
        lines = jobs.job_logs(sc, job_id, after) if logs else []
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


@job_app.command("cancel")
def job_cancel(
    ctx: typer.Context,
    job_id: Annotated[str, typer.Argument(help="要取消的任务 id")],
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """请求取消一个排队或运行中的任务（含其他终端里在跑的任务）；已结束的任务原样返回。"""
    with _guard(as_json), _context(ctx, library) as sc:
        res = jobs.cancel_job(sc, job_id)
        _emit(res, as_json, lambda: res.message)


@job_app.command("resume")
def job_resume(
    ctx: typer.Context,
    job_id: Annotated[str, typer.Argument(help="要续跑的任务 id")],
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """前台续跑一个中断、失败或已取消的任务（新建任务，参数复制）。"""
    with _guard(as_json), _context(ctx, library, "online") as sc:
        kind, params = jobs.resume_params(sc.state, job_id)
        rec = run_foreground(sc, kind, params, console=not as_json)
        _finish(rec, as_json, _render_resumed(kind, rec.result))


def register(app: typer.Typer) -> None:
    app.add_typer(job_app, name="job")
