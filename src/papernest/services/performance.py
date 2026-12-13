"""性能数据抽取与查询（规格 07 第 5 节，P05）。

`plan_performance` 不调 LLM；`run_performance` 逐篇抽取，每 10 篇与结束时在库写锁内
一次性重写整个 `data/performance.csv`（删本批旧行与写新行在同一次原子写里）。
CSV 读写函数放在本模块；`services.maintenance` 复用这里的读写函数。
"""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import Library, WriteItem
from papernest.core.models import PERFORMANCE_COLUMNS, PerformanceRow
from papernest.core.state import task_input_hash
from papernest.prompts import performance_extract as P
from papernest.services.context import ServiceContext
from papernest.services.jobs import JobHandle, JobKind, register
from papernest.services.papers import PaperSelection, select_papers

TASK = "performance"
FLUSH_EVERY = 10
_NUMERIC = frozenset(P.NUMERIC_COLUMNS)
_CREDENTIAL_CODES = frozenset({ErrorCode.CREDENTIALS_MISSING, ErrorCode.CREDENTIALS_INVALID})

SkipReason = Literal["no_text", "up_to_date", "has_rows"]
Outcome = Literal["done", "empty", "error"]
TargetReason = Literal["new", "force", "input_changed", "retry"]


# ---- CSV 读写 ----


def perf_csv_path(lib: Library) -> Path:
    return lib.root / "data" / "performance.csv"


def read_perf_table(lib: Library) -> tuple[list[str], list[dict[str, str]]]:
    """data/performance.csv → (列名, 行)。文件不存在时返回标准列名与空行。

    严格按 UTF-8（允许 BOM）解码；遇非法字节报 `note_invalid` 并给出文件与字节位置，
    不再静默替换（旧系统用 `errors="replace"` 把污染埋掉了）。
    """
    path = perf_csv_path(lib)
    if not path.is_file():
        return list(PERFORMANCE_COLUMNS), []
    return parse_perf_csv(path.read_bytes(), path)


def parse_perf_csv(data: bytes, path: Path) -> tuple[list[str], list[dict[str, str]]]:
    """解析 performance 类 CSV 的字节；非 UTF-8 或 CSV 结构坏都报 `note_invalid`。"""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise PaperNestError(
            ErrorCode.NOTE_INVALID,
            f"performance.csv 含非 UTF-8 字节（位置 {e.start}），请先修复该文件：{path}",
            {"path": str(path), "byte_offset": e.start},
        ) from e
    try:
        reader = csv.DictReader(io.StringIO(text, newline=""))
        fields = list(reader.fieldnames or PERFORMANCE_COLUMNS)
        rows = [{k: (v or "") for k, v in r.items() if k is not None} for r in reader]
    except csv.Error as e:
        raise PaperNestError(
            ErrorCode.NOTE_INVALID,
            f"performance.csv 无法解析为 CSV（{e}），请先修复该文件：{path}",
            {"path": str(path)},
        ) from e
    return fields, rows


def render_perf_csv(fields: list[str], rows: list[dict[str, str]]) -> bytes:
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n", extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _row_n(row: dict[str, str]) -> int:
    tail = row.get("row_id", "").rpartition("#")[2]
    return int(tail) if tail.isdigit() else 0


def merge_perf_rows(
    old: list[dict[str, str]], replaced: dict[str, list[dict[str, str]]]
) -> list[dict[str, str]]:
    """删掉 `replaced` 里各 citekey 的旧行，加入新行，按 (citekey, n) 排序（稳定）。

    新行的 `row_id` 按该篇行序重排为 `<ck>#1..n`。
    """
    kept = [r for r in old if r.get("citekey", "") not in replaced]
    fresh: list[dict[str, str]] = []
    for ck, rows in replaced.items():
        for n, r in enumerate(rows, start=1):
            fresh.append({**r, "citekey": ck, "row_id": f"{ck}#{n}"})
    merged = kept + fresh
    merged.sort(key=lambda r: (r.get("citekey", ""), _row_n(r)))
    return merged


