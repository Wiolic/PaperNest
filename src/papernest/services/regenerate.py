"""重生成笔记（规格 07 第 4 节）：用 P01 重新读全文，只覆盖抽取类字段与正文小节。

保护字段（R27：citekey、title、authors、year、journal、doi、volume、issue、pages、entry_type、
tags、status、rating、related、si_files、added）一律不动。写回前比对笔记字节哈希，
读入后被用户改过的笔记跳过（`changed`）。可读导出 `exports/readable/` 不是真源，
重生成后只在结果里列为过期，不改不删。
"""

from __future__ import annotations

import hashlib
import traceback
from contextlib import suppress
from typing import Literal

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import CommitItem, WriteItem
from papernest.core.models import EntryType, Note, Section
from papernest.core.note_io import dump_note, parse_note
from papernest.core.state import task_input_hash
from papernest.core.vocab import Vocab
from papernest.prompts import ingest_extract
from papernest.services.context import ServiceContext
from papernest.services.ingest import (
    CountingLLM,
    build_extraction_user,
    build_system_prompt,
)
from papernest.services.ingest_commit import SiRef, strip_heading_echo
from papernest.services.ingest_si import CREDENTIAL_CODES
from papernest.services.ingest_web import web_source_line
from papernest.services.jobs import JobHandle, JobKind, register, scrub_text
from papernest.services.maintenance import run_txn, vocab_memory_hook
from papernest.services.papers import PaperSelection, select_papers

__all__ = [
    "RegenError",
    "RegenParams",
    "RegenPlan",
    "RegenResult",
    "RegenSkip",
    "RegenTarget",
    "plan_regenerate",
    "run_regenerate",
]

TASK = "regenerate"
SkipReason = Literal["read", "no_text", "up_to_date", "changed"]


class RegenParams(BaseModel):
    selection: PaperSelection = Field(default_factory=PaperSelection)
    include_read: bool = False
    limit: int = Field(default=20, ge=1)
    force: bool = False
    with_si: bool = True


class RegenTarget(BaseModel):
    citekey: str
    status: str
    text_source: Literal["text", "pdf"]  # text/ 里已有，或要从主文件重抽
    si_count: int = 0


class RegenSkip(BaseModel):
    citekey: str
    reason: SkipReason
    detail: str = ""


class RegenError(BaseModel):
    citekey: str
    code: str
    message: str


class RegenPlan(BaseModel):
    params: RegenParams
    targets: list[RegenTarget]
    skipped: list[RegenSkip]
    llm_calls: int  # 预计调用次数（不含修正轮）
    not_considered: int = 0  # 达到 limit 后没再检查的候选篇数
    warnings: list[str] = Field(default_factory=list)


class RegenResult(BaseModel):
    regenerated: list[str] = Field(default_factory=list)
    skipped: list[RegenSkip] = Field(default_factory=list)  # 含 changed
    errors: list[RegenError] = Field(default_factory=list)
    stale_readable: list[str] = Field(default_factory=list)  # 可读导出已过期的 citekey
    text_restored: list[str] = Field(default_factory=list)  # 从主文件重抽并写回 text/
    candidates_added: list[str] = Field(default_factory=list)  # 以 unreviewed 进词表的方法名
    not_considered: int = 0
    llm_calls: int = 0
    warnings: list[str] = Field(default_factory=list)


# ---- 输入文字 ----


def _read_text_cache(ctx: ServiceContext, citekey: str) -> str | None:
    path = ctx.library.text_path(citekey)
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    return text if text.strip() else None


def _si_refs(ctx: ServiceContext, citekey: str, with_si: bool) -> list[SiRef]:
    if not with_si:
        return []
    # 重生成不走缓存键，sha256 用不上，留空
    return [SiRef(p, "") for p in ctx.library.si_files(citekey)]


def _web_prefix(entry_type: str, site: str | None, url: str | None, accessed: object | None) -> str:
    """网页条目的 P01 用户消息来源行，与入库时一致（否则模型会按论文写）；其他类型为空。"""
    if entry_type != "webpage":
        return ""
    return web_source_line(site, url, None if accessed is None else str(accessed))


def _extract_main_text(ctx: ServiceContext, citekey: str) -> str:
    """从 papers/ 主文件抽文字；无主文件或扫描件报 source_missing，调用方当作"无 text/"。"""
    main = ctx.library.main_file(citekey)
    if main is None:
        raise PaperNestError(
            ErrorCode.SOURCE_MISSING, f"无 text/ 也无主文件：{citekey}", {"citekey": citekey}
        )
    pdf = ctx.require_pdf_text().extract(main)
    text = pdf.text()
    if pdf.is_scanned or not text.strip():
        raise PaperNestError(
            ErrorCode.SOURCE_MISSING, f"主文件没有可读文字（可能是扫描件）：{main.name}"
        )
    return text


