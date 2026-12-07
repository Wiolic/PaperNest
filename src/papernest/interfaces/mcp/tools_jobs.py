"""任务工具：列表、查看、取消、续跑、等待。

这里不用 `from __future__ import annotations`：SDK 靠函数签名生成参数 schema。
"""

import time
from typing import Annotated, Any

import anyio
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from papernest.core.state import JobStatus
from papernest.interfaces.mcp.results import run
from papernest.services import jobs as jobs_service
from papernest.services.context import ServiceContext
from papernest.services.job_kinds import ensure_registered
from papernest.services.jobs import JobRunner

ensure_registered()  # job_resume 按种类名查注册表：所有任务种类的服务模块都得已被 import

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
MAX_WAIT_SECONDS = 300.0
POLL_INTERVAL = 0.25
TERMINAL = ("succeeded", "failed", "cancelled", "interrupted")


def snapshot(ctx: ServiceContext, job_id: str, log_after: int) -> dict[str, Any]:
    """一次取任务当前状态、进度、log_after 之后的日志；终态时带上结果或错误。"""
    rec = jobs_service.get_job(ctx, job_id)
    logs = jobs_service.job_logs(ctx, job_id, log_after)
    finished = rec.status in TERMINAL
    return {
        "job_id": rec.id,
        "kind": rec.kind,
        "status": rec.status,
        "finished": finished,
        "progress": {
            "done": rec.progress_done,
            "total": rec.progress_total,
            "message": rec.message,
        },
        "live": rec.live,
        "logs": [line.model_dump(mode="json") for line in logs],
        "next_log_after": logs[-1].seq if logs else log_after,
        "result": rec.result if finished else None,
        "error": rec.error if finished else None,
    }


def register(server: MCPServer, ctx: ServiceContext, runner: JobRunner) -> None:
    @server.tool(annotations=READ_ONLY)
    def job_list(
        status: JobStatus | None = None,
        kind: str | None = None,
        limit: Annotated[int, Field(ge=1, le=500)] = 50,
    ) -> CallToolResult:
        """列出后台任务（最近的在前）。只读。"""
        return run(lambda: jobs_service.list_jobs(ctx, status=status, kind=kind, limit=limit))

    @server.tool(annotations=READ_ONLY)
    def job_show(
        job_id: str, log_after: Annotated[int, Field(ge=0)] | None = None
    ) -> CallToolResult:
        """查看一个任务的状态、进度与结果。只读。

        给出 log_after（日志 seq，0 为全部）时，另返回该 seq 之后的日志。
        """

        def body() -> dict[str, Any]:
            rec = jobs_service.get_job(ctx, job_id)
            out: dict[str, Any] = {"job": rec.model_dump(mode="json")}
            if log_after is not None:
                logs = jobs_service.job_logs(ctx, job_id, log_after)
                out["logs"] = [line.model_dump(mode="json") for line in logs]
            return out

        return run(body)

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True))
    def job_cancel(job_id: str, apply: bool = False) -> CallToolResult:
        """取消排队中或运行中的任务；任务在下一个检查点停止，之后可用 job_resume 续跑。

        apply 缺省 false：只说明该任务当前能否取消，不改任何东西；apply=true 才发出取消请求。
        """

        def body() -> dict[str, Any]:
            if apply:
                res = jobs_service.cancel_job(ctx, job_id)
                return {"applied": True, **res.model_dump(mode="json")}
            rec = jobs_service.get_job(ctx, job_id)
            can = rec.status in ("queued", "running")
            return {
                "applied": False,
                "job": rec.model_dump(mode="json"),
                "can_cancel": can,
                "message": "可以取消" if can else f"任务已结束（{rec.status}），无需取消。",
            }

        return run(body)

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False))
    def job_resume(job_id: str) -> CallToolResult:
        """续跑一个中断、失败或已取消的任务：以同样的参数提交新任务，返回 {job_id, status}。

        已处理过的文件会按台账跳过。之后用 job_wait 等待。
        """

        def body() -> dict[str, Any]:
            kind, params = jobs_service.resume_params(ctx.state, job_id)
            new_id = runner.submit(kind, params)
            return {"job_id": new_id, "status": "queued", "resumed_from": job_id}

        return run(body)

    @server.tool(annotations=READ_ONLY)
    async def job_wait(
        job_id: str,
        timeout_seconds: float = 60,
        log_after: Annotated[int, Field(ge=0)] = 0,
    ) -> CallToolResult:
        """等待任务到终态或超时，然后返回当前状态、进度、log_after 之后的日志与终态结果。只读。

        timeout_seconds 缺省 60，上限 300。超时（timed_out=true）不代表失败：任务仍在跑，
        用返回的 next_log_after 作为下次的 log_after 再调用即可。
        终态为 succeeded、failed、cancelled、interrupted。
        """
        timeout = min(max(float(timeout_seconds), 0.0), MAX_WAIT_SECONDS)
        deadline = time.monotonic() + timeout

        def poll() -> CallToolResult | dict[str, Any]:
            result = run(lambda: snapshot(ctx, job_id, log_after))
            if result.is_error:
                return result
            return dict(result.structured_content)

        while True:
            snap = await anyio.to_thread.run_sync(poll)
            if isinstance(snap, CallToolResult):
                return snap
            if snap["finished"] or time.monotonic() >= deadline:
                return run(lambda s=snap: {**s, "timed_out": not s["finished"]})
            await anyio.sleep(POLL_INTERVAL)
