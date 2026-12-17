"""入库流水线：扫描与预览、执行（任务 `ingest`）、上传到 inbox（规格 05 第 3、9.4 节）。

并行段（线程池）：占用 → 抽文字 → 本地 DOI 预查 → LLM 抽取 → Crossref 核实，只写台账占用与抽取缓存。
串行段（写锁内逐篇）：查重 → 元数据缺失 → citekey → 落盘 → 台账与来源清理，见 `ingest_commit`。
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz

from papernest.adapters.base import M, PdfText, Tier
from papernest.adapters.pdf_text import find_dois
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import sha256_file
from papernest.core.textsim import normalize_title
from papernest.prompts import ingest_extract
from papernest.services.context import ServiceContext
from papernest.services.ingest_commit import (
    Applied,
    MainItem,
    Prepared,
    SiRef,
    apply_prepared,
    log_internal_error,
)
from papernest.services.ingest_plan import (
    CANDIDATE_EXTS,
    AttachedItem,
    DuplicateItem,
    ErrorItem,
    InboxFile,
    IngestedItem,
    IngestParams,
    IngestPlan,
    IngestReport,
    PlanFile,
    PlanRole,
    PlanStatus,
    SiBoundItem,
    SkippedItem,
    list_inbox,
    plan_ingest,
)
from papernest.services.ingest_resolve import resolve_metadata
from papernest.services.ingest_si import CREDENTIAL_CODES, handle_leftover_si
from papernest.services.jobs import JobHandle, JobKind, register, scrub_text

__all__ = [
    "CANDIDATE_EXTS",
    "UPLOAD_EXTS",
    "AttachedItem",
    "DuplicateItem",
    "ErrorItem",
    "IngestParams",
    "IngestPlan",
    "IngestReport",
    "InboxFile",
    "IngestedItem",
    "PlanFile",
    "PlanRole",
    "PlanStatus",
    "SiBoundItem",
    "SkippedItem",
    "add_to_inbox",
    "build_extraction_user",
    "check_upload_name",
    "extract_with_cache",
    "list_inbox",
    "load_si_texts",
    "max_upload_bytes",
    "plan_ingest",
    "prepare_main",
    "run_ingest",
]

_log = logging.getLogger(__name__)
_CREDENTIAL_CODES = CREDENTIAL_CODES
# pdfium 不是线程安全的；文字抽取串行化，耗时的 LLM 调用仍然并行
_PDF_LOCK = threading.Lock()
_LOCAL_DOI_TITLE_RATIO = 90


# ---- 并行段 ----


class CountingLLM:
    """数实际发出的 LLM 请求（缓存命中不算）。

    每次 complete_json/complete_text 至少一次请求；适配器每报一次"重试"或"修正轮"
    事件，说明又多发了一次请求，同样计入。
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.calls = 0
        self.repair_rounds = 0
        self._lock = threading.Lock()

    def complete_json(
        self,
        tier: Tier,
        system: str,
        user: str,
        schema: type[M],
        *,
        job_id: str | None = None,
        on_event: Callable[[str], None] | None = None,
        thinking: bool = True,
        timeout: float | None = None,
    ) -> M:
        with self._lock:
            self.calls += 1

        def hook(text: str) -> None:
            with self._lock:
                self.calls += 1
                if text.startswith("修正轮"):
                    self.repair_rounds += 1
            if on_event is not None:
                on_event(text)

        return self._inner.complete_json(
            tier,
            system,
            user,
            schema,
            job_id=job_id,
            on_event=hook,
            thinking=thinking,
            timeout=timeout,
        )

    def complete_text(
        self, tier: Tier, system: str, user: str, *, job_id: str | None = None
    ) -> str:
        with self._lock:
            self.calls += 1
        return self._inner.complete_text(tier, system, user, job_id=job_id)


def build_system_prompt(ctx: ServiceContext) -> str:
    cfg = ctx.library.config
    profile_path = ctx.library.root / "profile.md"
    profile = profile_path.read_text(encoding="utf-8-sig") if profile_path.is_file() else None
    tags = [(t.name, t.description) for t in ctx.vocab.tags]
    return ingest_extract.render_system(tags, profile, cfg.note.sections, cfg.note.language)


def _local_doi_match(ctx: ServiceContext, page1: str) -> str | None:
    """第 1 页的 DOI 命中库内某篇，且该篇标题也出现在第 1 页 → 重复（零 LLM 成本）。"""
    norm_page = normalize_title(page1)
    for doi in find_dois(page1):
        for hit in ctx.index.find_by_doi(doi):
            row = ctx.index.get(hit)
            if row is not None and (
                fuzz.partial_ratio(normalize_title(row.title), norm_page) >= _LOCAL_DOI_TITLE_RATIO
            ):
                return hit
    return None


