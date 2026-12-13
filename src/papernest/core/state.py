"""state.db：不可重建的运行状态（DATA_MODEL 第 8 节）。

已实现建表与 ledger（含占用）、watermark、review、job_*、extract_cache、usage、
wanted（含占用）、discovery_runs/hits、acquire_log（阶段 8）。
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
from collections.abc import Iterable, Iterator, Sequence
from datetime import datetime, timedelta
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import Library
from papernest.core.models import normalize_doi

SCHEMA_VERSION = 8  # 8：枚举纯增量（attached、meta_check、fulltext_rewrite；10e）

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS jobs(
    id TEXT PRIMARY KEY, kind TEXT, params_json TEXT, status TEXT,
    progress_done INTEGER, progress_total INTEGER, message TEXT,
    result_json TEXT, error_json TEXT, created_at TEXT, started_at TEXT, finished_at TEXT,
    heartbeat_at TEXT, live_json TEXT);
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
    source_field TEXT, status TEXT, detail TEXT, created_at TEXT, updated_at TEXT,
    openalex_id TEXT, authors_json TEXT, landing_url TEXT, oa_url TEXT, source_run TEXT,
    attempts INTEGER DEFAULT 0, last_attempt_at TEXT, failure_reason TEXT, inbox_path TEXT,
    sha256 TEXT, citekey TEXT);
CREATE INDEX IF NOT EXISTS idx_wanted_status ON wanted(status);
CREATE INDEX IF NOT EXISTS idx_wanted_doi ON wanted(doi);
CREATE TABLE IF NOT EXISTS discovery_runs(
    id TEXT PRIMARY KEY, field TEXT, mode TEXT, from_date TEXT, to_date TEXT,
    params_json TEXT, job_id TEXT, status TEXT, progress_json TEXT, counts_json TEXT,
    warnings_json TEXT, started_at TEXT, finished_at TEXT);
CREATE TABLE IF NOT EXISTS discovery_hits(
    run_id TEXT, key TEXT, doi TEXT, openalex_id TEXT, title TEXT, authors_json TEXT,
    journal TEXT, year INTEGER, publication_date TEXT, category TEXT, status TEXT,
    matched_citekey TEXT, matched_by TEXT, similarity REAL, wanted_id TEXT,
    first_seen_run TEXT, queries_json TEXT, is_oa INTEGER, oa_url TEXT, landing_url TEXT,
    abstract TEXT, PRIMARY KEY (run_id, key));
CREATE INDEX IF NOT EXISTS idx_hits_run_status ON discovery_hits(run_id, status);
CREATE INDEX IF NOT EXISTS idx_hits_key ON discovery_hits(key);
CREATE TABLE IF NOT EXISTS acquire_log(
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, job_id TEXT, wanted_id TEXT, route TEXT,
    host TEXT, method TEXT, outcome TEXT, http_status INTEGER, bytes INTEGER, detail TEXT);
CREATE INDEX IF NOT EXISTS idx_acquire_at ON acquire_log(at);
CREATE INDEX IF NOT EXISTS idx_acquire_route ON acquire_log(route, host, at);
CREATE TABLE IF NOT EXISTS llm_usage(
    at TEXT, job_id TEXT, tier TEXT, model TEXT,
    prompt_tokens INTEGER, completion_tokens INTEGER);
CREATE TABLE IF NOT EXISTS task_marks(
    task TEXT, citekey TEXT, input_hash TEXT, outcome TEXT, detail TEXT, at TEXT,
    PRIMARY KEY (task, citekey));
CREATE TABLE IF NOT EXISTS word_cites(
    cite_id TEXT PRIMARY KEY, citekeys TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS triage(
    citekey TEXT PRIMARY KEY, added_at TEXT NOT NULL, cleared_at TEXT);
CREATE TABLE IF NOT EXISTS tag_colors(tag TEXT PRIMARY KEY, color TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS research_note_meta(
    citekey TEXT PRIMARY KEY, updated_at TEXT NOT NULL);
"""

# v4（阶段 8）给 wanted 表补的列；新库的 CREATE TABLE 里已含
_WANTED_NEW_COLUMNS = {
    "openalex_id": "TEXT",
    "authors_json": "TEXT",
    "landing_url": "TEXT",
    "oa_url": "TEXT",
    "source_run": "TEXT",
    "attempts": "INTEGER DEFAULT 0",
    "last_attempt_at": "TEXT",
    "failure_reason": "TEXT",
    "inbox_path": "TEXT",
    "sha256": "TEXT",
    "citekey": "TEXT",
}

