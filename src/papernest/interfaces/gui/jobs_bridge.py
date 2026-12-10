"""任务桥：定时在工作线程里读任务表，把结果用信号交给侧栏任务卡与任务对话框。

空闲时每秒一次；有排队或运行中的任务时 300ms 一次（规格 10c 第 4 节）。
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer, Signal

from papernest.core.state import JobRecord
from papernest.interfaces.gui.worker import run_in_thread
from papernest.services import jobs
from papernest.services.context import ServiceContext

IDLE_MS = 1000
BUSY_MS = 300
RECENT_LIMIT = 50


class JobsSnapshot:
    """一次轮询的结果：活跃任务（排队 + 运行）与最近任务（给任务对话框）。"""

    def __init__(self, active: list[JobRecord], recent: list[JobRecord]) -> None:
        self.active = active
        self.recent = recent


def read_snapshot(ctx: ServiceContext) -> JobsSnapshot:
    active = jobs.active_jobs(ctx)
    recent = jobs.list_jobs(ctx, limit=RECENT_LIMIT)
    return JobsSnapshot(active, recent)


class JobsBridge(QObject):
    updated = Signal(object)  # JobsSnapshot

    def __init__(
        self,
        ctx_getter: Callable[[], ServiceContext | None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx_getter = ctx_getter
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.poll)
        self._inflight = False
        self._stopped = False
        self.last: JobsSnapshot | None = None

    def start(self) -> None:
        self._stopped = False
        self.poll()

    def stop(self) -> None:
        self._stopped = True
        self._timer.stop()

    def poll(self) -> None:
        if self._inflight or self._stopped:
            return
        ctx = self._ctx_getter()
        if ctx is None:
            self._schedule(IDLE_MS)
            return
        self._inflight = True
        run_in_thread(lambda: read_snapshot(ctx), self._on_done, self._on_error)

    def _on_done(self, snap: object) -> None:
        self._inflight = False
        assert isinstance(snap, JobsSnapshot)
        self.last = snap
        self.updated.emit(snap)
        self._schedule(BUSY_MS if snap.active else IDLE_MS)

    def _on_error(self, _exc: BaseException) -> None:
        # 读任务表失败（库刚关闭、被锁）不打扰用户，下次再试
        self._inflight = False
        self._schedule(IDLE_MS)

    def _schedule(self, ms: int) -> None:
        if not self._stopped:
            self._timer.start(ms)