def write_perf_table(
    lib: Library, replaced: dict[str, list[dict[str, str]]], operation: str = "performance"
) -> None:
    """在写锁内：读全表 → 替换本批 citekey 的行 → 一次事务写回整个 CSV。

    走 `Library.commit_files`（内部已是"暂存后替换、失败回滚"），旧文件在任何一步失败时保持原样。
    """
    with lib.write_lock():
        fields, old = read_perf_table(lib)
        extra = [f for f in fields if f not in PERFORMANCE_COLUMNS]  # 保留未知的额外列
        merged = merge_perf_rows(old, replaced)
        content = render_perf_csv([*PERFORMANCE_COLUMNS, *extra], merged)
        path = perf_csv_path(lib)
        path.parent.mkdir(parents=True, exist_ok=True)
        lib.commit_files([WriteItem(path, content, overwrite=path.is_file())], operation)


def _fmt_num(v: float | None) -> str:
    if v is None:
        return ""
    return str(int(v)) if v.is_integer() and abs(v) < 1e15 else repr(v)


def _to_csv_row(row: P.PerfRowOut) -> dict[str, str]:
    d = row.model_dump()
    return {k: (_fmt_num(v) if k in P.NUMERIC_COLUMNS else str(v)) for k, v in d.items()}


# ---- 参数、计划、结果 ----


class PerfParams(BaseModel):
    selection: PaperSelection = Field(default_factory=PaperSelection)
    limit: int = Field(default=20, ge=1)
    force: bool = False


class PerfTarget(BaseModel):
    citekey: str
    reason: TargetReason
    chars: int  # 文字总长
    truncated: bool  # 超过 max_fulltext_chars，会被截断


class PerfSkip(BaseModel):
    citekey: str
    reason: SkipReason
    detail: str


class PerfPlan(BaseModel):
    selected: int  # 选择器命中的篇数
    targets: list[PerfTarget]
    skipped: list[PerfSkip]
    over_limit: int  # 本该处理但超过 limit 的篇数
    estimated_calls: int  # 每篇一次；修正轮另计，不在预估里
    model: str


class PerfPaperResult(BaseModel):
    citekey: str
    outcome: Outcome
    rows: int = 0
    detail: str = ""


class PerfResult(BaseModel):
    plan: PerfPlan
    papers: list[PerfPaperResult] = Field(default_factory=list)
    rows_written: int = 0
    llm_calls: int = 0  # 含重试与修正轮


def _read_text(lib: Library, citekey: str) -> str | None:
    p = lib.text_path(citekey)
    if not p.is_file():
        return None
    return p.read_bytes().decode("utf-8-sig", errors="replace")


