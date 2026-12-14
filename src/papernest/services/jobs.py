"""任务框架：JobHandle 协议、NullJob/ConsoleJob、基于 state 的实现与执行器（规格 05 第 2 节）。"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import sys
import threading
import time
import traceback
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass
from types import FrameType, TracebackType
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from papernest.adapters.base import cancel_check
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import JobLogLine, JobRecord, State
from papernest.services.context import ServiceContext

PROGRESS_MIN_INTERVAL = 0.5  # 同一任务两次写 state 的最小间隔（秒）
LIVE_MIN_INTERVAL = 1.0  # 同一任务两次写 live 快照的最小间隔（秒）
HEARTBEAT_INTERVAL = 10.0
CANCEL_POLL_INTERVAL = 0.5  # 轮询 state 里跨进程取消请求的最小间隔（秒）
RESUMED_FROM = "resumed_from"


class JobHandle(Protocol):
    job_id: str | None

    def progress(self, done: int, total: int, message: str = "") -> None: ...

    def log(self, text: str) -> None: ...

    def check_cancelled(self) -> None:
        """已取消则抛 PaperNestError(CANCELLED)。"""
        ...

    def snapshot(self, data: dict[str, Any]) -> None:
        """写任务的结构化实时状态（给界面看；不得含令牌、cookie、带查询串的 URL）。"""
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

    def snapshot(self, data: dict[str, Any]) -> None:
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

    def snapshot(self, data: dict[str, Any]) -> None:
        return None  # 终端不展示结构化快照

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


# ---- 密钥清洗：写进 state 的 error 与日志之前一律过一遍 ----

_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=\-]{8,}"),
    re.compile(
        r"""(?i)((?:api[_-]?key|token|secret|password|authorization)["']?\s*[:=]\s*["']?)"""
        r"""[^\s"',;]{4,}"""
    ),
)
_SECRET_ENV_VARS = ("PAPERNEST_LLM_API_KEY",)


def _known_secrets() -> list[str]:
    values = [os.environ.get(n, "") for n in _SECRET_ENV_VARS]
    return [v for v in values if len(v) >= 6]


def scrub_text(text: str) -> str:
    for secret in _known_secrets():
        text = text.replace(secret, "***")
    text = _SECRET_PATTERNS[0].sub("***", text)
    text = _SECRET_PATTERNS[1].sub("Bearer ***", text)
    return _SECRET_PATTERNS[2].sub(r"\1***", text)


def scrub(value: Any) -> Any:
    """递归清洗 str / dict / list 里的疑似密钥。"""
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [scrub(v) for v in value]
    return value


# ---- 基于 state 的 JobHandle ----