LedgerOutcome = Literal[
    "ingested",
    "duplicate",
    "skipped",
    "excluded",
    "error",
    "pending_review",
    "in_progress",
    "attached",  # 这个文件被挂到已有条目上（citekey 为目标）
]
ReviewKind = Literal[
    "duplicate",
    "doi_unverified",
    "si_pairing",
    "metadata_missing",
    "non_journal",
    "needs_ocr",
    "meta_check",
    "fulltext_rewrite",
]
TaskName = Literal["performance", "regenerate"]
TaskOutcome = Literal["done", "empty", "error"]
ReviewStatus = Literal["open", "resolved", "dismissed"]
JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled", "interrupted"]
WantedStatus = Literal["wanted", "downloading", "downloaded", "ingested", "failed", "dismissed"]
HitStatus = Literal["new", "in_library", "in_inbox", "excluded", "wanted", "dismissed"]
RunStatus = Literal["running", "succeeded", "failed", "cancelled", "interrupted"]
DiscoveryMode = Literal["backfill", "incremental"]
AcquireRoute = Literal["oa", "institutional", "assist", "extension"]
AcquireMethod = Literal["direct", "meta", "template", "click", "user"]
AcquireOutcome = Literal[
    "ok",
    "not_pdf",
    "too_large",
    "not_found",
    "login_required",
    "no_access",
    "challenge",
    "no_pdf_link",
    "timeout",
    "network",
    "mismatch",
    "handoff",  # 扩展把 PDF 交给浏览器下载（规格 8b 第 5.4 节），由监视目录接住
]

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
        "live",
    }
)

_LEDGER_OUTCOMES = frozenset(get_args(LedgerOutcome))
_REVIEW_KINDS = frozenset(get_args(ReviewKind))
_WANTED_STATUSES = frozenset(get_args(WantedStatus))
_HIT_STATUSES = frozenset(get_args(HitStatus))
_RUN_STATUSES = frozenset(get_args(RunStatus))
_ROUTES = frozenset(get_args(AcquireRoute))
_METHODS = frozenset(get_args(AcquireMethod))
_OUTCOMES = frozenset(get_args(AcquireOutcome))
# 可经 wanted_update 修改的列（JSON 列用解析后的名字）
_WANTED_FIELDS = frozenset(
    {
        "doi", "title", "journal", "year", "category", "source_field", "status", "detail",
        "openalex_id", "authors", "landing_url", "oa_url", "source_run", "attempts",
        "last_attempt_at", "failure_reason", "inbox_path", "sha256", "citekey",
    }
)  # fmt: skip
_RUN_FIELDS = frozenset(
    {"status", "progress", "counts", "warnings", "finished_at", "job_id", "params"}
)
_RUN_JSON = {"progress", "counts", "warnings", "params"}
_HIT_FIELDS = frozenset({"status", "wanted_id", "matched_citekey", "matched_by", "similarity"})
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
    live: dict[str, Any] | None = None  # 任务的结构化实时状态（阶段 9，JobHandle.snapshot 写）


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


class WantedItem(_Model):
    id: str
    doi: str | None = None
    title: str | None = None
    journal: str | None = None
    year: int | None = None
    category: str | None = None
    source_field: str | None = None
    status: WantedStatus = "wanted"
    detail: str | None = None
    created_at: str
    updated_at: str
    openalex_id: str | None = None
    authors: list[str] = []
    landing_url: str | None = None
    oa_url: str | None = None
    source_run: str | None = None
    attempts: int = 0
    last_attempt_at: str | None = None
    failure_reason: str | None = None
    inbox_path: str | None = None
    sha256: str | None = None
    citekey: str | None = None


class TriageRow(_Model):
    citekey: str
    added_at: str
    cleared_at: str | None = None


class DiscoveryRun(_Model):
    id: str
    field: str
    mode: DiscoveryMode
    from_date: str | None = None
    to_date: str | None = None
    params: dict[str, Any] = {}
    job_id: str | None = None
    status: RunStatus = "running"
    progress: list[Any] = []
    counts: dict[str, Any] = {}
    warnings: list[str] = []
    started_at: str
    finished_at: str | None = None


class DiscoveryHit(_Model):
    run_id: str
    key: str
    doi: str | None = None
    openalex_id: str | None = None
    title: str | None = None
    authors: list[str] = []
    journal: str | None = None
    year: int | None = None
    publication_date: str | None = None
    category: str | None = None
    status: HitStatus = "new"
    matched_citekey: str | None = None
    matched_by: str | None = None
    similarity: float | None = None
    wanted_id: str | None = None
    first_seen_run: str | None = None
    queries: list[str] = []
    is_oa: bool | None = None
    oa_url: str | None = None
    landing_url: str | None = None
    abstract: str | None = None