def _local_ambiguous(ctx: ServiceContext, match: str) -> bool:
    """命中的条目没有主文件、且同一 DOI 对应多篇：不能自动挂，也不能直接丢，交给完整流程开审核。"""
    row = ctx.index.get(match)
    if row is None or not row.doi or row.entry_type == "webpage":
        return False
    return ctx.library.main_file(match) is None and len(ctx.index.find_by_doi(row.doi)) > 1


def _usable_si(si: Sequence[SiRef]) -> list[SiRef]:
    """能读文字的 SI（旧版 .doc 不支持，直接排除）。"""
    return [s for s in si if s.path.suffix.lower() != ".doc"]


def extraction_cache_key(sha: str, si: Sequence[SiRef] = ()) -> str:
    """抽取缓存键：无 SI 时是主文 sha；有 SI 时是 sha256("<主文 sha>|<SI sha 字典序以 | 连接>")。

    不含 .doc SI（读不出文字，不影响输入），这样键只取决于实际可能附上的内容。
    """
    shas = sorted(s.sha256 for s in _usable_si(si))
    if not shas:
        return sha
    return hashlib.sha256(f"{sha}|{'|'.join(shas)}".encode()).hexdigest()


def _si_log(ctx: ServiceContext, job_id: str | None, name: str | None, msg: str) -> None:
    if job_id:
        prefix = f"[{name}] " if name else ""
        ctx.state.job_log(job_id, scrub_text(f"{prefix}{msg}"))


def load_si_texts(
    ctx: ServiceContext,
    si: Sequence[SiRef],
    budget: int,
    job_id: str | None,
    name: str | None,
) -> list[tuple[str, str, int]]:
    """读各 SI 的文字，按 `budget`（SI 合计字符上限）依次截断；读不了的跳过并写 job_log。"""
    out: list[tuple[str, str, int]] = []
    left = budget
    for s in si:
        if s.path.suffix.lower() == ".doc":
            _si_log(ctx, job_id, name, f"SI {s.path.name} 是旧版 .doc，不支持读取文字，已跳过")
            continue
        if left <= 0:
            _si_log(ctx, job_id, name, f"SI {s.path.name} 因字符预算用尽未附上")
            continue
        try:
            with _PDF_LOCK:
                pdf = ctx.require_pdf_text().extract(s.path)
        except PaperNestError as e:
            if e.code in _CREDENTIAL_CODES:
                raise
            _si_log(ctx, job_id, name, f"SI {s.path.name} 读取文字失败，已跳过：{e.message}")
            continue
        si_text = pdf.text()
        if not si_text.strip():
            _si_log(ctx, job_id, name, f"SI {s.path.name} 没有可读文字（可能是扫描件），已跳过")
            continue
        shown = si_text[:left]
        left -= len(shown)
        out.append((s.path.name, shown, len(si_text)))
    return out


def build_extraction_user(
    ctx: ServiceContext,
    text: str,
    si: Sequence[SiRef],
    job_id: str | None,
    name: str | None = None,
    prefix: str = "",
) -> str:
    """P01 的 user 消息：主文先占 `max_fulltext_chars`，SI 按预算附在后面（规格 07 第 0.1 节）。

    入库与重生成共用，保证两处喂给模型的文字规则一致。`prefix` 是放在消息最开头的一行说明
    （网页快照的来源行，规格 10b 第 4 节）；只加在 user 消息，system 与 PROMPT_VERSION 不变。
    """
    cfg = ctx.library.config
    excerpt = text[: cfg.llm.max_fulltext_chars]
    # 主文先占预算；主文已占满则不附 SI
    si_budget = min(cfg.llm.max_si_chars, cfg.llm.max_fulltext_chars - len(excerpt))
    si_texts = load_si_texts(ctx, si, si_budget, job_id, name) if si_budget > 0 else []
    if si and not si_texts and si_budget <= 0:
        _si_log(ctx, job_id, name, "主文已占满字符预算，未附 SI")
    body = ingest_extract.render_user(excerpt, len(text), si_texts)
    return f"{prefix}\n\n{body}" if prefix else body


