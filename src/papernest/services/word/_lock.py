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
        raise PaperNestError(ErrorCode.LOCKED, "Word 正在处理另一项操作，请稍后再试")
    try:
        yield
    finally:
        WORD_LOCK.release()