class AcquireLogRow(_Model):
    id: int
    at: str
    job_id: str | None = None
    wanted_id: str | None = None
    route: AcquireRoute
    host: str | None = None
    method: AcquireMethod
    outcome: AcquireOutcome
    http_status: int | None = None
    bytes: int | None = None
    detail: str | None = None


def _now() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def _bad(message: str, **details: Any) -> PaperNestError:
    return PaperNestError(ErrorCode.INVALID_ARGUMENT, message, details)


def _missing(message: str, **details: Any) -> PaperNestError:
    return PaperNestError(ErrorCode.NOT_FOUND, message, details)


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
    def _add_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
        """补缺的列；幂等，并容忍另一个连接刚好先补了。"""
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in columns.items():
            if name in have:
                continue
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
            except sqlite3.OperationalError:
                if name not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
                    raise

    @staticmethod
    def _upgrade(conn: sqlite3.Connection) -> None:
        """旧版 state.db 的纯增量升级（新表已由 _SCHEMA 补建，这里补列并记版本）。"""
        State._add_columns(conn, "jobs", {"heartbeat_at": "TEXT", "live_json": "TEXT"})
        State._add_columns(conn, "wanted", _WANTED_NEW_COLUMNS)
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

    def watermark_list(self) -> list[Watermark]:
        """全部水位行，按领域名排序（含迁移来、discovery.yaml 里已没有的领域）。"""
        with self._lock:
            rows = (
                self._connect().execute("SELECT * FROM scan_watermarks ORDER BY field").fetchall()
            )
        return [
            Watermark(
                field=r["field"],
                last_scanned=r["last_scanned"],
                history=json.loads(r["history_json"] or "[]"),
            )
            for r in rows
        ]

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
            live=json.loads(row["live_json"]) if row["live_json"] else None,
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
        status: JobStatus | Sequence[JobStatus] | None = None,
        kind: str | None = None,
        limit: int = 50,
    ) -> list[JobRecord]:
        clauses: list[str] = []
        args: list[Any] = []
        if status is not None:
            # 单值与集合都收：集合按"任一命中"过滤
            statuses = [status] if isinstance(status, str) else list(status)
            if statuses:
                clauses.append(f"status IN ({','.join('?' * len(statuses))})")
                args.extend(statuses)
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
                if name in ("result", "error", "live"):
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

    # ---- wanted（待下载清单；阶段 8） ----

    @staticmethod
    def _wanted_from_row(conn: sqlite3.Connection, row: sqlite3.Row) -> WantedItem:
        status: str = row["status"]
        detail: str | None = row["detail"]
        if status == "downloading" and not State._job_alive(conn, detail):
            # 占用它的任务已不在运行：视为 wanted（同 ledger 的 in_progress）
            status, detail = "wanted", None
        return WantedItem(
            id=row["id"],
            doi=row["doi"],
            title=row["title"],
            journal=row["journal"],
            year=row["year"],
            category=row["category"],
            source_field=row["source_field"],
            status=status,  # type: ignore[arg-type]
            detail=detail,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            openalex_id=row["openalex_id"],
            authors=json.loads(row["authors_json"] or "[]"),
            landing_url=row["landing_url"],
            oa_url=row["oa_url"],
            source_run=row["source_run"],
            attempts=row["attempts"] or 0,
            last_attempt_at=row["last_attempt_at"],
            failure_reason=row["failure_reason"],
            inbox_path=row["inbox_path"],
            sha256=row["sha256"],
            citekey=row["citekey"],
        )

    def wanted_add(
        self,
        *,
        id: str | None = None,
        doi: str | None = None,
        title: str | None = None,
        journal: str | None = None,
        year: int | None = None,
        category: str | None = None,
        source_field: str | None = None,
        status: WantedStatus = "wanted",
        detail: str | None = None,
        openalex_id: str | None = None,
        authors: list[str] | None = None,
        landing_url: str | None = None,
        oa_url: str | None = None,
        source_run: str | None = None,
        citekey: str | None = None,
    ) -> WantedItem:
        if status not in _WANTED_STATUSES:
            raise _bad(f"未知的待下载状态：{status!r}", status=status)
        now = _now()
        wid = id or "w-" + uuid.uuid4().hex[:12]
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM wanted WHERE id=?", (wid,)).fetchone():
                raise _bad(f"待下载条目已存在：{wid}", id=wid)
            conn.execute(
                "INSERT INTO wanted(id, doi, title, journal, year, category, source_field, "
                "status, detail, created_at, updated_at, openalex_id, authors_json, landing_url, "
                "oa_url, source_run, citekey, attempts) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                (
                    wid,
                    normalize_doi(doi),
                    title,
                    journal,
                    year,
                    category,
                    source_field,
                    status,
                    detail,
                    now,
                    now,
                    openalex_id,
                    json.dumps(authors or [], ensure_ascii=False),
                    landing_url,
                    oa_url,
                    source_run,
                    citekey,
                ),
            )
            row = conn.execute("SELECT * FROM wanted WHERE id=?", (wid,)).fetchone()
            return self._wanted_from_row(conn, row)

    def wanted_get(self, wanted_id: str) -> WantedItem | None:
        with self._lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM wanted WHERE id=?", (wanted_id,)).fetchone()
            return None if row is None else self._wanted_from_row(conn, row)

    def wanted_find(self, doi: str | None = None) -> list[WantedItem]:
        """按（归一化后的）DOI 找条目，用于避免重复加入。"""
        norm = normalize_doi(doi)
        if norm is None:
            return []
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                "SELECT * FROM wanted WHERE doi=? ORDER BY created_at, id", (norm,)
            ).fetchall()
            return [self._wanted_from_row(conn, r) for r in rows]

    def wanted_list(self, status: list[WantedStatus] | None = None) -> list[WantedItem]:
        """按创建时间排序；status 过滤用的是"有效状态"（失效占用的 downloading 算 wanted）。"""
        if status is not None:
            unknown = sorted(set(status) - _WANTED_STATUSES)
            if unknown:
                raise _bad(f"未知的待下载状态：{', '.join(unknown)}", status=unknown)
        with self._lock:
            conn = self._connect()
            rows = conn.execute("SELECT * FROM wanted ORDER BY created_at, id").fetchall()
            items = [self._wanted_from_row(conn, r) for r in rows]
        if status is not None:
            wanted = set(status)
            items = [i for i in items if i.status in wanted]
        return items

    def wanted_update(self, wanted_id: str, **fields: Any) -> WantedItem:
        unknown = sorted(set(fields) - _WANTED_FIELDS)
        if unknown:
            raise _bad(f"待下载条目不允许修改这些字段：{', '.join(unknown)}", fields=unknown)
        if "status" in fields and fields["status"] not in _WANTED_STATUSES:
            raise _bad(f"未知的待下载状态：{fields['status']!r}", status=fields["status"])
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM wanted WHERE id=?", (wanted_id,)).fetchone() is None:
                raise _missing(f"找不到待下载条目：{wanted_id}", id=wanted_id)
            cols: list[str] = ["updated_at=?"]
            args: list[Any] = [_now()]
            for name, value in fields.items():
                if name == "authors":
                    cols.append("authors_json=?")
                    args.append(json.dumps(value or [], ensure_ascii=False))
                elif name == "doi":
                    cols.append("doi=?")
                    args.append(normalize_doi(value))
                else:
                    cols.append(f"{name}=?")
                    args.append(value)
            args.append(wanted_id)
            conn.execute(f"UPDATE wanted SET {', '.join(cols)} WHERE id=?", args)
            row = conn.execute("SELECT * FROM wanted WHERE id=?", (wanted_id,)).fetchone()
            return self._wanted_from_row(conn, row)

    def wanted_claim(self, ids: list[str], job_id: str) -> list[str]:
        """原子占用：只有 wanted、或占用者已失效的 downloading 才能被占用；返回占到的 id。"""
        claimed: list[str] = []
        with self._tx() as conn:
            for wid in ids:
                row = conn.execute(
                    "SELECT status, detail FROM wanted WHERE id=?", (wid,)
                ).fetchone()
                if row is None:
                    continue
                if row["status"] == "downloading":
                    if self._job_alive(conn, row["detail"]):
                        continue
                elif row["status"] != "wanted":
                    continue
                conn.execute(
                    "UPDATE wanted SET status='downloading', detail=?, updated_at=? WHERE id=?",
                    (job_id, _now(), wid),
                )
                claimed.append(wid)
        return claimed

    def wanted_release(self, job_id: str) -> int:
        """任务收尾：仍被它占用的条目放回 wanted；返回放回的条数。"""
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE wanted SET status='wanted', detail=NULL, updated_at=? "
                "WHERE status='downloading' AND detail=?",
                (_now(), job_id),
            )
            return cur.rowcount

    # ---- discovery_runs / discovery_hits ----

    @staticmethod
    def _run_from_row(row: sqlite3.Row) -> DiscoveryRun:
        return DiscoveryRun(
            id=row["id"],
            field=row["field"],
            mode=row["mode"],
            from_date=row["from_date"],
            to_date=row["to_date"],
            params=json.loads(row["params_json"] or "{}"),
            job_id=row["job_id"],
            status=row["status"],
            progress=json.loads(row["progress_json"] or "[]"),
            counts=json.loads(row["counts_json"] or "{}"),
            warnings=json.loads(row["warnings_json"] or "[]"),
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    def discovery_run_create(
        self,
        field: str,
        mode: DiscoveryMode,
        from_date: str | None,
        to_date: str | None,
        params: dict[str, Any],
        job_id: str | None = None,
    ) -> DiscoveryRun:
        if mode not in ("backfill", "incremental"):
            raise _bad(f"未知的查新模式：{mode!r}", mode=mode)
        rid = "r-" + uuid.uuid4().hex[:12]
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO discovery_runs(id, field, mode, from_date, to_date, params_json, "
                "job_id, status, progress_json, counts_json, warnings_json, started_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rid,
                    field,
                    mode,
                    from_date,
                    to_date,
                    json.dumps(params, ensure_ascii=False, default=str),
                    job_id,
                    "running",
                    "[]",
                    "{}",
                    "[]",
                    _now(),
                ),
            )
            row = conn.execute("SELECT * FROM discovery_runs WHERE id=?", (rid,)).fetchone()
        return self._run_from_row(row)

    def discovery_run_get(self, run_id: str) -> DiscoveryRun | None:
        with self._lock:
            row = (
                self._connect()
                .execute("SELECT * FROM discovery_runs WHERE id=?", (run_id,))
                .fetchone()
            )
        return None if row is None else self._run_from_row(row)

    def discovery_run_list(self, field: str | None = None, limit: int = 20) -> list[DiscoveryRun]:
        """最新的在前。"""
        sql = "SELECT * FROM discovery_runs"
        args: list[Any] = []
        if field is not None:
            sql += " WHERE field=?"
            args.append(field)
        sql += " ORDER BY started_at DESC, rowid DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._connect().execute(sql, args).fetchall()
        return [self._run_from_row(r) for r in rows]

    def discovery_run_update(self, run_id: str, **fields: Any) -> DiscoveryRun:
        unknown = sorted(set(fields) - _RUN_FIELDS)
        if unknown:
            raise _bad(f"查新运行不允许修改这些字段：{', '.join(unknown)}", fields=unknown)
        if "status" in fields and fields["status"] not in _RUN_STATUSES:
            raise _bad(f"未知的运行状态：{fields['status']!r}", status=fields["status"])
        with self._tx() as conn:
            if (
                conn.execute("SELECT 1 FROM discovery_runs WHERE id=?", (run_id,)).fetchone()
                is None
            ):
                raise _missing(f"找不到查新运行：{run_id}", id=run_id)
            cols: list[str] = []
            args: list[Any] = []
            for name, value in fields.items():
                if name in _RUN_JSON:
                    cols.append(f"{name}_json=?")
                    args.append(json.dumps(value, ensure_ascii=False, default=str))
                else:
                    cols.append(f"{name}=?")
                    args.append(value)
            if cols:
                args.append(run_id)
                conn.execute(f"UPDATE discovery_runs SET {', '.join(cols)} WHERE id=?", args)
            row = conn.execute("SELECT * FROM discovery_runs WHERE id=?", (run_id,)).fetchone()
        return self._run_from_row(row)

    @staticmethod
    def _hit_from_row(row: sqlite3.Row) -> DiscoveryHit:
        return DiscoveryHit(
            run_id=row["run_id"],
            key=row["key"],
            doi=row["doi"],
            openalex_id=row["openalex_id"],
            title=row["title"],
            authors=json.loads(row["authors_json"] or "[]"),
            journal=row["journal"],
            year=row["year"],
            publication_date=row["publication_date"],
            category=row["category"],
            status=row["status"],
            matched_citekey=row["matched_citekey"],
            matched_by=row["matched_by"],
            similarity=row["similarity"],
            wanted_id=row["wanted_id"],
            first_seen_run=row["first_seen_run"],
            queries=json.loads(row["queries_json"] or "[]"),
            is_oa=None if row["is_oa"] is None else bool(row["is_oa"]),
            oa_url=row["oa_url"],
            landing_url=row["landing_url"],
            abstract=row["abstract"],
        )

    def discovery_hits_put(self, run_id: str, hits: list[DiscoveryHit]) -> None:
        """批量写入（同 (run_id, key) 覆盖），一个事务；hit.run_id 以参数 run_id 为准。"""
        for h in hits:
            if h.status not in _HIT_STATUSES:
                raise _bad(f"未知的候选状态：{h.status!r}", status=h.status)
        with self._tx() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO discovery_hits(run_id, key, doi, openalex_id, title, "
                "authors_json, journal, year, publication_date, category, status, matched_citekey, "
                "matched_by, similarity, wanted_id, first_seen_run, queries_json, is_oa, oa_url, "
                "landing_url, abstract) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        run_id,
                        h.key,
                        h.doi,
                        h.openalex_id,
                        h.title,
                        json.dumps(h.authors, ensure_ascii=False),
                        h.journal,
                        h.year,
                        h.publication_date,
                        h.category,
                        h.status,
                        h.matched_citekey,
                        h.matched_by,
                        h.similarity,
                        h.wanted_id,
                        h.first_seen_run,
                        json.dumps(h.queries, ensure_ascii=False),
                        None if h.is_oa is None else int(h.is_oa),
                        h.oa_url,
                        h.landing_url,
                        h.abstract,
                    )
                    for h in hits
                ],
            )

    def discovery_hits_list(
        self,
        run_id: str,
        status: HitStatus | None = None,
        category: str | None = None,
    ) -> list[DiscoveryHit]:
        sql = "SELECT * FROM discovery_hits WHERE run_id=?"
        args: list[Any] = [run_id]
        if status is not None:
            sql += " AND status=?"
            args.append(status)
        if category is not None:
            sql += " AND category=?"
            args.append(category)
        with self._lock:
            rows = self._connect().execute(sql + " ORDER BY rowid", args).fetchall()
        return [self._hit_from_row(r) for r in rows]

    def discovery_hit_update(self, run_id: str, key: str, **fields: Any) -> DiscoveryHit:
        unknown = sorted(set(fields) - _HIT_FIELDS)
        if unknown:
            raise _bad(f"候选不允许修改这些字段：{', '.join(unknown)}", fields=unknown)
        if "status" in fields and fields["status"] not in _HIT_STATUSES:
            raise _bad(f"未知的候选状态：{fields['status']!r}", status=fields["status"])
        with self._tx() as conn:
            if (
                conn.execute(
                    "SELECT 1 FROM discovery_hits WHERE run_id=? AND key=?", (run_id, key)
                ).fetchone()
                is None
            ):
                raise _missing(f"找不到候选：{run_id} / {key}", run_id=run_id, key=key)
            if fields:
                cols = ", ".join(f"{n}=?" for n in fields)
                conn.execute(
                    f"UPDATE discovery_hits SET {cols} WHERE run_id=? AND key=?",
                    [*fields.values(), run_id, key],
                )
            row = conn.execute(
                "SELECT * FROM discovery_hits WHERE run_id=? AND key=?", (run_id, key)
            ).fetchone()
        return self._hit_from_row(row)

    def discovery_first_seen(self, field: str, key: str) -> str | None:
        """该领域里最早包含此 key 的运行 id（按 started_at）；从未出现返回 None。"""
        with self._lock:
            row = (
                self._connect()
                .execute(
                    "SELECT h.run_id FROM discovery_hits h JOIN discovery_runs r "
                    "ON r.id = h.run_id WHERE r.field=? AND h.key=? "
                    "ORDER BY r.started_at, r.rowid LIMIT 1",
                    (field, key),
                )
                .fetchone()
            )
        return None if row is None else row["run_id"]

    # ---- acquire_log（下载审计） ----

    def acquire_log_add(
        self,
        *,
        route: AcquireRoute,
        method: AcquireMethod,
        outcome: AcquireOutcome,
        job_id: str | None = None,
        wanted_id: str | None = None,
        host: str | None = None,
        http_status: int | None = None,
        bytes: int | None = None,
        detail: str | None = None,
        at: datetime | None = None,
    ) -> AcquireLogRow:
        if route not in _ROUTES:
            raise _bad(f"未知的下载路线：{route!r}", route=route)
        if method not in _METHODS:
            raise _bad(f"未知的下载方式：{method!r}", method=method)
        if outcome not in _OUTCOMES:
            raise _bad(f"未知的下载结果：{outcome!r}", outcome=outcome)
        stamp = (at or datetime.now()).replace(microsecond=0).isoformat()
        with self._tx() as conn:
            cur = conn.execute(
                "INSERT INTO acquire_log(at, job_id, wanted_id, route, host, method, outcome, "
                "http_status, bytes, detail) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    stamp,
                    job_id,
                    wanted_id,
                    route,
                    host,
                    method,
                    outcome,
                    http_status,
                    bytes,
                    detail,
                ),
            )
            row = conn.execute("SELECT * FROM acquire_log WHERE id=?", (cur.lastrowid,)).fetchone()
        return AcquireLogRow.model_validate(dict(row))

    def acquire_count(
        self,
        route: AcquireRoute | Sequence[AcquireRoute],
        since: datetime,
        host: str | None = None,
    ) -> int:
        """route 可给多个：机构日限额与主机小时上限合并计 institutional 与 extension（8b）。"""
        routes = [route] if isinstance(route, str) else list(route)
        marks = ",".join("?" * len(routes))
        sql = f"SELECT COUNT(*) FROM acquire_log WHERE route IN ({marks}) AND at>=?"
        args: list[Any] = [*routes, since.replace(microsecond=0).isoformat()]
        if host is not None:
            sql += " AND host=?"
            args.append(host)
        with self._lock:
            return int(self._connect().execute(sql, args).fetchone()[0])

    def acquire_last_at(self, route: AcquireRoute | Sequence[AcquireRoute]) -> datetime | None:
        """这些路线最近一次请求的时间（节奏间隔判断用）。"""
        routes = [route] if isinstance(route, str) else list(route)
        marks = ",".join("?" * len(routes))
        with self._lock:
            row = (
                self._connect()
                .execute(f"SELECT MAX(at) FROM acquire_log WHERE route IN ({marks})", routes)
                .fetchone()
            )
        return None if row[0] is None else datetime.fromisoformat(row[0])

    def acquire_log_update(
        self,
        row_id: int,
        *,
        outcome: AcquireOutcome,
        method: AcquireMethod | None = None,
        http_status: int | None = None,
        bytes: int | None = None,
        detail: str | None = None,
    ) -> AcquireLogRow:
        """就地改一行的结果（扩展 claim 先插入、交付或报告时再更新；每次 claim 恰好一行）。"""
        if outcome not in _OUTCOMES:
            raise _bad(f"未知的下载结果：{outcome!r}", outcome=outcome)
        if method is not None and method not in _METHODS:
            raise _bad(f"未知的下载方式：{method!r}", method=method)
        cols = ["outcome=?"]
        args: list[Any] = [outcome]
        for name, value in (
            ("method", method),
            ("http_status", http_status),
            ("bytes", bytes),
            ("detail", detail),
        ):
            if value is not None:
                cols.append(f"{name}=?")
                args.append(value)
        args.append(row_id)
        with self._tx() as conn:
            cur = conn.execute(f"UPDATE acquire_log SET {', '.join(cols)} WHERE id=?", args)
            if cur.rowcount == 0:
                raise _missing(f"找不到下载记录：{row_id}", id=row_id)
            row = conn.execute("SELECT * FROM acquire_log WHERE id=?", (row_id,)).fetchone()
        return AcquireLogRow.model_validate(dict(row))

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

    # ---- word_cites（Word 引用控件的库侧登记） ----

    def add_word_cite(self, cite_id: str, citekeys: list[str]) -> None:
        """登记一条引用；同 id 同内容忽略，内容不同报错（只增不改）。"""
        if not cite_id or not citekeys or any(not k or ";" in k for k in citekeys):
            raise _bad("word_cites 的 cite_id 与 citekeys 不合法", cite_id=cite_id)
        joined = ";".join(citekeys)
        with self._tx() as conn:
            row = conn.execute(
                "SELECT citekeys FROM word_cites WHERE cite_id=?", (cite_id,)
            ).fetchone()
            if row is not None:
                if row["citekeys"] != joined:
                    raise _bad("cite_id 已登记且内容不同", cite_id=cite_id)
                return
            conn.execute(
                "INSERT INTO word_cites(cite_id, citekeys, created) VALUES(?,?,?)",
                (cite_id, joined, _now()),
            )

    def get_word_cite(self, cite_id: str) -> list[str] | None:
        with self._lock:
            row = (
                self._connect()
                .execute("SELECT citekeys FROM word_cites WHERE cite_id=?", (cite_id,))
                .fetchone()
            )
        return None if row is None else str(row["citekeys"]).split(";")

    def get_word_cites(self, ids: Iterable[str]) -> dict[str, list[str]]:
        wanted = list(dict.fromkeys(ids))
        out: dict[str, list[str]] = {}
        with self._lock:
            conn = self._connect()
            for i in range(0, len(wanted), 500):
                chunk = wanted[i : i + 500]
                marks = ",".join("?" * len(chunk))
                for r in conn.execute(
                    f"SELECT cite_id, citekeys FROM word_cites WHERE cite_id IN ({marks})",
                    chunk,
                ):
                    out[r["cite_id"]] = str(r["citekeys"]).split(";")
        return out

    def replace_citekey_in_word_cites(self, mapping: dict[str, str]) -> int:
        """把登记里的旧 citekey 换成新的（换后去重保序）；返回改动的行数。"""
        if not mapping:
            return 0
        changed = 0
        with self._tx() as conn:
            for r in conn.execute("SELECT cite_id, citekeys FROM word_cites").fetchall():
                old = str(r["citekeys"]).split(";")
                new = list(dict.fromkeys(mapping.get(k, k) for k in old))
                if new != old:
                    conn.execute(
                        "UPDATE word_cites SET citekeys=? WHERE cite_id=?",
                        (";".join(new), r["cite_id"]),
                    )
                    changed += 1
        return changed

    def word_cites_touching(self, citekeys: Iterable[str]) -> dict[str, list[str]]:
        """含任一给定 citekey 的登记行（cite_id → citekeys）；供改名预览与回滚快照。"""
        keys = set(citekeys)
        with self._lock:
            rows = self._connect().execute("SELECT cite_id, citekeys FROM word_cites").fetchall()
        out: dict[str, list[str]] = {}
        for r in rows:
            parts = str(r["citekeys"]).split(";")
            if keys.intersection(parts):
                out[r["cite_id"]] = parts
        return out

    def restore_word_cites(self, rows: dict[str, list[str]]) -> None:
        """按快照把登记行的 citekeys 写回（回滚用）。"""
        with self._tx() as conn:
            for cite_id, keys in rows.items():
                conn.execute(
                    "UPDATE word_cites SET citekeys=? WHERE cite_id=?", (";".join(keys), cite_id)
                )

    # ---- triage / tag_colors / research_note_meta（阶段 10c） ----

    def triage_add(self, citekey: str) -> None:
        """入库提交成功时登记"待过目"；同 citekey 重入库则重置为未清除。"""
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO triage(citekey, added_at, cleared_at) VALUES(?,?,NULL)",
                (citekey, _now()),
            )

    def triage_list(self, *, include_cleared: bool = False) -> list[TriageRow]:
        """默认只列未清除的，新的在前。"""
        sql = "SELECT * FROM triage"
        if not include_cleared:
            sql += " WHERE cleared_at IS NULL"
        with self._lock:
            rows = self._connect().execute(sql + " ORDER BY added_at DESC, citekey").fetchall()
        return [TriageRow.model_validate(dict(r)) for r in rows]

    def triage_set_cleared(self, citekey: str, cleared: bool) -> bool:
        """清除或恢复；没有这一行返回 False。"""
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE triage SET cleared_at=? WHERE citekey=?",
                (_now() if cleared else None, citekey),
            )
            return cur.rowcount > 0

    def triage_delete(self, citekeys: Iterable[str]) -> int:
        keys = list(citekeys)
        with self._tx() as conn:
            n = 0
            for k in keys:
                n += conn.execute("DELETE FROM triage WHERE citekey=?", (k,)).rowcount
        return n

    def tag_colors(self) -> dict[str, str]:
        with self._lock:
            rows = self._connect().execute("SELECT tag, color FROM tag_colors").fetchall()
        return {r["tag"]: r["color"] for r in rows}

    def tag_color_set(self, tag: str, color: str | None) -> None:
        """color 为 None 表示恢复默认（删行）。"""
        with self._tx() as conn:
            if color is None:
                conn.execute("DELETE FROM tag_colors WHERE tag=?", (tag,))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO tag_colors(tag, color) VALUES(?,?)", (tag, color)
                )

    def tag_colors_restore(self, colors: dict[str, str]) -> None:
        """整表写回（回滚用）。"""
        with self._tx() as conn:
            conn.execute("DELETE FROM tag_colors")
            conn.executemany("INSERT INTO tag_colors(tag, color) VALUES(?,?)", list(colors.items()))

    def research_meta_touch(self, citekey: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO research_note_meta(citekey, updated_at) VALUES(?,?)",
                (citekey, _now()),
            )

    def research_meta_delete(self, citekeys: Iterable[str]) -> None:
        keys = list(citekeys)
        with self._tx() as conn:
            for k in keys:
                conn.execute("DELETE FROM research_note_meta WHERE citekey=?", (k,))

    def research_meta(self) -> dict[str, str]:
        with self._lock:
            rows = self._connect().execute("SELECT citekey, updated_at FROM research_note_meta")
            return {r["citekey"]: r["updated_at"] for r in rows.fetchall()}

    def rename_citekeys_aux(self, mapping: dict[str, str]) -> None:
        """citekey 改名或合并时同步 triage 与 research_note_meta；目标已有行则保留目标的。"""
        with self._tx() as conn:
            for table in ("triage", "research_note_meta"):
                for old, new in mapping.items():
                    if old == new:
                        continue
                    exists = conn.execute(
                        f"SELECT 1 FROM {table} WHERE citekey=?", (new,)
                    ).fetchone()
                    if exists:
                        conn.execute(f"DELETE FROM {table} WHERE citekey=?", (old,))
                    else:
                        conn.execute(f"UPDATE {table} SET citekey=? WHERE citekey=?", (new, old))