class StateJob:
    """把进度、日志、心跳写进 state.db 的任务句柄；线程安全。

    progress 合并写入：两次写 state 至少间隔 `min_interval`，最后一次由 `flush` 保证写入。
    """

    def __init__(
        self,
        state: State,
        job_id: str,
        *,
        cancel_event: threading.Event | None = None,
        mirror: JobHandle | None = None,
        min_interval: float = PROGRESS_MIN_INTERVAL,
        heartbeat_interval: float = HEARTBEAT_INTERVAL,
        live_min_interval: float = LIVE_MIN_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.job_id: str | None = job_id
        self._state = state
        self._cancel = cancel_event or threading.Event()
        self._mirror = mirror
        self._min_interval = min_interval
        self._heartbeat_interval = heartbeat_interval
        self._clock = clock
        self._lock = threading.Lock()
        self._last_write: float | None = None
        self._last_cancel_poll: float | None = None
        self._pending: tuple[int, int, str] | None = None
        self._live_min_interval = live_min_interval
        self._live_pending: dict[str, Any] | None = None
        self._last_live_write: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- 协议 ----

    def progress(self, done: int, total: int, message: str = "") -> None:
        if self._mirror is not None:
            self._mirror.progress(done, total, message)
        with self._lock:
            self._pending = (done, total, scrub_text(message))
            now = self._clock()
            if (
                self._last_write is None
                or now - self._last_write >= self._min_interval
                or (total > 0 and done >= total)
            ):
                self._write_pending(now)

    def snapshot(self, data: dict[str, Any]) -> None:
        """节流写 live_json：两次写至少间隔 live_min_interval，最后一次由 flush 保证写入。"""
        if self._mirror is not None:
            self._mirror.snapshot(data)
        with self._lock:
            self._live_pending = scrub(data)
            now = self._clock()
            if (
                self._last_live_write is None
                or now - self._last_live_write >= self._live_min_interval
            ):
                self._write_live(now)

    def log(self, text: str) -> None:
        text = scrub_text(text)
        if self._mirror is not None:
            self._mirror.log(text)
        self._state.job_log(self.job_id or "", text)

    def check_cancelled(self) -> None:
        if not self._cancel.is_set() and self._cancel_requested_in_state():
            self._cancel.set()
        if self._cancel.is_set():
            raise PaperNestError(ErrorCode.CANCELLED, "已取消")
        if self._mirror is not None:
            self._mirror.check_cancelled()

    # ---- 内部 ----

    def _cancel_requested_in_state(self) -> bool:
        """其他进程（`job cancel`、API）写下的取消请求；限频读取，免得每个检查点都查库。"""
        if self.job_id is None:
            return False
        now = self._clock()
        if (
            self._last_cancel_poll is not None
            and now - self._last_cancel_poll < CANCEL_POLL_INTERVAL
        ):
            return False
        self._last_cancel_poll = now
        return self._state.job_cancel_requested(self.job_id)

    def _write_pending(self, now: float) -> None:
        if self._pending is None or self.job_id is None:
            return
        done, total, message = self._pending
        self._pending = None
        self._last_write = now
        self._state.job_update(
            self.job_id, progress_done=done, progress_total=total, message=message
        )

    def _write_live(self, now: float) -> None:
        if self._live_pending is None or self.job_id is None:
            return
        live = self._live_pending
        self._live_pending = None
        self._last_live_write = now
        self._state.job_update(self.job_id, live=live)

    def flush(self) -> None:
        """把还没写进 state 的最后一次进度与快照写出去。"""
        with self._lock:
            now = self._clock()
            self._write_pending(now)
            self._write_live(now)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._beat, name=f"job-heartbeat-{self.job_id}", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _beat(self) -> None:
        while not self._stop.wait(self._heartbeat_interval):
            # 节流留下的最后一次进度与快照：之后没有新事件（如整批暂停后扩展不再来）也要写出去
            with contextlib.suppress(Exception):
                self.flush()
            with contextlib.suppress(Exception):
                self._state.job_heartbeat(self.job_id or "")


# ---- 任务种类注册 ----


@dataclass(frozen=True)
class JobKind:
    name: str
    params_model: type[BaseModel]
    fn: Callable[[ServiceContext, Any, JobHandle], BaseModel]
    resumable: bool


_REGISTRY: dict[str, JobKind] = {}


def register(kind: JobKind) -> None:
    """登记任务种类；同名重复登记会覆盖（模块重载与测试方便）。"""
    _REGISTRY[kind.name] = kind


def get_kind(name: str) -> JobKind:
    try:
        return _REGISTRY[name]
    except KeyError:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"未知的任务种类：{name}", {"kind": name}
        ) from None


def _validate_params(kind: JobKind, params: dict[str, Any]) -> BaseModel:
    clean = {k: v for k, v in params.items() if k != RESUMED_FROM}
    try:
        return kind.params_model.model_validate(clean)
    except ValidationError as e:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"任务参数不合法（{kind.name}）：{e.error_count()} 处错误",
            {"kind": kind.name, "errors": scrub(e.errors(include_url=False, include_input=False))},
        ) from e


def _error_dict(e: PaperNestError) -> dict[str, Any]:
    return {
        "code": e.code,
        "message": scrub_text(e.message),
        "details": scrub(_jsonable(e.details)),
    }


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def _execute(
    ctx: ServiceContext,
    record: JobRecord,
    *,
    cancel_event: threading.Event,
    mirror: JobHandle | None = None,
    min_interval: float = PROGRESS_MIN_INTERVAL,
    heartbeat_interval: float = HEARTBEAT_INTERVAL,
) -> None:
    """在当前线程里把一个已建好的任务从 queued 跑到终态（状态写进 ctx.state）。"""
    state = ctx.state
    try:
        state.job_update(record.id, status="running")
    except PaperNestError as e:
        if e.code == ErrorCode.INVALID_ARGUMENT:
            return  # 排队时已被取消或标为中断
        raise
    handle = StateJob(
        state,
        record.id,
        cancel_event=cancel_event,
        mirror=mirror,
        min_interval=min_interval,
        heartbeat_interval=heartbeat_interval,
    )
    handle.start()
    final: dict[str, Any]
    try:
        kind = get_kind(record.kind)
        params = _validate_params(kind, record.params)
        handle.check_cancelled()
        token = cancel_check.set(handle.check_cancelled)
        try:
            result = kind.fn(ctx, params, handle)
        finally:
            cancel_check.reset(token)
        final = {"status": "succeeded", "result": result.model_dump(mode="json")}
    except PaperNestError as e:
        if e.code == ErrorCode.CANCELLED:
            final = {"status": "cancelled", "message": "已取消"}
        else:
            final = {"status": "failed", "error": _error_dict(e)}
    except Exception as e:  # noqa: BLE001 - 任何异常都要落到任务状态里
        with contextlib.suppress(Exception):
            handle.log(traceback.format_exc())
        final = {
            "status": "failed",
            "error": {
                "code": ErrorCode.INTERNAL.value,
                "message": scrub_text(f"{type(e).__name__}: {e}"),
                "details": {},
            },
        }
    finally:
        handle.stop()
    try:
        handle.flush()
        state.job_update(record.id, **final)
    except PaperNestError as e:
        if e.code != ErrorCode.INVALID_ARGUMENT:
            raise
        # 任务已被别处标成终态（如 mark_stale_jobs_interrupted）：以那边为准


