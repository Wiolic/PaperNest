"""任务句柄协议与两个同步实现；后台执行器留给阶段 5（规格 04 第 7.3 节）。"""

from __future__ import annotations

import signal
import sys
import threading
from types import FrameType, TracebackType
from typing import Protocol

from papernest.core.errors import ErrorCode, PaperNestError


class JobHandle(Protocol):
    job_id: str | None

    def progress(self, done: int, total: int, message: str = "") -> None: ...

    def log(self, text: str) -> None: ...

    def check_cancelled(self) -> None:
        """已取消则抛 PaperNestError(CANCELLED)。"""
        ...


class NullJob:
    """什么都不做，测试与小操作用。"""

    job_id: str | None = None

    def progress(self, done: int, total: int, message: str = "") -> None:
        return None

    def log(self, text: str) -> None:
        return None

    def check_cancelled(self) -> None:
        return None


class ConsoleJob:
    """进度与日志打到 stderr；`quiet`（--json）时静默；Ctrl+C 设置取消标志。

    作为上下文管理器使用时才接管 SIGINT（只在主线程里生效）。
    """

    job_id: str | None = None

    def __init__(self, *, quiet: bool = False) -> None:
        self.quiet = quiet
        self._cancelled = threading.Event()
        self._old_handler: object = None
        self._installed = False

    def _emit(self, text: str) -> None:
        if not self.quiet:
            print(text, file=sys.stderr, flush=True)

    def progress(self, done: int, total: int, message: str = "") -> None:
        self._emit(f"[{done}/{total}] {message}".rstrip())

    def log(self, text: str) -> None:
        self._emit(text)

    def cancel(self) -> None:
        self._cancelled.set()

    def check_cancelled(self) -> None:
        if self._cancelled.is_set():
            raise PaperNestError(ErrorCode.CANCELLED, "已取消")

    # ---- Ctrl+C ----

    def _on_sigint(self, signum: int, frame: FrameType | None) -> None:
        self._cancelled.set()
        self._emit("收到中断，正在取消（完成当前一步后停止）…")

    def __enter__(self) -> ConsoleJob:
        if threading.current_thread() is threading.main_thread():
            self._old_handler = signal.signal(signal.SIGINT, self._on_sigint)
            self._installed = True
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._installed:
            signal.signal(signal.SIGINT, self._old_handler)  # type: ignore[arg-type]
            self._installed = False
