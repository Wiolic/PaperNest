"""REST 与 MCP 共用的入口层小件：下载完成后提交入库、查新导出的路径形态。

业务仍在 services；这里只放"两个入口都要、但服务层不该知道"的东西（执行器、URL）。
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from pydantic import BaseModel

from papernest.core.errors import PaperNestError
from papernest.services import acquire, acquire_assist
from papernest.services.acquire import AcquireParams, AcquireResult
from papernest.services.acquire_assist import AssistParams, AssistResult
from papernest.services.context import ServiceContext
from papernest.services.discovery_export import ExportedRun
from papernest.services.ingest import IngestParams
from papernest.services.jobs import JobHandle, JobKind, current_runner, register


def _submit_ingest(result: AcquireResult | AssistResult) -> None:
    """有新文件可入库时，用当前执行器提交入库任务并回填 ingest_job_id。

    服务层只给 ingest_ready 与 ingest_sources（它没有执行器）。
    前台运行（无执行器）时什么也不做，由调用方自己接着入库。
    """
    runner = current_runner()
    if runner is not None and result.ingest_ready and result.ingest_sources:
        ingest_params = IngestParams(sources=[Path(s) for s in result.ingest_sources])
        try:
            result.ingest_job_id = runner.submit("ingest", ingest_params.model_dump(mode="json"))
        except PaperNestError as e:
            result.ingest_hint = f"文件已在 inbox，但入库任务没能提交：{e.message}"


def _acquire_then_ingest(ctx: ServiceContext, params: AcquireParams, job: JobHandle) -> BaseModel:
    """run_acquire 之后提交入库任务（见 _submit_ingest）。"""
    result = acquire.run_acquire(ctx, params, job)
    _submit_ingest(result)
    return result


def _assist_then_ingest(ctx: ServiceContext, params: AssistParams, job: JobHandle) -> BaseModel:
    """run_assist 之后提交入库任务（见 _submit_ingest）。"""
    result = acquire_assist.run_assist(ctx, params, job)
    _submit_ingest(result)
    return result


def install_acquire_ingest() -> None:
    """把 "acquire" 与 "acquire_assist" 任务种类换成带自动入库的版本；重复调用无副作用。"""
    register(
        JobKind(name="acquire", params_model=AcquireParams, fn=_acquire_then_ingest, resumable=True)
    )
    register(
        JobKind(
            name="acquire_assist",
            params_model=AssistParams,
            fn=_assist_then_ingest,
            resumable=False,
        )
    )


class DiscoveryExportPaths(BaseModel):
    """查新导出的结果：路径相对库根，URL 可直接 GET（REST）。"""

    run_id: str
    xlsx_path: str  # 相对库根，正斜杠，如 exports/discovery/xxx.xlsx
    summary_path: str
    xlsx_url: str  # /api/v1/exports/discovery/xxx.xlsx
    summary_url: str
    summary: str


def _rel(ctx: ServiceContext, p: Path) -> str:
    return p.resolve().relative_to(ctx.library.root.resolve()).as_posix()


def export_paths(ctx: ServiceContext, exported: ExportedRun) -> DiscoveryExportPaths:
    xlsx, summary = _rel(ctx, exported.xlsx_path), _rel(ctx, exported.summary_path)
    prefix = "exports/"
    return DiscoveryExportPaths(
        run_id=exported.run_id,
        xlsx_path=xlsx,
        summary_path=summary,
        xlsx_url="/api/v1/exports/" + quote(xlsx.removeprefix(prefix)),
        summary_url="/api/v1/exports/" + quote(summary.removeprefix(prefix)),
        summary=exported.summary,
    )
