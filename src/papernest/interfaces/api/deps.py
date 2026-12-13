"""请求依赖与进程内运行时（一个 ServiceContext + 一个 JobRunner）的管理。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Annotated

from fastapi import Depends
from starlette.requests import Request

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.api import security
from papernest.services import jobs
from papernest.services.context import AdapterMode, ServiceContext, remember_library
from papernest.services.jobs import JobRunner

# 切换库时串行化，避免两个请求同时替换运行时
_swap_lock = threading.Lock()


def build_runtime(path: Path, adapters: AdapterMode) -> tuple[ServiceContext, JobRunner]:
    def factory() -> ServiceContext:
        return ServiceContext.open(path, adapters=adapters)

    ctx = factory()
    try:
        return ctx, JobRunner(factory)
    except BaseException:
        ctx.close()
        raise


def swap_library(request: Request, path: Path, *, force: bool) -> ServiceContext:
    """关闭旧运行时、打开新库。有活跃任务且非 force 时报 locked；新库打不开时旧的保持不动。"""
    state = request.app.state
    with _swap_lock:
        old_ctx: ServiceContext = state.ctx
        old_runner: JobRunner = state.runner
        active = jobs.active_jobs(old_ctx)
        if active and not force:
            raise PaperNestError(
                ErrorCode.LOCKED,
                f"有 {len(active)} 个任务未结束；等它们结束，或用 force 强制切换",
                {"active_jobs": [j.id for j in active]},
            )
        new_ctx, new_runner = build_runtime(path, state.adapters)
        state.ctx, state.runner, state.library_path = new_ctx, new_runner, path
        old_runner.shutdown(wait=False)
        old_ctx.close()
    remember_library(path)
    return new_ctx


def get_ctx(request: Request) -> ServiceContext:
    ctx: ServiceContext = request.app.state.ctx
    ctx.reload_vocab_if_changed()
    return ctx


def get_runner(request: Request) -> JobRunner:
    runner: JobRunner = request.app.state.runner
    return runner


def require_token(request: Request) -> None:
    security.check_token(request, request.app.state.token)


CtxDep = Annotated[ServiceContext, Depends(get_ctx)]
RunnerDep = Annotated[JobRunner, Depends(get_runner)]