def extract_with_cache(
    ctx: ServiceContext,
    sha: str,
    text: str,
    system: str,
    section_ids: list[str],
    job_id: str | None,
    name: str | None = None,
    si: Sequence[SiRef] = (),
    prefix: str = "",
) -> ingest_extract.IngestExtraction:
    """P01 抽取。`si` 是抽取前已强配对的 SI，其文字附在主文之后（规格 07 第 0.1 节）。"""
    cfg = ctx.library.config
    model = cfg.llm.model_summarize
    schema = ingest_extract.schema_for(section_ids)
    key = extraction_cache_key(sha, si)
    cached = ctx.state.extract_cache_get(key, ingest_extract.PROMPT_VERSION, model)
    if cached is not None:
        try:
            return schema.model_validate(cached)
        except ValueError:
            pass  # 缓存格式过期，重新抽取
    user = build_extraction_user(ctx, text, si, job_id, name, prefix)

    def on_event(msg: str) -> None:
        _si_log(ctx, job_id, name, f"LLM {msg}")

    result = ctx.require_llm().complete_json(
        "summarize",
        system,
        user,
        schema,
        job_id=job_id,
        on_event=on_event,
    )
    ctx.state.extract_cache_put(
        key, ingest_extract.PROMPT_VERSION, model, result.model_dump(mode="json")
    )
    return result


def prepare_main(
    ctx: ServiceContext,
    item: MainItem,
    *,
    system: str,
    job_id: str | None,
    skip_non_journal: bool,
    check_local_duplicate: bool = True,
) -> Prepared:
    """第 3.3 节第 2–6 步。异常（含密钥错误）原样抛出，由调用方决定怎么落账。"""
    cfg = ctx.library.config
    section_ids = [s.id for s in cfg.note.sections]
    with _PDF_LOCK:
        pdf: PdfText = ctx.require_pdf_text().extract(item.path)
    if pdf.is_scanned:
        return Prepared(
            item=item, kind="needs_ocr", page_count=pdf.page_count, char_count=pdf.char_count
        )
    text = pdf.text()
    if check_local_duplicate:
        match = _local_doi_match(ctx, pdf.pages[0] if pdf.pages else "")
        if match is not None and not _local_ambiguous(ctx, match):
            return Prepared(
                item=item,
                kind="duplicate_local",
                match=match,
                text=text,  # 命中的条目没有主文件时，这份 PDF 会被挂回去（规格 10e 第 6.1 节）
                page_count=pdf.page_count,
                char_count=pdf.char_count,
            )
    model = cfg.llm.model_summarize
    ref = {
        "sha256": extraction_cache_key(item.sha256, item.si),
        "prompt_version": ingest_extract.PROMPT_VERSION,
        "model": model,
    }
    ex = extract_with_cache(
        ctx, item.sha256, text, system, section_ids, job_id, name=item.name, si=item.si
    )
    if ex.entry_type == "other" and skip_non_journal:
        return Prepared(item=item, kind="non_journal", text=text, extraction=ex, extract_ref=ref)
    resolved = resolve_metadata(ctx, ex, Path(item.name).stem)
    return Prepared(
        item=item, kind="ready", text=text, extraction=ex, resolved=resolved, extract_ref=ref
    )


@dataclass
class _Busy:
    item: MainItem


@dataclass
class _Fatal:
    item: MainItem
    error: PaperNestError


class _Claims:
    """本任务占用过的 sha256；结束时统一释放（已落账的行不是 in_progress，释放是空操作）。"""

    def __init__(self, ctx: ServiceContext, job_id: str) -> None:
        self._ctx = ctx
        self._job_id = job_id
        self._shas: list[str] = []
        self._lock = threading.Lock()

    def claim(self, sha: str, name: str) -> bool:
        if not self._ctx.state.ledger_claim(sha, name, self._job_id):
            return False
        with self._lock:
            self._shas.append(sha)
        return True

    def release_all(self) -> None:
        with self._lock:
            shas, self._shas = self._shas, []
        for sha in shas:
            self._ctx.state.ledger_release(sha, self._job_id)


def _work(
    ctx: ServiceContext,
    item: MainItem,
    *,
    claims: _Claims,
    stop: threading.Event,
    system: str,
    job_id: str,
    skip_non_journal: bool,
) -> Prepared | _Busy | _Fatal | None:
    if stop.is_set():
        return None
    if not claims.claim(item.sha256, item.name):
        return _Busy(item)
    item.si = [s for s in item.si if claims.claim(s.sha256, s.path.name)]
    try:
        return prepare_main(
            ctx, item, system=system, job_id=job_id, skip_non_journal=skip_non_journal
        )
    except PaperNestError as e:
        if e.code in _CREDENTIAL_CODES:
            stop.set()
            return _Fatal(item, e)
        return Prepared(item=item, kind="error", error_code=e.code, error_message=e.message)
    except Exception as e:  # noqa: BLE001 - 一篇出错不中断批次
        log_internal_error(ctx, job_id, item.name)
        return Prepared(
            item=item,
            kind="error",
            error_code=ErrorCode.INTERNAL.value,
            error_message=f"{type(e).__name__}: {e}",
        )


