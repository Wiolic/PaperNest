"""全进程一把 Word 锁（规格 10 第 4.3 节）：同步请求最多等 5 秒，com 层与自动建议写入阶段共用。"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from papernest.core.errors import ErrorCode, PaperNestError

WORD_LOCK = threading.Lock()
LOCK_TIMEOUT = 5.0


@contextmanager
def word_lock(timeout: float | None = None) -> Iterator[None]:
    got = WORD_LOCK.acquire(timeout=LOCK_TIMEOUT if timeout is None else timeout)
    if not got:
        # 阶段 10 第 6 段验收：Word 开着模态对话框时，状态轮询卡在 COM 调用里占着锁，
        # 用户先看到的是这句，所以要点出对话框这个最常见的原因
        raise PaperNestError(
            ErrorCode.LOCKED,
            "Word 正忙（可能开着对话框，或在处理另一项操作），请关掉 Word 里的对话框后再试",
        )
    try:
        yield
    finally:
        WORD_LOCK.release()