def plan_performance(ctx: ServiceContext, params: PerfParams) -> PerfPlan:
    """列出目标篇与跳过原因，不调 LLM。"""
    lib = ctx.library
    cfg = lib.config.llm
    model = cfg.model_extract
    have_rows = {r["citekey"] for r in read_perf_table(lib)[1]}  # 先读：CSV 坏了先报 note_invalid
    rows = select_papers(ctx, params.selection)
    targets: list[PerfTarget] = []
    skipped: list[PerfSkip] = []
    for paper in rows:
        ck = paper.citekey
        text = _read_text(lib, ck)
        if text is None or not text.strip():
            # 只有题录的条目本来就没有全文：原因写"只有题录"（10e 第 7.3 节），仍用 no_text 这个码
            detail = "只有题录" if paper.note_basis is not None else f"缺少 text/{ck}.txt"
            skipped.append(PerfSkip(citekey=ck, reason="no_text", detail=detail))
            continue
        digest = task_input_hash(text[: cfg.max_fulltext_chars], P.PROMPT_VERSION, model)
        reason: TargetReason
        if params.force:
            reason = "force"
        else:
            mark = ctx.state.task_mark_get(TASK, ck)
            if ctx.state.task_mark_should_skip(TASK, ck, digest):
                assert mark is not None
                skipped.append(
                    PerfSkip(
                        citekey=ck,
                        reason="up_to_date",
                        detail=f"上次结果为 {mark.outcome}，输入未变",
                    )
                )
                continue
            if mark is None:
                if ck in have_rows:
                    skipped.append(
                        PerfSkip(
                            citekey=ck,
                            reason="has_rows",
                            detail="已有性能数据（未指定 force）",
                        )
                    )
                    continue
                reason = "new"
            else:
                reason = "retry" if mark.outcome == "error" else "input_changed"
        targets.append(
            PerfTarget(
                citekey=ck,
                reason=reason,
                chars=len(text),
                truncated=len(text) > cfg.max_fulltext_chars,
            )
        )
    over = max(0, len(targets) - params.limit)
    targets = targets[: params.limit]
    return PerfPlan(
        selected=len(rows),
        targets=targets,
        skipped=skipped,
        over_limit=over,
        estimated_calls=len(targets),
        model=model,
    )


# ---- 执行 ----


class _Pending(BaseModel):
    citekey: str
    outcome: Outcome
    digest: str
    rows: list[dict[str, str]] = Field(default_factory=list)
    detail: str = ""


def _flush(ctx: ServiceContext, batch: list[_Pending]) -> None:
    """先写 CSV，再写标记：中途崩溃时最坏是"有行无标记"，续跑会按"已有性能行"跳过。"""
    if not batch:
        return
    replaced = {p.citekey: p.rows for p in batch if p.outcome in ("done", "empty")}
    if replaced:
        write_perf_table(ctx.library, replaced)
    for p in batch:
        ctx.state.task_mark_put(TASK, p.citekey, p.digest, p.outcome, p.detail or None)


def run_performance(ctx: ServiceContext, params: PerfParams, job: JobHandle) -> PerfResult:
    llm = ctx.require_llm()  # 没有密钥：在任何处理之前就失败
    lib = ctx.library
    cfg = lib.config.llm
    plan = plan_performance(ctx, params)
    result = PerfResult(plan=plan)
    system = P.render_system()
    total = len(plan.targets)
    job.progress(0, total, "")
    # 旧行：force/重抽 0 行时用来判断"是否会抹掉已有数据"
    have_rows = {r["citekey"] for r in read_perf_table(lib)[1]}
    batch: list[_Pending] = []
    calls = 0

    def on_event(msg: str) -> None:
        nonlocal calls
        calls += 1  # 每个"重试"/"修正轮"事件对应多发出一次请求
        job.log(f"LLM {msg}")

    try:
        for i, target in enumerate(plan.targets):
            job.check_cancelled()
            ck = target.citekey
            job.progress(i, total, ck)
            text = _read_text(lib, ck) or ""
            excerpt = text[: cfg.max_fulltext_chars]
            digest = task_input_hash(excerpt, P.PROMPT_VERSION, cfg.model_extract)
            try:
                calls += 1
                out = llm.complete_json(
                    "extract",
                    system,
                    P.render_user(excerpt, len(text)),
                    P.PerfExtraction,
                    job_id=job.job_id,
                    on_event=on_event,
                )
            except PaperNestError as e:
                if e.code in _CREDENTIAL_CODES or e.code == ErrorCode.CANCELLED:
                    raise
                pend = _Pending(citekey=ck, outcome="error", digest=digest, detail=e.message[:300])
            except Exception as e:  # 单篇失败不影响其他篇
                pend = _Pending(
                    citekey=ck,
                    outcome="error",
                    digest=digest,
                    detail=f"{type(e).__name__}: {e}"[:300],
                )
            else:
                for n, r in enumerate(out.rows, start=1):
                    if r.sample_role_raw:
                        job.log(
                            f"[{ck}] 第 {n} 行 sample_role 无效（{r.sample_role_raw!r}），已置空"
                        )
                rows = [_to_csv_row(r) for r in out.rows]
                if not rows and ck in have_rows:
                    # 重抽得到 0 行不应抹掉已有数据：保留旧行，记 error 让用户知道
                    pend = _Pending(
                        citekey=ck,
                        outcome="error",
                        digest=digest,
                        detail="重抽得到 0 行，已保留旧行",
                    )
                else:
                    pend = _Pending(
                        citekey=ck,
                        outcome="done" if rows else "empty",
                        digest=digest,
                        rows=rows,
                    )
            if pend.outcome == "error":
                job.log(f"[{ck}] 失败：{pend.detail}")
            batch.append(pend)
            if len(batch) >= FLUSH_EVERY:
                _commit(ctx, batch, result, have_rows)
                batch = []
    except PaperNestError as e:
        # 取消或密钥失效：已完成的篇先落盘再退出，续跑时不必重抽
        if e.code in _CREDENTIAL_CODES or e.code == ErrorCode.CANCELLED:
            _commit(ctx, batch, result, have_rows)
        raise
    _commit(ctx, batch, result, have_rows)
    result.llm_calls = calls
    job.progress(total, total, "")
    return result