# ---- 执行（3.3） ----


class _ReportBuilder:
    def __init__(self) -> None:
        self.report = IngestReport()

    def add(self, name: str, path: Path, a: Applied) -> None:
        r = self.report
        if a.outcome == "ingested" and a.si_only:
            r.si_bound.append(
                SiBoundItem(source=name, path=str(path), citekey=a.citekey or "", dest=a.si_files)
            )
        elif a.outcome == "ingested":
            r.ingested.append(
                IngestedItem(
                    citekey=a.citekey or "",
                    source=name,
                    path=str(path),
                    si=a.si_files,
                    warnings=a.warnings,
                )
            )
        elif a.outcome == "attached":
            r.attached.append(
                AttachedItem(
                    source=name,
                    path=str(path),
                    citekey=a.citekey or "",
                    layer=a.layer or "doi",
                    si=a.si_files,
                    review_id=a.review_id,
                    warnings=a.warnings,
                )
            )
            if a.review_id:
                r.review.append(a.review_id)
        elif a.outcome == "duplicate":
            r.duplicates.append(
                DuplicateItem(source=name, path=str(path), match=a.match, layer=a.layer or "title")
            )
        elif a.outcome == "review":
            if a.review_id:
                r.review.append(a.review_id)
        else:
            r.errors.append(
                ErrorItem(source=name, path=str(path), code=a.error_code, message=a.error_message)
            )

    def skip(self, name: str, path: Path, reason: str, detail: str = "") -> None:
        self.report.skipped.append(
            SkippedItem(source=name, path=str(path), reason=reason, detail=detail)
        )


def run_ingest(ctx: ServiceContext, params: IngestParams, job: JobHandle) -> IngestReport:
    real_llm = ctx.require_llm()  # 没有密钥：在任何占用之前就失败
    cfg = ctx.library.config
    skip_non_journal = (
        cfg.ingest.skip_non_journal if params.skip_non_journal is None else params.skip_non_journal
    )
    system = build_system_prompt(ctx)  # 语言不支持等问题也在占用之前暴露
    job_id = job.job_id or "foreground"
    counting = CountingLLM(real_llm)
    ctx.llm = counting
    claims = _Claims(ctx, job_id)
    builder = _ReportBuilder()
    try:
        with ctx.library.write_lock():  # 不同连接同时 sync 同一个索引会撞主键
            ctx.index.sync()
        plan = plan_ingest(ctx, params)
        for f in plan.files:
            if f.status != "pending":
                builder.skip(f.name, f.path, f.reason or f.status, f.detail)

        mains = plan.pending_mains
        leftovers = [
            f
            for f in plan.files
            if f.status == "pending"
            and f.role in ("weak_si", "orphan_si", "si")
            and not (f.role == "si" and f.main in {m.path for m in mains})
        ]
        total = len(mains) + len(leftovers)
        done = 0
        job.progress(0, total, "")
        si_of: dict[Path, list[SiRef]] = {}
        for f in plan.files:
            if f.role == "si" and f.status == "pending" and f.main in {m.path for m in mains}:
                si_of.setdefault(f.main, []).append(SiRef(f.path, f.sha256))  # type: ignore[arg-type]
        items = [MainItem(m.path, m.sha256, m.name, list(si_of.get(m.path, []))) for m in mains]

        stop = threading.Event()
        workers = max(1, cfg.llm.max_concurrency)
        futures: list[tuple[MainItem, Future[Any]]] = []
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="papernest-ingest") as pool:
            try:
                for item in items:
                    futures.append(
                        (
                            item,
                            pool.submit(
                                _work,
                                ctx,
                                item,
                                claims=claims,
                                stop=stop,
                                system=system,
                                job_id=job_id,
                                skip_non_journal=skip_non_journal,
                            ),
                        )
                    )
                for item, fut in futures:
                    job.check_cancelled()
                    res = fut.result()
                    if res is None:
                        continue
                    if isinstance(res, _Busy):
                        builder.skip(item.name, item.path, "in_progress", "已被另一个任务占用")
                    elif isinstance(res, _Fatal):
                        ctx.state.ledger_put(
                            item.sha256, item.name, "error", None, str(res.error.code)
                        )
                        for s in item.si:
                            ctx.state.ledger_delete(s.sha256)
                        raise res.error
                    else:
                        builder.add(item.name, item.path, apply_prepared(ctx, res, job_id))
                    done += 1
                    job.progress(done, total, item.name)
            except BaseException:
                stop.set()
                for _item, fut in futures:
                    fut.cancel()
                raise

        for f in leftovers:
            job.check_cancelled()
            if not claims.claim(f.sha256, f.name):
                builder.skip(f.name, f.path, "in_progress", "已被另一个任务占用")
            else:
                builder.add(f.name, f.path, handle_leftover_si(ctx, f, job_id))
            done += 1
            job.progress(done, total, f.name)
    finally:
        claims.release_all()
        ctx.llm = real_llm
    builder.report.llm_calls = counting.calls
    builder.report.llm_repair_rounds = counting.repair_rounds
    _reconcile_wanted_quietly(ctx, job)
    return builder.report


