"""state.db：不可重建的运行状态（DATA_MODEL 第 8 节）。

已实现建表与 ledger（含占用）、watermark、review、job_*、extract_cache、usage；wanted_* 只留接口。
SQLite 事务保证每次写入"要么旧版要么新版"（LEGACY：test_state_write_is_atomic）。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any, Literal, NoReturn, get_args

from pydantic import BaseModel, ConfigDict

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import Library

SCHEMA_VERSION = 3

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS jobs(
    id TEXT PRIMARY KEY, kind TEXT, params_json TEXT, status TEXT,
    progress_done INTEGER, progress_total INTEGER, message TEXT,
    result_json TEXT, error_json TEXT, created_at TEXT, started_at TEXT, finished_at TEXT,
    heartbeat_at TEXT);
CREATE TABLE IF NOT EXISTS job_logs(job_id TEXT, seq INTEGER, at TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS review_items(
    id TEXT PRIMARY KEY, kind TEXT, job_id TEXT, payload_json TEXT, status TEXT,
    decision_json TEXT, decided_by TEXT, created_at TEXT, decided_at TEXT);
CREATE TABLE IF NOT EXISTS ingest_ledger(
    sha256 TEXT PRIMARY KEY, original_name TEXT, outcome TEXT, citekey TEXT,
    detail TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS scan_watermarks(
    field TEXT PRIMARY KEY, last_scanned TEXT, history_json TEXT);
CREATE TABLE IF NOT EXISTS extract_cache(
    sha256 TEXT, prompt_version TEXT, model TEXT, result_json TEXT, at TEXT,
    PRIMARY KEY (sha256, prompt_version, model));
CREATE TABLE IF NOT EXISTS wanted(
    id TEXT PRIMARY KEY, doi TEXT, title TEXT, journal TEXT, year INTEGER, category TEXT,
    source_field TEXT, status TEXT, detail TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS llm_usage(
    at TEXT, job_id TEXT, tier TEXT, model TEXT,
    prompt_tokens INTEGER, completion_tokens INTEGER);
CREATE TABLE IF NOT EXISTS task_marks(
    task TEXT, citekey TEXT, input_hash TEXT, outcome TEXT, detail TEXT, at TEXT,
    PRIMARY KEY (task, citekey));
"""

LedgerOutcome = Literal[
    "ingested",
    "duplicate",
    "skipped",
    "excluded",
    "error",
    "pending_review",
    "in_progress",
]
ReviewKind = Literal[
    "duplicate",
    "doi_unverified",
    "si_pairing",
    "metadata_missing",
    "non_journal",
    "needs_ocr",
]
TaskName = Literal["performance", "regenerate"]
TaskOutcome = Literal["done", "empty", "error"]
ReviewStatus = Literal["open", "resolved", "dismissed"]
JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled", "interrupted"]

# 心跳超过这个时间没刷新的 queued/running 任务视为已中断（DATA_MODEL 第 8 节）
STALE_AFTER = timedelta(seconds=60)

_JOB_TERMINAL = frozenset({"succeeded", "failed", "cancelled", "interrupted"})
# interrupted 只由 mark_stale_jobs_interrupted 设置；queued 可直接 cancelled（排队中取消）
_JOB_TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"running", "cancelled"}),
    "running": frozenset({"succeeded", "failed", "cancelled"}),
}
_JOB_FIELDS = frozenset(
    {
        "status",
        "progress_done",
        "progress_total",
        "message",
        "result",
        "error",
        "started_at",
        "finished_at",
        "heartbeat_at",
    }
)

_LEDGER_OUTCOMES = frozenset(get_args(LedgerOutcome))
_REVIEW_KINDS = frozenset(get_args(ReviewKind))
_TASK_NAMES = frozenset(get_args(TaskName))
_TASK_OUTCOMES = frozenset(get_args(TaskOutcome))


