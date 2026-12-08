"""任务事件流（规格 06 第 3.3 节）：轮询 state，不在 JobRunner 里加订阅。"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any

import anyio

from papernest.core.state import JobRecord
from papernest.services import jobs as jobs_service
from papernest.services.context import ServiceContext

POLL_INTERVAL = 0.5  # 轮询 state 的间隔（秒）
PING_INTERVAL = 15.0  # 这么久没有任何输出就发一行注释保活（秒）
_TERMINAL = frozenset({"succeeded", "failed", "cancelled", "interrupted"})


def _frame(event: str, data: dict[str, Any], event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _progress(rec: JobRecord) -> tuple[int, int, str, str]:
    # 带上 status：queued→running 时进度没变，前端也要能收到
    return (rec.progress_done, rec.progress_total, rec.message, rec.status)


async def job_events(ctx: ServiceContext, job_id: str, after_seq: int) -> AsyncIterator[str]:
    """先发当前进度、live 快照与 after_seq 之后的日志，再每个轮询周期推增量，终态推 status 后结束。

    state 读取是同步的 sqlite 小查询（毫秒级），直接在事件循环里调；换线程反而让
    客户端断开时的取消更难收尾。客户端断开时 Starlette 会取消本生成器，finally 里无需清理。
    """
    last_seq = after_seq
    last_progress: tuple[int, int, str, str] | None = None
    last_live: dict[str, Any] | None = None  # 连接时 None：已有快照会先补发一次
    last_out = time.monotonic()
    while True:
        try:
            # 先读任务状态再读日志：终态一旦可见，之前写的日志必定已在库里
            rec = jobs_service.get_job(ctx, job_id)
            logs = ctx.state.job_logs(job_id, last_seq)
        except Exception:  # noqa: BLE001 - 库被切换/关闭后读不了：结束这条流
            return
        progress = _progress(rec)
        if progress != last_progress:
            last_progress = progress
            yield _frame(
                "progress",
                {
                    "done": progress[0],
                    "total": progress[1],
                    "message": progress[2],
                    "status": progress[3],
                },
            )
            last_out = time.monotonic()
        for line in logs:
            last_seq = line.seq
            yield _frame("log", {"seq": line.seq, "at": line.at, "text": line.text}, line.seq)
            last_out = time.monotonic()
        if rec.live is not None and rec.live != last_live:
            last_live = rec.live
            yield _frame("snapshot", rec.live)
            last_out = time.monotonic()
        if rec.status in _TERMINAL:
            yield _frame("status", {"status": rec.status, "result": rec.result, "error": rec.error})
            return
        if time.monotonic() - last_out >= PING_INTERVAL:
            yield ": ping\n\n"
            last_out = time.monotonic()
        await anyio.sleep(POLL_INTERVAL)