def _reconcile_wanted_quietly(ctx: ServiceContext, job: JobHandle) -> None:
    """入库结束后回写待下载清单（规格 08 第 5.4 节）；出错只记日志，不影响入库结果。"""
    try:
        # 函数内 import：acquire 依赖本模块的 add_to_inbox，顶层互相 import 会成环
        from papernest.services.acquire import reconcile_wanted

        reconcile_wanted(ctx)
    except Exception as e:  # noqa: BLE001 - 回写失败不能让已完成的入库失败
        _log.warning("待下载清单回写失败", exc_info=True)
        job.log(f"待下载清单回写失败（入库结果不受影响）：{type(e).__name__}")


register(JobKind(name="ingest", params_model=IngestParams, fn=run_ingest, resumable=True))


# ---- 上传到 inbox（9.4） ----

_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_MAX_STEM = 150


def sanitize_filename(filename: str, data: bytes) -> str:
    last = re.split(r"[\\/]", filename)[-1]
    last = _BAD_CHARS.sub("", last).strip(" .")
    stem, dot, ext = last.rpartition(".")
    if not dot:
        stem, ext = last, ""
    stem = stem.strip(" .")[:_MAX_STEM].strip(" .")
    ext = ext.lower()
    if not stem or stem.upper() in _RESERVED_NAMES or last in ("", ".", ".."):
        stem = f"upload-{hashlib.sha256(data).hexdigest()[:8]}"
    return f"{stem}.{ext}" if ext else stem


UPLOAD_EXTS = (".pdf", ".docx", ".doc")


def check_upload_name(filename: str) -> None:
    """上传只收文献文件；按扩展名（不区分大小写）判断，不合格报 invalid_argument。"""
    last = re.split(r"[\/]", filename)[-1]
    if not last.lower().endswith(UPLOAD_EXTS):
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"只接受 {' '.join(UPLOAD_EXTS)} 文件：{last or '(空文件名)'}",
            {"filename": last, "allowed": list(UPLOAD_EXTS)},
        )


def max_upload_bytes(ctx: ServiceContext) -> int:
    return ctx.library.config.ingest.max_upload_mb * 1024 * 1024


def _safe_subdir(subdir: str) -> Path:
    """inbox 下的相对子目录；绝对路径、盘符、`..` 与非法字符一律拒绝。"""
    parts = [p for p in re.split(r"[\\/]", subdir) if p not in ("", ".")]
    bad = (
        not parts
        or subdir.startswith(("/", "\\"))
        or re.match(r"^[A-Za-z]:", subdir) is not None
        or any(p == ".." or _BAD_CHARS.search(p) or p != p.strip(" .") for p in parts)
    )
    if bad:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"inbox 子目录不合法：{subdir!r}", {"subdir": subdir}
        )
    return Path(*parts)


def add_to_inbox(
    ctx: ServiceContext, filename: str, data: bytes, *, subdir: str | None = None
) -> Path:
    """把文件放进 inbox/（或其下的 `subdir`）：文件名净化、不重复写、同名加 (2)、(3)。

    "相同内容"的判定始终扫整个 inbox，不限于 `subdir`；命中时返回已有文件的路径。
    """
    lib = ctx.library
    inbox = lib.root / "inbox"
    folder = inbox if subdir is None else inbox / _safe_subdir(subdir)
    name = sanitize_filename(filename, data)
    digest = hashlib.sha256(data).hexdigest()
    with lib.write_lock():
        inbox.mkdir(parents=True, exist_ok=True)
        for existing in sorted(inbox.rglob("*")):
            if (
                existing.is_file()
                and existing.stat().st_size == len(data)
                and sha256_file(existing) == digest
            ):
                return existing
        stem, dot, ext = name.rpartition(".")
        if not dot:
            stem, ext = name, ""
        target = folder / name
        n = 2
        while target.exists():
            target = folder / (f"{stem} ({n})" + (f".{ext}" if ext else ""))
            n += 1
        lib.atomic_write(target, data)
    return target