# 工作线程里正在执行任务的 JobRunner；入口层的包装任务据此在任务完成时再提交后续任务
# （如下载完成后提交入库）。服务层自己不依赖执行器，前台运行时为 None。
_CURRENT_RUNNER: ContextVar[JobRunner | None] = ContextVar("papernest_current_runner", default=None)


def current_runner() -> JobRunner | None:
    return _CURRENT_RUNNER.get()


class JobRunner:
    """后台执行器：API 进程里一个实例（阶段 6 使用）。

    runner 自己持有一个"控制用"的 ServiceContext 操作任务表；每个任务在工作线程里
    另开一个 ServiceContext（独立的 SQLite 连接），结束时关闭。
    """

    def __init__(
        self,
        ctx_factory: Callable[[], ServiceContext],
        max_workers: int = 2,
        *,
        heartbeat_interval: float = HEARTBEAT_INTERVAL,
    ) -> None:
        self._factory = ctx_factory
        self._heartbeat_interval = heartbeat_interval
        self._control = ctx_factory()
        self._control.state.mark_stale_jobs_interrupted()
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="papernest-job")
        self._lock = threading.Lock()
        self._events: dict[str, threading.Event] = {}
        self._queued: set[str] = set()
        self._stop = threading.Event()
        self._beat_thread = threading.Thread(target=self._beat_queued, daemon=True)
        self._beat_thread.start()

    @property
    def state(self) -> State:
        return self._control.state

    def submit(self, kind: str, params: dict[str, Any]) -> str:
        k = get_kind(kind)
        validated = _validate_params(k, params)
        stored = validated.model_dump(mode="json")
        if RESUMED_FROM in params:
            stored[RESUMED_FROM] = params[RESUMED_FROM]
        record = self.state.job_create(kind, stored)
        event = threading.Event()
        with self._lock:
            self._events[record.id] = event
            self._queued.add(record.id)
        self._pool.submit(self._run, record, event)
        return record.id

    def cancel(self, job_id: str) -> None:
        record = self.state.job_get(job_id)
        if record is None:
            raise PaperNestError(ErrorCode.JOB_NOT_FOUND, f"找不到任务：{job_id}", {"id": job_id})
        if record.status not in ("queued", "running"):
            return
        with self._lock:
            event = self._events.get(job_id)
        if event is None:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                "该任务不是由当前进程启动的，无法取消。",
                {"id": job_id},
            )
        event.set()
        if record.status == "queued":
            try:
                self.state.job_update(job_id, status="cancelled", message="已取消")
            except PaperNestError as e:
                if e.code != ErrorCode.INVALID_ARGUMENT:
                    raise
                # 刚好开始运行：取消标志会在下一个 check_cancelled 处生效

    def resume(self, job_id: str) -> str:
        kind, params = resume_params(self.state, job_id)
        return self.submit(kind, params)

    def shutdown(self, wait: bool) -> None:
        if not wait:
            with self._lock:
                events = list(self._events.values())
            for ev in events:
                ev.set()
        self._stop.set()
        self._pool.shutdown(wait=wait, cancel_futures=not wait)
        self._beat_thread.join(timeout=5)
        self._control.close()

    # ---- 内部 ----

    def _run(self, record: JobRecord, event: threading.Event) -> None:
        with self._lock:
            self._queued.discard(record.id)
        ctx: ServiceContext | None = None
        token = _CURRENT_RUNNER.set(self)
        try:
            if event.is_set():
                # 排队时就被取消：cancel() 已写了状态，这里不再启动
                return
            ctx = self._factory()
            _execute(ctx, record, cancel_event=event, heartbeat_interval=self._heartbeat_interval)
        finally:
            _CURRENT_RUNNER.reset(token)
            if ctx is not None:
                ctx.close()
            with self._lock:
                self._events.pop(record.id, None)

    def _beat_queued(self) -> None:
        # 排队中的任务没有自己的心跳线程；在这里代刷，免得被误判为中断
        while not self._stop.wait(self._heartbeat_interval):
            with self._lock:
                ids = list(self._queued)
            for job_id in ids:
                with contextlib.suppress(Exception):
                    self.state.job_heartbeat(job_id)


