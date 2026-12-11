"""在工作线程里调服务，结果用信号送回主线程（主线程不做文件、索引、网络、COM）。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

_log = logging.getLogger(__name__)


class _Signals(QObject):
    done = Signal(object)
    error = Signal(object)


class _Task(QRunnable):
    def __init__(self, fn: Callable[[], Any], signals: _Signals) -> None:
        super().__init__()
        self._fn = fn
        self.signals = signals
        self.setAutoDelete(True)

    @Slot()
    def run(self) -> None:
        try:
            result = self._fn()
        except BaseException as e:  # noqa: BLE001 - 一律交回主线程显示
            self.signals.error.emit(e)
            return
        self.signals.done.emit(result)


# 信号对象要活到槽被调用；跑完后再放
_alive: set[_Signals] = set()


def run_in_thread(
    fn: Callable[[], Any],
    on_done: Callable[[Any], None] | None = None,
    on_error: Callable[[BaseException], None] | None = None,
    *,
    pool: QThreadPool | None = None,
) -> None:
    """fn 在线程池里执行；on_done/on_error 在主线程（信号的接收线程）里被调用。"""
    signals = _Signals()
    _alive.add(signals)

    def finished_ok(result: object) -> None:
        _alive.discard(signals)
        if on_done is not None:
            on_done(result)

    def finished_err(exc: object) -> None:
        _alive.discard(signals)
        if on_error is not None:
            assert isinstance(exc, BaseException)
            on_error(exc)
        else:
            _log.error("后台操作出错", exc_info=exc if isinstance(exc, BaseException) else None)

    signals.done.connect(finished_ok)
    signals.error.connect(finished_err)
    (pool or QThreadPool.globalInstance()).start(_Task(fn, signals))


def serial_pool(parent: QObject | None = None) -> QThreadPool:
    """只有一个线程的池：排进去的活按提交顺序一件件做（单篇编辑、Word 的 COM 调用）。"""
    pool = QThreadPool(parent)
    pool.setMaxThreadCount(1)
    return pool