def _commit(
    ctx: ServiceContext, batch: list[_Pending], result: PerfResult, have_rows: set[str]
) -> None:
    _flush(ctx, batch)
    for p in batch:
        result.papers.append(
            PerfPaperResult(citekey=p.citekey, outcome=p.outcome, rows=len(p.rows), detail=p.detail)
        )
        result.rows_written += len(p.rows)
        if p.outcome == "done":
            have_rows.add(p.citekey)


register(JobKind(name="performance", params_model=PerfParams, fn=run_performance, resumable=True))


# ---- 查询 ----


class PerfQuery(BaseModel):
    """性能数据过滤条件，各条件取交集。"""

    selection: PaperSelection = Field(default_factory=PaperSelection)  # 空 = 不按文献过滤
    citekeys: list[str] = Field(default_factory=list)
    test_types: list[Literal["half-cell", "MEA", "full-cell", "unknown"]] = Field(
        default_factory=list
    )
    reaction: str | None = None  # 忽略大小写整串相等
    electrolyte: str | None = None  # 忽略大小写子串
    # 数值列 → (下限, 上限)，含边界，None 不限；值为 null 的行不满足范围条件
    ranges: dict[str, tuple[float | None, float | None]] = Field(default_factory=dict)
    sample_role: Literal["main", "control"] | None = None  # None 不过滤；空值行不满足
    limit: int | None = Field(default=None, ge=1)


def query_performance(ctx: ServiceContext, filters: PerfQuery) -> list[PerformanceRow]:
    """按条件查性能行，按 (citekey, n) 排序。"""
    bad = [c for c in filters.ranges if c not in _NUMERIC]
    if bad:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"范围条件只能用数值列：{', '.join(bad)}",
            {"columns": bad, "allowed": sorted(_NUMERIC)},
        )
    ctx.index.sync()
    citekeys: set[str] | None = set(filters.citekeys) if filters.citekeys else None
    if not filters.selection.is_empty():
        picked = {r.citekey for r in select_papers(ctx, filters.selection)}
        citekeys = picked if citekeys is None else citekeys & picked
    rows = ctx.index.performance_rows(
        citekeys=sorted(citekeys) if citekeys is not None else None,
        test_types=filters.test_types or None,
        reaction=filters.reaction,
        electrolyte_contains=filters.electrolyte,
        ranges=filters.ranges or None,
        sample_role=filters.sample_role,
    )
    rows.sort(key=lambda r: (r.citekey, _row_n({"row_id": r.row_id})))
    return rows[: filters.limit] if filters.limit else rows