def resume_params(state: State, job_id: str) -> tuple[str, dict[str, Any]]:
    """续跑所需的 (任务种类, 参数)：只有中断、失败或已取消、且种类支持续跑的任务可以续。"""
    state.mark_stale_jobs_interrupted()
    record = state.job_get(job_id)
    if record is None:
        raise PaperNestError(ErrorCode.JOB_NOT_FOUND, f"找不到任务：{job_id}", {"id": job_id})
    kind = get_kind(record.kind)
    if not kind.resumable:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"任务种类 {record.kind} 不支持续跑", {"id": job_id}
        )
    if record.status not in ("interrupted", "failed", "cancelled"):
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"只有中断、失败或已取消的任务可以续跑（当前：{record.status}）",
            {"id": job_id, "status": record.status},
        )
    params = {k: v for k, v in record.params.items() if k != RESUMED_FROM}
    params[RESUMED_FROM] = job_id
    return record.kind, params


def run_foreground(
    ctx: ServiceContext, kind: str, params: dict[str, Any], *, console: bool
) -> JobRecord:
    """CLI 用：在当前线程执行任务，进度打到 stderr（console=False 时静默）。

    Ctrl+C 设置取消标志，任务在下一个 check_cancelled 处退出，状态为 cancelled。
    """
    state = ctx.state
    state.mark_stale_jobs_interrupted()
    k = get_kind(kind)
    validated = _validate_params(k, params)
    stored = validated.model_dump(mode="json")
    if RESUMED_FROM in params:
        stored[RESUMED_FROM] = params[RESUMED_FROM]
    record = state.job_create(kind, stored)
    with ConsoleJob(quiet=not console) as console_job:
        _execute(ctx, record, cancel_event=threading.Event(), mirror=console_job)
    final = state.job_get(record.id)
    assert final is not None
    return final


# ---- 任务查询与取消（入口层共用的薄服务） ----


class CancelResult(BaseModel):
    job: JobRecord
    requested: bool  # 本次是否新写了取消请求；任务已结束时为 False
    message: str


def list_jobs(
    ctx: ServiceContext,
    *,
    status: str | Sequence[str] | None = None,
    kind: str | None = None,
    limit: int = 50,
) -> list[JobRecord]:
    ctx.state.mark_stale_jobs_interrupted()
    return ctx.state.job_list(status=status, kind=kind, limit=limit)  # type: ignore[arg-type]


def active_jobs(ctx: ServiceContext) -> list[JobRecord]:
    """排队中或运行中的任务（切换库前据此判断是否有活要干）。"""
    return list_jobs(ctx, status="queued") + list_jobs(ctx, status="running")


def get_job(ctx: ServiceContext, job_id: str) -> JobRecord:
    ctx.state.mark_stale_jobs_interrupted()
    rec = ctx.state.job_get(job_id)
    if rec is None:
        raise PaperNestError(ErrorCode.JOB_NOT_FOUND, f"找不到任务：{job_id}", {"id": job_id})
    return rec


def job_logs(ctx: ServiceContext, job_id: str, after_seq: int = 0) -> list[JobLogLine]:
    get_job(ctx, job_id)
    return ctx.state.job_logs(job_id, after_seq)


def cancel_job(ctx: ServiceContext, job_id: str) -> CancelResult:
    """请求取消任务。任何进程里运行的任务都适用：请求写进 state，任务在下一个检查点退出。

    已在终态的任务不报错，原样返回现状（requested=False）。
    """
    rec = get_job(ctx, job_id)
    if rec.status not in ("queued", "running"):
        return CancelResult(
            job=rec, requested=False, message=f"任务已结束（{rec.status}），无需取消。"
        )
    ctx.state.job_request_cancel(job_id)
    return CancelResult(job=rec, requested=True, message="已请求取消，任务将在下一个检查点停止。")