def _input_hash(ctx: ServiceContext, user: str) -> str:
    return task_input_hash(
        user, ingest_extract.PROMPT_VERSION, ctx.library.config.llm.model_summarize
    )


# ---- 计划 ----


def plan_regenerate(ctx: ServiceContext, params: RegenParams) -> RegenPlan:
    rows = select_papers(ctx, params.selection)
    targets: list[RegenTarget] = []
    skipped: list[RegenSkip] = []
    considered = 0
    for row in rows:
        if len(targets) >= params.limit:
            break
        considered += 1
        ck = row.citekey
        if row.status == "read" and not params.include_read:
            skipped.append(RegenSkip(citekey=ck, reason="read", detail="已精读，默认不覆盖"))
            continue
        text = _read_text_cache(ctx, ck)
        si = _si_refs(ctx, ck, params.with_si)
        is_web = row.entry_type == "webpage"
        if text is None:
            # 网页的主文件是 HTML 快照，不能当 PDF 重抽
            if is_web or ctx.library.main_file(ck) is None:
                skipped.append(RegenSkip(citekey=ck, reason="no_text", detail="无 text/"))
                continue
            targets.append(
                RegenTarget(citekey=ck, status=row.status, text_source="pdf", si_count=len(si))
            )
            continue
        if not params.force:
            # 与执行时同一份输入算哈希
            prefix = _web_prefix(row.entry_type, row.journal, row.url, row.accessed)
            user = build_extraction_user(ctx, text, si, None, ck, prefix)
            if ctx.state.task_mark_should_skip(TASK, ck, _input_hash(ctx, user)):
                skipped.append(RegenSkip(citekey=ck, reason="up_to_date", detail="输入未变"))
                continue
        targets.append(
            RegenTarget(citekey=ck, status=row.status, text_source="text", si_count=len(si))
        )
    return RegenPlan(
        params=params,
        targets=targets,
        skipped=skipped,
        llm_calls=len(targets),
        not_considered=len(rows) - considered,
    )


# ---- 合并新旧笔记 ----


