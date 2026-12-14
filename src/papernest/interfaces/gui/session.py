"""GuiSession：界面进程持有的一个库的运行时（ServiceContext + JobRunner）。

ServiceContext 的 State 与 Index 连接带锁、允许跨线程；界面所有服务调用都在工作线程里做，
共享这一个上下文。任务在 JobRunner 的线程里各开自己的上下文。
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from papernest.core.index import SearchQuery
from papernest.core.state import JobRecord
from papernest.interfaces.shared import install_acquire_ingest
from papernest.services import jobs
from papernest.services import settings as settings_svc
from papernest.services.context import (
    AdapterMode,
    ServiceContext,
    remember_library,
    resolve_library_path,
)
from papernest.services.job_kinds import ensure_registered
from papernest.services.jobs import JobRunner

ensure_registered()  # 续跑与提交按种类名查注册表

_log = logging.getLogger(__name__)

# 启动画面上显示的步骤（规格 10c 第 4 节）
STEPS = ("读配置", "打开库", "检查索引", "准备界面")

Progress = Callable[[int, str], None]


def gui_library_path(explicit: Path | None) -> Path:
    """桌面程序打开哪个库：显式参数 → PAPERNEST_LIBRARY → 上次用的（最近列表里第一个还在的）
    → 用户配置 default_library。桌面程序要"下次打开还是上次那个库"；界面里建库、换库只记最近
    列表、不改 default_library（那是命令行的默认），所以在这里先看最近列表（10c 第 7 段验收）。
    """
    if explicit is not None or os.environ.get("PAPERNEST_LIBRARY"):
        return resolve_library_path(explicit)
    for r in settings_svc.recent_libraries():
        if r.exists:
            return Path(r.path)
    return resolve_library_path(None)


@dataclass
class GuiSession:
    path: Path
    ctx: ServiceContext
    runner: JobRunner
    paper_count: int = 0
    adapters: AdapterMode = "online"
    _closed: bool = field(default=False, repr=False)

    @property
    def library_name(self) -> str:
        return self.path.name

    @classmethod
    def open(
        cls,
        explicit: Path | None,
        *,
        adapters: AdapterMode = "online",
        progress: Progress | None = None,
    ) -> GuiSession:
        """在工作线程里调用：解析库路径、打开库、同步索引。"""
        report = progress or (lambda _i, _s: None)
        report(0, STEPS[0])
        path = gui_library_path(explicit)
        report(1, STEPS[1])

        def factory() -> ServiceContext:
            return ServiceContext.open(path, adapters=adapters)

        ctx = factory()
        try:
            report(2, STEPS[2])
            ctx.index.sync()
            count = ctx.index.search(SearchQuery(limit=1)).library_total
            # 协助下载/OA 下载接住后自动提交入库（REST、MCP 同样装这一层；10e 验收发现界面漏了，
            # PDF 一直留在 inbox，"找 PDF"也就挂不回原条目）
            install_acquire_ingest()
            runner = JobRunner(factory)
        except BaseException:
            ctx.close()
            raise
        remember_library(path)
        report(3, STEPS[3])
        return cls(path=path, ctx=ctx, runner=runner, paper_count=count, adapters=adapters)

    def active_jobs(self) -> list[JobRecord]:
        return jobs.active_jobs(self.ctx)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.runner.shutdown(wait=False)
        finally:
            self.ctx.close()
