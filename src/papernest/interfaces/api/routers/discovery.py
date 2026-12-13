"""查新：领域、预览、任务、记录、导出、水位（规格 08 第 9 节）。"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal, cast
from urllib.parse import quote

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel

from papernest.core.state import DiscoveryHit, DiscoveryRun, HitStatus, Watermark
from papernest.interfaces.api.deps import CtxDep, RunnerDep
from papernest.interfaces.api.schemas import JobAccepted
from papernest.interfaces.shared import DiscoveryExportPaths, export_paths
from papernest.services import discovery as svc
from papernest.services.discovery import DiscoverParams, DiscoverPlan, FieldInfo, WatermarkPlan
from papernest.services.discovery_export import export_refs

router = APIRouter(tags=["discovery"])


class WatermarkBody(BaseModel):
    last_scanned: date
    note: str = ""
    apply: bool = False


@router.get("/discovery/fields", response_model=list[FieldInfo])
def list_fields(ctx: CtxDep) -> list[FieldInfo]:
    return svc.list_fields(ctx)


@router.post("/discovery/plan", response_model=DiscoverPlan)
def plan(body: DiscoverParams, ctx: CtxDep) -> DiscoverPlan:
    return svc.plan_discover(ctx, body)


@router.post("/discovery/runs", response_model=JobAccepted, status_code=202)
def start_discover(body: DiscoverParams, runner: RunnerDep, response: Response) -> JobAccepted:
    job_id = runner.submit("discover", body.model_dump(mode="json"))
    response.headers["Location"] = f"/api/v1/jobs/{job_id}"
    return JobAccepted(job_id=job_id)


@router.get("/discovery/runs", response_model=list[DiscoveryRun])
def list_runs(
    ctx: CtxDep, field: str | None = None, limit: Annotated[int, Query(ge=1, le=500)] = 20
) -> list[DiscoveryRun]:
    return svc.list_runs(ctx, field=field, limit=limit)


@router.get("/discovery/runs/{run_id}", response_model=DiscoveryRun)
def get_run(run_id: str, ctx: CtxDep) -> DiscoveryRun:
    return svc.get_run(ctx, run_id)


@router.get("/discovery/runs/{run_id}/hits", response_model=list[DiscoveryHit])
def list_hits(
    run_id: str,
    ctx: CtxDep,
    status: Annotated[list[str] | None, Query()] = None,
    category: str | None = None,
) -> list[DiscoveryHit]:
    # 取值校验在服务层（未知状态报 invalid_argument）
    return svc.list_hits(
        ctx, run_id, status=cast("list[HitStatus] | None", status), category=category
    )


@router.post("/discovery/runs/{run_id}/export", response_model=DiscoveryExportPaths)
def export_run(run_id: str, ctx: CtxDep) -> DiscoveryExportPaths:
    return export_paths(ctx, svc.export_run(ctx, run_id))


class ExportRefsBody(BaseModel):
    format: Literal["ris", "bibtex"]
    keys: list[str] | None = None  # 缺省 = 整次运行


class ExportRefsResult(BaseModel):
    run_id: str
    format: Literal["ris", "bibtex"]
    path: str  # 相对库根，正斜杠
    url: str  # GET /api/v1/exports/... 可下载


@router.post("/discovery/runs/{run_id}/export-refs", response_model=ExportRefsResult)
def export_run_refs(run_id: str, body: ExportRefsBody, ctx: CtxDep) -> ExportRefsResult:
    """把候选导出成 RIS/BibTeX（含摘要），给 Zotero/EndNote 读入。"""
    path = export_refs(ctx, run_id, body.format, body.keys)
    rel = path.resolve().relative_to(ctx.library.root.resolve()).as_posix()
    return ExportRefsResult(
        run_id=run_id,
        format=body.format,
        path=rel,
        url="/api/v1/exports/" + quote(rel.removeprefix("exports/")),
    )


@router.get("/discovery/watermarks", response_model=list[Watermark])
def list_watermarks(ctx: CtxDep) -> list[Watermark]:
    return svc.watermarks(ctx)


@router.put("/discovery/watermarks/{field}", response_model=WatermarkPlan | Watermark)
def put_watermark(field: str, body: WatermarkBody, ctx: CtxDep) -> WatermarkPlan | Watermark:
    if body.apply:
        return svc.apply_set_watermark(ctx, field, body.last_scanned, body.note)
    return svc.plan_set_watermark(ctx, field, body.last_scanned, body.note)