def task_input_hash(text: str, prompt_version: str, model: str) -> str:
    """续跑标记的输入哈希：喂给 LLM 的文字 + PROMPT_VERSION + 模型名。"""
    h = hashlib.sha256()
    for part in (text, prompt_version, model):
        h.update(part.encode("utf-8"))
        h.update(b"\x00")  # 分隔符，避免拼接歧义
    return h.hexdigest()


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LedgerEntry(_Model):
    sha256: str
    original_name: str
    outcome: LedgerOutcome
    citekey: str | None = None
    detail: str | None = None
    at: str


class Watermark(_Model):
    field: str
    last_scanned: str | None
    history: list[dict[str, Any]]


class JobRecord(_Model):
    id: str
    kind: str
    params: dict[str, Any]
    status: JobStatus
    progress_done: int = 0
    progress_total: int = 0
    message: str = ""
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    heartbeat_at: str | None = None


class JobLogLine(_Model):
    seq: int
    at: str
    text: str


class UsageSummaryRow(_Model):
    tier: str
    model: str
    calls: int
    prompt_tokens: int
    completion_tokens: int


class ReviewItem(_Model):
    id: str
    kind: ReviewKind
    job_id: str | None = None
    payload: dict[str, Any]
    status: ReviewStatus
    decision: dict[str, Any] | None = None
    decided_by: str | None = None
    created_at: str
    decided_at: str | None = None


class TaskMark(_Model):
    task: str
    citekey: str
    input_hash: str
    outcome: str
    detail: str | None
    at: str


def _now() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def _bad(message: str, **details: Any) -> PaperNestError:
    return PaperNestError(ErrorCode.INVALID_ARGUMENT, message, details)


def _not_yet(name: str, stage: int) -> NoReturn:
    raise PaperNestError(
        ErrorCode.NOT_SUPPORTED, f"{name} 尚未实现（阶段 {stage}）", {"function": name}
    )