def _dedup(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for s in items:
        s = s.strip()
        if s and s.casefold() not in seen:
            seen.add(s.casefold())
            out.append(s)
    return out


def merge_note(
    ctx: ServiceContext, vocab: Vocab, old: Note, ex: ingest_extract.IngestExtraction
) -> tuple[Note, list[str]]:
    """只覆盖抽取类字段与配置里的正文小节；返回新笔记与新增的表征候选名。

    表征方法经 `Vocab.absorb_characterization`（与入库同一函数），候选加进传入的 `vocab`。
    """
    mapped, unmapped, new_candidates = vocab.absorb_characterization(ex.characterization)
    updates: dict[str, object] = {
        "keywords": _dedup(ex.keywords),
        "characterization": _dedup(mapped),
        "characterization_unmapped": _dedup(unmapped),
        # 模型没给（None / 空串）时保留旧值：宁可不更新也不把已有内容清空
        "type": ex.type if ex.type else old.paper.type,
        "methods": ex.methods if ex.methods else old.paper.methods,
        "system": ex.system if ex.system else old.paper.system,
    }
    paper = old.paper.model_copy(update=updates)
    preamble = [s for s in old.sections if s.id is None and s.heading == ""]
    unknown = [s for s in old.sections if s.id is None and s.heading != ""]
    body = [
        Section(
            id=c.id,
            heading=c.heading,
            content=strip_heading_echo(c.heading, ex.sections[c.id]),
        )
        for c in ctx.library.config.note.sections
    ]
    return Note(paper=paper, sections=[*preamble, *body, *unknown]), new_candidates


# ---- 执行 ----


def _log(job: JobHandle, citekey: str, msg: str) -> None:
    job.log(scrub_text(f"[{citekey}] {msg}"))


def _fail(
    ctx: ServiceContext, result: RegenResult, citekey: str, in_hash: str, code: str, message: str
) -> None:
    """旧笔记不动；只记失败标记（下次续跑会重试）。"""
    ctx.state.task_mark_put(TASK, citekey, in_hash, "error", message[:500])
    result.errors.append(RegenError(citekey=citekey, code=code, message=message))


def _regenerate_one(
    ctx: ServiceContext,
    params: RegenParams,
    citekey: str,
    system: str,
    schema: type[ingest_extract.IngestExtraction],
    job: JobHandle,
    result: RegenResult,
) -> None:
    lib = ctx.library
    note_path = lib.note_path(citekey)
    raw = note_path.read_bytes()
    before = hashlib.sha256(raw).hexdigest()
    old = parse_note(raw.decode("utf-8-sig"), lib.config.note.sections)
    if old.paper.status.value == "read" and not params.include_read:
        result.skipped.append(
            RegenSkip(citekey=citekey, reason="read", detail="已精读，默认不覆盖")
        )
        return

    paper = old.paper
    is_web = paper.entry_type == EntryType.WEBPAGE
    text = _read_text_cache(ctx, citekey)
    restored = False
    if text is None:
        try:
            if is_web:
                raise PaperNestError(
                    ErrorCode.SOURCE_MISSING, f"网页条目没有 text/ 正文：{citekey}"
                )
            text = _extract_main_text(ctx, citekey)
        except PaperNestError as e:
            if e.code in CREDENTIAL_CODES:
                raise
            result.skipped.append(RegenSkip(citekey=citekey, reason="no_text", detail="无 text/"))
            _log(job, citekey, f"无法取得全文文字：{e.message}")
            return
        restored = True

    si = _si_refs(ctx, citekey, params.with_si)
    prefix = _web_prefix(paper.entry_type.value, paper.journal, paper.url, paper.accessed)
    user = build_extraction_user(ctx, text, si, job.job_id, citekey, prefix)
    in_hash = _input_hash(ctx, user)
    if ctx.state.task_mark_should_skip(TASK, citekey, in_hash, params.force):
        result.skipped.append(RegenSkip(citekey=citekey, reason="up_to_date", detail="输入未变"))
        return

    try:
        ex = ctx.require_llm().complete_json(
            "summarize",
            system,
            user,
            schema,
            job_id=job.job_id,
            on_event=lambda m: _log(job, citekey, f"LLM {m}"),
        )
        if ex.entry_type == "other" and not is_web:
            raise PaperNestError(
                ErrorCode.LLM_OUTPUT_INVALID, "模型判断这不是学术文献，没有可写回的正文小节"
            )
    except PaperNestError as e:
        if e.code in CREDENTIAL_CODES:
            raise
        _fail(ctx, result, citekey, in_hash, str(e.code), e.message)
        return
    except Exception as e:  # noqa: BLE001 - 一篇出错不中断批次（校验异常等）
        with suppress(Exception):
            job.log(scrub_text(f"[{citekey}] internal 错误\n{traceback.format_exc()}"))
        _fail(ctx, result, citekey, in_hash, ErrorCode.INTERNAL.value, f"{type(e).__name__}: {e}")
        return

    with lib.write_lock():
        # 写回前在锁内重读：LLM 调用期间用户若改了笔记，整篇放弃
        if not note_path.is_file() or hashlib.sha256(note_path.read_bytes()).hexdigest() != before:
            result.skipped.append(
                RegenSkip(citekey=citekey, reason="changed", detail="笔记在重生成期间被修改")
            )
            _log(job, citekey, "笔记在重生成期间被修改，已跳过")
            return
        if restored:
            lib.atomic_write(lib.text_path(citekey), text)
            result.text_restored.append(citekey)
        old_vocab = ctx.vocab
        work_vocab = old_vocab.clone()
        note, candidates = merge_note(ctx, work_vocab, old, ex)
        steps: list[CommitItem] = []
        if candidates:
            vpath = lib.root / "vocab" / "characterization.yaml"
            steps.append(
                WriteItem(
                    vpath, work_vocab.render_characterization().encode("utf-8"), vpath.is_file()
                )
            )
            steps.append(vocab_memory_hook(ctx, old_vocab, work_vocab))
        steps.append(WriteItem(note_path, dump_note(note).encode("utf-8"), True))
        run_txn(ctx, steps, "regenerate")
        result.candidates_added.extend(c for c in candidates if c not in result.candidates_added)
    ctx.state.task_mark_put(TASK, citekey, in_hash, "done")
    result.regenerated.append(citekey)
    if (lib.root / "exports" / "readable" / f"{citekey}.md").is_file():
        result.stale_readable.append(citekey)


def run_regenerate(ctx: ServiceContext, params: RegenParams, job: JobHandle) -> RegenResult:
    real_llm = ctx.require_llm()  # 没有密钥：在任何调用之前就失败
    system = build_system_prompt(ctx)
    schema = ingest_extract.schema_for([s.id for s in ctx.library.config.note.sections])
    plan = plan_regenerate(ctx, params)
    result = RegenResult(skipped=list(plan.skipped), not_considered=plan.not_considered)
    counting = CountingLLM(real_llm)
    ctx.llm = counting
    total = len(plan.targets)
    job.progress(0, total, "")
    try:
        for i, target in enumerate(plan.targets, start=1):
            job.check_cancelled()
            try:
                _regenerate_one(ctx, params, target.citekey, system, schema, job, result)
            except PaperNestError as e:
                if e.code in CREDENTIAL_CODES:
                    raise
                result.errors.append(
                    RegenError(citekey=target.citekey, code=str(e.code), message=e.message)
                )
            job.progress(i, total, target.citekey)
    finally:
        ctx.llm = real_llm
    result.llm_calls = counting.calls
    return result


register(JobKind(name="regenerate", params_model=RegenParams, fn=run_regenerate, resumable=True))
