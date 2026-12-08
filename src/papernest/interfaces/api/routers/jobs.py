"""任务：列表、查看、取消、续跑、日志、事件流。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, Response
from fastapi.responses import StreamingResponse

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import JobLogLine, JobRecord, JobStatus
from papernest.interfaces.api import sse
from papernest.interfaces.api.deps import CtxDep, RunnerDep
from papernest.interfaces.api.schemas import JobAccepted
from papernest.services import jobs as jobs_service
from papernest.services.acquire_assist import AssistLive
from papernest.services.job_kinds import ensure_registered
from papernest.services.jobs import CancelResult

ensure_registered()  # 续跑与提交按种类名查注册表：所有任务种类的服务模块都得已被 import

router = APIRouter(tags=["jobs"])


class JobView(JobRecord):
    """REST 里的任务记录：`live` 声明已知变体（目前只有协助下载），让生成的类型可按 kind 收窄；
    其余种类以后写快照时落到泛型对象。"""

    live: AssistLive | dict[str, Any] | None = None


@router.get("/jobs", response_model=list[JobView])
def list_jobs(
    ctx: CtxDep,
    status: Annotated[list[JobStatus] | None, Query(description="可重复；任一命中即返回")] = None,
    kind: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> list[JobView]:
    rows = jobs_service.list_jobs(ctx, status=status, kind=kind, limit=limit)
    return [JobView.model_validate(r.model_dump()) for r in rows]


@router.get("/jobs/{job_id}", response_model=JobView)
def show_job(job_id: str, ctx: CtxDep) -> JobView:
    return JobView.model_validate(jobs_service.get_job(ctx, job_id).model_dump())


@router.post("/jobs/{job_id}/cancel", response_model=CancelResult, status_code=202)
def cancel_job(job_id: str, ctx: CtxDep) -> CancelResult:
    # 走 state 里的取消请求，不用 JobRunner.cancel：对任何进程里的任务都有效
    return jobs_service.cancel_job(ctx, job_id)


@router.post("/jobs/{job_id}/resume", response_model=JobAccepted, status_code=202)
def resume_job(job_id: str, ctx: CtxDep, runner: RunnerDep, response: Response) -> JobAccepted:
    kind, params = jobs_service.resume_params(ctx.state, job_id)
    new_id = runner.submit(kind, params)
    response.headers["Location"] = f"/api/v1/jobs/{new_id}"
    return JobAccepted(job_id=new_id)


@router.get("/jobs/{job_id}/logs", response_model=list[JobLogLine])
def job_logs(job_id: str, ctx: CtxDep, after: Annotated[int, Query(ge=0)] = 0) -> list[JobLogLine]:
    return jobs_service.job_logs(ctx, job_id, after)


@router.get("/jobs/{job_id}/events", response_class=StreamingResponse, response_model=None)
def job_events(
    job_id: str,
    ctx: CtxDep,
    after: Annotated[int | None, Query(ge=0, description="只推 seq 大于此值的日志")] = None,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    jobs_service.get_job(ctx, job_id)  # 开流之前判断：不存在就是普通 JSON 404
    start = after
    if start is None:
        try:
            start = max(int(last_event_id), 0) if last_event_id else 0
        except ValueError:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, "Last-Event-ID 须为整数（日志 seq）"
            ) from None
    return StreamingResponse(
        sse.job_events(ctx, job_id, start),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