class State:
    """对 `.papernest/state.db` 的薄封装；连接带 RLock，可被多线程共用。"""

    def __init__(self, library: Library) -> None:
        self.library = library
        self.db_path = library.state_dir / "state.db"
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    # ---- 连接与建表 ----

    def _connect(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is not None:
                return self._conn
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            # 手动控制事务；timeout 让多进程同时写时排队而不是立刻报 locked
            conn = sqlite3.connect(
                self.db_path, timeout=30, check_same_thread=False, isolation_level=None
            )
            conn.row_factory = sqlite3.Row
            # 切换 WAL 与建表需要独占锁，多个连接同时首次打开时会立刻报 locked，故重试
            for attempt in range(50):
                try:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.executescript(_SCHEMA)
                    break
                except sqlite3.OperationalError:
                    if attempt == 49:
                        raise
                    time.sleep(0.05)
            row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if row is not None and int(row[0]) < SCHEMA_VERSION:
                self._upgrade(conn)
                row = (str(SCHEMA_VERSION),)
            if row is None:
                conn.execute(
                    "INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
            elif int(row[0]) > SCHEMA_VERSION:
                conn.close()
                raise PaperNestError(
                    ErrorCode.LIBRARY_FORMAT_TOO_NEW,
                    f"state.db 版本 {row[0]} 高于本软件支持的 {SCHEMA_VERSION}。",
                )
            self._conn = conn
            return conn

    @staticmethod
    def _upgrade(conn: sqlite3.Connection) -> None:
        """旧版 state.db 的纯增量升级（新表已由 _SCHEMA 补建，这里补列并记版本）。"""
        cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
        if "heartbeat_at" not in cols:
            try:
                conn.execute("ALTER TABLE jobs ADD COLUMN heartbeat_at TEXT")
            except sqlite3.OperationalError:
                # 另一个连接刚好先补了
                if "heartbeat_at" not in {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}:
                    raise
        conn.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(SCHEMA_VERSION),))

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def schema_version(self) -> int:
        with self._lock:
            row = (
                self._connect()
                .execute("SELECT value FROM meta WHERE key='schema_version'")
                .fetchone()
            )
            return int(row[0])

    @contextlib.contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._connect()
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    # ---- ingest_ledger（以源文件 sha256 为键） ----

    def ledger_get(self, sha256: str) -> LedgerEntry | None:
        with self._lock:
            row = (
                self._connect()
                .execute("SELECT * FROM ingest_ledger WHERE sha256=?", (sha256,))
                .fetchone()
            )
        return None if row is None else LedgerEntry.model_validate(dict(row))

    def ledger_put(
        self,
        sha256: str,
        original_name: str,
        outcome: LedgerOutcome,
        citekey: str | None = None,
        detail: str | None = None,
    ) -> LedgerEntry:
        """同一 sha256 再写即覆盖（重试、复核后结果会变）。"""
        if outcome not in _LEDGER_OUTCOMES:
            raise _bad(f"未知的台账结果：{outcome!r}", outcome=outcome)
        entry = LedgerEntry(
            sha256=sha256,
            original_name=original_name,
            outcome=outcome,
            citekey=citekey,
            detail=detail,
            at=_now(),
        )
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO ingest_ledger"
                "(sha256, original_name, outcome, citekey, detail, at) VALUES(?,?,?,?,?,?)",
                (
                    entry.sha256,
                    entry.original_name,
                    entry.outcome,
                    entry.citekey,
                    entry.detail,
                    entry.at,
                ),
            )
        return entry

    def ledger_restore(self, entry: LedgerEntry) -> None:
        """按原样写回一行（含原 at）；维护事务回滚时用，不是普通的记录入口。"""
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO ingest_ledger"
                "(sha256, original_name, outcome, citekey, detail, at) VALUES(?,?,?,?,?,?)",
                (
                    entry.sha256,
                    entry.original_name,
                    entry.outcome,
                    entry.citekey,
                    entry.detail,
                    entry.at,
                ),
            )

    def ledger_list(self, outcome: LedgerOutcome | None = None) -> list[LedgerEntry]:
        sql = "SELECT * FROM ingest_ledger"
        args: tuple[Any, ...] = ()
        if outcome is not None:
            sql += " WHERE outcome=?"
            args = (outcome,)
        with self._lock:
            rows = self._connect().execute(sql + " ORDER BY at, sha256", args).fetchall()
        return [LedgerEntry.model_validate(dict(r)) for r in rows]

    # ---- scan_watermarks ----

    def watermark_get(self, field: str) -> Watermark | None:
        with self._lock:
            row = (
                self._connect()
                .execute("SELECT * FROM scan_watermarks WHERE field=?", (field,))
                .fetchone()
            )
        if row is None:
            return None
        return Watermark(
            field=row["field"],
            last_scanned=row["last_scanned"],
            history=json.loads(row["history_json"] or "[]"),
        )

    def watermark_put(self, field: str, last_scanned: str, note: str | None = None) -> Watermark:
        """更新水位，并把上一个水位记进 history（读-改-写在同一事务内，不丢更新）。"""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT last_scanned, history_json FROM scan_watermarks WHERE field=?", (field,)
            ).fetchone()
            history: list[dict[str, Any]] = json.loads(row["history_json"] or "[]") if row else []
            if row is not None and row["last_scanned"] is not None:
                history.append(
                    {"last_scanned": row["last_scanned"], "replaced_at": _now(), "note": note}
                )
            conn.execute(
                "INSERT OR REPLACE INTO scan_watermarks(field, last_scanned, history_json) "
                "VALUES(?,?,?)",
                (field, last_scanned, json.dumps(history, ensure_ascii=False)),
            )
        return Watermark(field=field, last_scanned=last_scanned, history=history)

    def watermark_import(
        self, field: str, last_scanned: str | None, history: list[dict[str, Any]]
    ) -> Watermark:
        """整行导入（旧库迁移用）：history 原样存入，不像 watermark_put 那样追加一条。"""
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO scan_watermarks(field, last_scanned, history_json) "
                "VALUES(?,?,?)",
                (field, last_scanned, json.dumps(history, ensure_ascii=False)),
            )
        return Watermark(field=field, last_scanned=last_scanned, history=history)

    # ---- review_items ----

    def review_add(
        self,
        kind: ReviewKind,
        payload: dict[str, Any],
        job_id: str | None = None,
    ) -> ReviewItem:
        if kind not in _REVIEW_KINDS:
            raise _bad(f"未知的审核类型：{kind!r}", kind=kind)
        item = ReviewItem(
            id=uuid.uuid4().hex[:12],
            kind=kind,
            job_id=job_id,
            payload=payload,
            status="open",
            created_at=_now(),
        )
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO review_items(id, kind, job_id, payload_json, status, created_at) "
                "VALUES(?,?,?,?,?,?)",
                (
                    item.id,
                    item.kind,
                    item.job_id,
                    json.dumps(payload, ensure_ascii=False),
                    item.status,
                    item.created_at,
                ),
            )
        return item

    @staticmethod
    def _review_from_row(row: sqlite3.Row) -> ReviewItem:
        return ReviewItem(
            id=row["id"],
            kind=row["kind"],
            job_id=row["job_id"],
            payload=json.loads(row["payload_json"] or "{}"),
            status=row["status"],
            decision=json.loads(row["decision_json"]) if row["decision_json"] else None,
            decided_by=row["decided_by"],
            created_at=row["created_at"],
            decided_at=row["decided_at"],
        )

    def review_get(self, item_id: str) -> ReviewItem | None:
        with self._lock:
            row = (
                self._connect()
                .execute("SELECT * FROM review_items WHERE id=?", (item_id,))
                .fetchone()
            )
        return None if row is None else self._review_from_row(row)

    def review_list(
        self, status: ReviewStatus | None = "open", kind: ReviewKind | None = None
    ) -> list[ReviewItem]:
        clauses: list[str] = []
        args: list[Any] = []
        if status is not None:
            clauses.append("status=?")
            args.append(status)
        if kind is not None:
            clauses.append("kind=?")
            args.append(kind)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = (
                self._connect()
                .execute(f"SELECT * FROM review_items{where} ORDER BY created_at, id", args)
                .fetchall()
            )
        return [self._review_from_row(r) for r in rows]

    def review_resolve(
        self,
        item_id: str,
        decision: dict[str, Any],
        decided_by: str,
        dismissed: bool = False,
    ) -> ReviewItem:
        """只能裁决 open 的条目；重复裁决抛错而不是悄悄覆盖。"""
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM review_items WHERE id=?", (item_id,)).fetchone()
            if row is None:
                raise PaperNestError(
                    ErrorCode.REVIEW_NOT_FOUND, f"找不到审核条目：{item_id}", {"id": item_id}
                )
            if row["status"] != "open":
                raise PaperNestError(
                    ErrorCode.REVIEW_CLOSED,
                    f"审核条目已处理（{row['status']}）：{item_id}",
                    {"id": item_id, "status": row["status"]},
                )
            conn.execute(
                "UPDATE review_items SET status=?, decision_json=?, decided_by=?, decided_at=? "
                "WHERE id=?",
                (
                    "dismissed" if dismissed else "resolved",
                    json.dumps(decision, ensure_ascii=False),
                    decided_by,
                    _now(),
                    item_id,
                ),
            )
            row = conn.execute("SELECT * FROM review_items WHERE id=?", (item_id,)).fetchone()
        return self._review_from_row(row)

    # ---- 台账占用（并行入库的互斥，规格 05 第 3.4 节） ----

    def ledger_claim(self, sha256: str, original_name: str, job_id: str) -> bool:
        """原子占用一个源文件：无记录、error/skipped、或失效的 in_progress 可被占用。"""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT outcome, detail FROM ingest_ledger WHERE sha256=?", (sha256,)
            ).fetchone()
            if row is not None:
                if row["outcome"] == "in_progress":
                    if self._job_alive(conn, row["detail"]):
                        return False
                elif row["outcome"] not in ("error", "skipped"):
                    return False
            conn.execute(
                "INSERT OR REPLACE INTO ingest_ledger"
                "(sha256, original_name, outcome, citekey, detail, at) VALUES(?,?,?,?,?,?)",
                (sha256, original_name, "in_progress", None, job_id, _now()),
            )
        return True

    def ledger_release(self, sha256: str, job_id: str) -> None:
        """仅当该行仍由 job_id 占用时删除它；不恢复旧行（旧值释放后都等价于"待处理"）。"""
        with self._tx() as conn:
            conn.execute(
                "DELETE FROM ingest_ledger WHERE sha256=? AND outcome='in_progress' AND detail=?",
                (sha256, job_id),
            )

    def ledger_delete(self, sha256: str) -> None:
        """无条件删除一行（审核裁决 `keep`、SI 随主文献撤回时用）；没有该行也不报错。"""
        with self._tx() as conn:
            conn.execute("DELETE FROM ingest_ledger WHERE sha256=?", (sha256,))

    def ledger_is_claimed(self, sha256: str) -> bool:
        """该文件当前是否被一个仍在运行的任务占用（预览用，不改任何东西）。"""
        with self._lock:
            conn = self._connect()
            row = conn.execute(
                "SELECT outcome, detail FROM ingest_ledger WHERE sha256=?", (sha256,)
            ).fetchone()
            return (
                row is not None
                and row["outcome"] == "in_progress"
                and self._job_alive(conn, row["detail"])
            )

    @staticmethod
    def _job_alive(conn: sqlite3.Connection, job_id: str | None) -> bool:
        if not job_id:
            return False
        job = conn.execute(
            "SELECT status, heartbeat_at, created_at FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
        if job is None or job["status"] not in ("queued", "running"):
            return False
        beat = datetime.fromisoformat(job["heartbeat_at"] or job["created_at"])
        return datetime.now() - beat <= STALE_AFTER

    # ---- extract_cache ----

    def extract_cache_get(
        self, sha256: str, prompt_version: str, model: str
    ) -> dict[str, Any] | None:
        with self._lock:
            row = (
                self._connect()
                .execute(
                    "SELECT result_json FROM extract_cache "
                    "WHERE sha256=? AND prompt_version=? AND model=?",
                    (sha256, prompt_version, model),
                )
                .fetchone()
            )
        if row is None:
            return None
        value = json.loads(row["result_json"])
        return value if isinstance(value, dict) else None

    def extract_cache_put(
        self, sha256: str, prompt_version: str, model: str, result: dict[str, Any]
    ) -> None:
        """同键覆盖。只应存校验通过的结果。"""
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO extract_cache"
                "(sha256, prompt_version, model, result_json, at) VALUES(?,?,?,?,?)",
                (
                    sha256,
                    prompt_version,
                    model,
                    json.dumps(result, ensure_ascii=False, default=str),
                    _now(),
                ),
            )

    # ---- task_marks ----

    @staticmethod
    def _check_task(task: str) -> None:
        if task not in _TASK_NAMES:
            raise _bad(f"未知的任务名：{task!r}", task=task)

    def task_mark_get(self, task: str, citekey: str) -> TaskMark | None:
        self._check_task(task)
        with self._lock:
            row = (
                self._connect()
                .execute("SELECT * FROM task_marks WHERE task=? AND citekey=?", (task, citekey))
                .fetchone()
            )
        return TaskMark(**dict(row)) if row is not None else None

    def task_mark_put(
        self,
        task: str,
        citekey: str,
        input_hash: str,
        outcome: str,
        detail: str | None = None,
    ) -> TaskMark:
        self._check_task(task)
        if outcome not in _TASK_OUTCOMES:
            raise _bad(f"未知的任务结果：{outcome!r}", outcome=outcome)
        at = _now()
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO task_marks(task, citekey, input_hash, outcome, detail, at)"
                " VALUES(?,?,?,?,?,?)",
                (task, citekey, input_hash, outcome, detail, at),
            )
        return TaskMark(
            task=task, citekey=citekey, input_hash=input_hash, outcome=outcome, detail=detail, at=at
        )

    def task_mark_should_skip(
        self, task: str, citekey: str, input_hash: str, force: bool = False
    ) -> bool:
        """续跑时是否跳过：上次 done/empty 且输入哈希未变；force 时从不跳过。"""
        if force:
            return False
        mark = self.task_mark_get(task, citekey)
        return (
            mark is not None and mark.outcome in ("done", "empty") and mark.input_hash == input_hash
        )

    # ---- jobs ----

    @staticmethod
    def _job_from_row(row: sqlite3.Row) -> JobRecord:
        return JobRecord(
            id=row["id"],
            kind=row["kind"],
            params=json.loads(row["params_json"] or "{}"),
            status=row["status"],
            progress_done=row["progress_done"] or 0,
            progress_total=row["progress_total"] or 0,
            message=row["message"] or "",
            result=json.loads(row["result_json"]) if row["result_json"] else None,
            error=json.loads(row["error_json"]) if row["error_json"] else None,
            created_at=row["created_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            heartbeat_at=row["heartbeat_at"],
        )

    def job_create(self, kind: str, params: dict[str, Any]) -> JobRecord:
        now = _now()
        job_id = uuid.uuid4().hex
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO jobs(id, kind, params_json, status, progress_done, progress_total, "
                "message, created_at, heartbeat_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    job_id,
                    kind,
                    json.dumps(params, ensure_ascii=False, default=str),
                    "queued",
                    0,
                    0,
                    "",
                    now,
                    now,
                ),
            )
        job = self.job_get(job_id)
        assert job is not None
        return job

    def job_get(self, job_id: str) -> JobRecord | None:
        with self._lock:
            row = self._connect().execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return None if row is None else self._job_from_row(row)

    def job_list(
        self,
        *,
        status: JobStatus | None = None,
        kind: str | None = None,
        limit: int = 50,
    ) -> list[JobRecord]:
        clauses: list[str] = []
        args: list[Any] = []
        if status is not None:
            clauses.append("status=?")
            args.append(status)
        if kind is not None:
            clauses.append("kind=?")
            args.append(kind)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(limit)
        with self._lock:
            rows = (
                self._connect()
                .execute(
                    f"SELECT * FROM jobs{where} ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    args,
                )
                .fetchall()
            )
        return [self._job_from_row(r) for r in rows]

    def job_update(self, job_id: str, **fields: Any) -> None:
        """只允许 _JOB_FIELDS 里的列；状态转换须合法，终态之后不可再改。

        `interrupted` 只由 mark_stale_jobs_interrupted 设置。
        进入 running / 终态时自动补 started_at / finished_at。
        """
        unknown = sorted(set(fields) - _JOB_FIELDS)
        if unknown:
            raise _bad(f"任务不允许修改这些字段：{', '.join(unknown)}", fields=unknown)
        with self._tx() as conn:
            row = conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise PaperNestError(
                    ErrorCode.JOB_NOT_FOUND, f"找不到任务：{job_id}", {"id": job_id}
                )
            current: str = row["status"]
            if current in _JOB_TERMINAL:
                raise _bad(f"任务已结束（{current}），不能再修改", id=job_id, status=current)
            new_status = fields.get("status")
            if new_status is not None and new_status != current:
                if new_status not in _JOB_TRANSITIONS.get(current, frozenset()):
                    raise _bad(
                        f"非法的任务状态转换：{current} → {new_status}",
                        id=job_id,
                        current=current,
                        target=new_status,
                    )
                now = _now()
                if new_status == "running":
                    fields.setdefault("started_at", now)
                    fields.setdefault("heartbeat_at", now)
                if new_status in _JOB_TERMINAL:
                    fields.setdefault("finished_at", now)
                    # 取消请求只对未结束的任务有意义，终态时清掉，免得 meta 表越积越多
                    conn.execute("DELETE FROM meta WHERE key=?", (f"cancel_requested:{job_id}",))
            if not fields:
                return
            cols: list[str] = []
            args: list[Any] = []
            for name, value in fields.items():
                if name in ("result", "error"):
                    cols.append(f"{name}_json=?")
                    args.append(
                        None
                        if value is None
                        else json.dumps(value, ensure_ascii=False, default=str)
                    )
                else:
                    cols.append(f"{name}=?")
                    args.append(value)
            args.append(job_id)
            conn.execute(f"UPDATE jobs SET {', '.join(cols)} WHERE id=?", args)

    def job_log(self, job_id: str, text: str) -> None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM job_logs WHERE job_id=?", (job_id,)
            ).fetchone()
            conn.execute(
                "INSERT INTO job_logs(job_id, seq, at, text) VALUES(?,?,?,?)",
                (job_id, row[0] + 1, _now(), text),
            )

    def job_logs(self, job_id: str, after_seq: int = 0) -> list[JobLogLine]:
        with self._lock:
            rows = (
                self._connect()
                .execute(
                    "SELECT seq, at, text FROM job_logs WHERE job_id=? AND seq>? ORDER BY seq",
                    (job_id, after_seq),
                )
                .fetchall()
            )
        return [JobLogLine(seq=r["seq"], at=r["at"], text=r["text"]) for r in rows]

    def job_heartbeat(self, job_id: str) -> None:
        """刷新心跳；已结束的任务静默忽略（心跳线程与终态写入之间有竞争）。"""
        with self._tx() as conn:
            conn.execute(
                "UPDATE jobs SET heartbeat_at=? WHERE id=? AND status IN ('queued','running')",
                (_now(), job_id),
            )

    def job_request_cancel(self, job_id: str) -> None:
        """记一次取消请求（跨进程）：写进 meta 表，运行任务的进程在 check_cancelled 时读到。

        不动 jobs 表的结构与状态机；终态之后请求无意义，调用方先查状态。
        """
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (f"cancel_requested:{job_id}", _now()),
            )

    def job_cancel_requested(self, job_id: str) -> bool:
        with self._lock:
            row = (
                self._connect()
                .execute("SELECT 1 FROM meta WHERE key=?", (f"cancel_requested:{job_id}",))
                .fetchone()
            )
        return row is not None

    def mark_stale_jobs_interrupted(self, stale_after: timedelta = STALE_AFTER) -> list[str]:
        """把心跳过期的 queued/running 任务标为 interrupted，返回它们的 id。"""
        cutoff = datetime.now() - stale_after
        marked: list[str] = []
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT id, heartbeat_at, created_at FROM jobs WHERE status IN ('queued','running')"
            ).fetchall()
            for r in rows:
                beat = datetime.fromisoformat(r["heartbeat_at"] or r["created_at"])
                if beat < cutoff:
                    conn.execute(
                        "UPDATE jobs SET status='interrupted', finished_at=? WHERE id=?",
                        (_now(), r["id"]),
                    )
                    conn.execute("DELETE FROM meta WHERE key=?", (f"cancel_requested:{r['id']}",))
                    marked.append(r["id"])
        return marked

    # ---- 留待后续阶段的接口 ----

    def wanted_add(self, *args: Any, **kwargs: Any) -> NoReturn:
        _not_yet("wanted_add", 8)

    def wanted_list(self, *args: Any, **kwargs: Any) -> NoReturn:
        _not_yet("wanted_list", 8)

    def wanted_update(self, *args: Any, **kwargs: Any) -> NoReturn:
        _not_yet("wanted_update", 8)

    def usage_add(
        self,
        *,
        at: datetime,
        job_id: str | None,
        tier: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> None:
        """记一次 LLM 往返的用量（参数用基本类型，core 不 import adapters）。"""
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO llm_usage(at, job_id, tier, model, prompt_tokens, completion_tokens) "
                "VALUES(?,?,?,?,?,?)",
                (
                    at.replace(microsecond=0).isoformat(),
                    job_id,
                    tier,
                    model,
                    prompt_tokens,
                    completion_tokens,
                ),
            )

    def usage_summary(self, since: datetime | None = None) -> list[UsageSummaryRow]:
        """按 tier + model 汇总。"""
        sql = (
            "SELECT tier, model, COUNT(*) AS calls, SUM(prompt_tokens) AS p, "
            "SUM(completion_tokens) AS c FROM llm_usage"
        )
        args: tuple[str, ...] = ()
        if since is not None:
            sql += " WHERE at >= ?"
            args = (since.replace(microsecond=0).isoformat(),)
        sql += " GROUP BY tier, model ORDER BY tier, model"
        with self._lock:
            rows = self._connect().execute(sql, args).fetchall()
        return [
            UsageSummaryRow(
                tier=r["tier"],
                model=r["model"],
                calls=r["calls"],
                prompt_tokens=r["p"] or 0,
                completion_tokens=r["c"] or 0,
            )
            for r in rows
        ]
