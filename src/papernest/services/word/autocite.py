"""自动建议引用位置（规格 10 第 6 节）。

`run_autocite`（JobKind `word_autocite`）只读文档：读取在 `word_lock` 内且读完立即释放，
LLM 调用期间不持锁；`apply_autocite` 写文档，整个写入阶段持锁、一条撤销记录、最后刷新一次。
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services import word as W
from papernest.services.citations import BATCH_SIZE, CHUNK_CHARS, ClaimResult, Judged, analyze_text
from papernest.services.cite_ops import CITE_CONFIRM_THRESHOLD
from papernest.services.context import ServiceContext
from papernest.services.jobs import JobHandle, JobKind, get_job, register
from papernest.services.papers import PaperSelection, select_papers
from papernest.services.word._lock import word_lock
from papernest.services.word.locate import (
    Located,
    find_anchor_paragraph,
    has_citation,
    locate_claim,
    make_anchor,
    sentence_at,
    sentence_end_punct,
)
from papernest.services.word.port import (
    BIB_TAG,
    CITE_PREFIX,
    OBJECT_MARK,
    ControlRef,
    DocPort,
    ParagraphText,
)
from papernest.services.word.refresh import LibraryView, RefreshResult, cite_id_of, new_cite_id
from papernest.services.word.render import Run
from papernest.services.word.store import CiteEntry, DocStore

MIN_PARA_CHARS = 40
MAX_CLAIMS_PER_BLOCK = 5  # 规格 6.3 第 6 条的估算口径：每块论点上限
JOB_KIND = "word_autocite"
FINGERPRINT_WARNING = "文档在建议之后改动过，已重新定位"
_MARKER_RE = re.compile(r"【P\d+】")
_REF_HEADINGS = frozenset({"references", "reference", "bibliography", "参考文献"})
_PLACEHOLDER = [Run("[…]")]

__all__ = [
    "AutociteApplyResult",
    "AutociteChoice",
    "AutociteEstimate",
    "AutociteParams",
    "AutociteResult",
    "Suggestion",
    "apply_autocite",
    "estimate_autocite",
    "prepare_autocite",
    "run_autocite",
]


# ---- 参数与结果 ----


class AutociteParams(BaseModel):
    doc: str | None = None
    scope: Literal["document", "selection"] = "document"  # selection = 只看当前选中的段落
    selection: PaperSelection = Field(default_factory=PaperSelection)
    max_candidates: int = Field(default=30, ge=1, le=200)
    confirm: bool = False


class AutociteEstimate(BaseModel):
    document: str
    paragraphs: int  # 进入分析的段落数
    characters: int
    chunks: int
    estimated_calls_max: int
    threshold: int = CITE_CONFIRM_THRESHOLD
    needs_confirmation: bool
    selected_papers: int


class Suggestion(BaseModel):
    sid: str
    para_index: int  # 未定位到段落时为 -1
    sentence: str  # 控件占位已去掉
    anchor: str | None
    claim: str
    needs_citation: bool
    reason_if_not: str | None = None
    located: bool  # 句子与唯一锚点都找到了；否则只能手动插
    already_cited: bool = False
    support: list[Judged] = Field(default_factory=list)
    contradict: list[Judged] = Field(default_factory=list)
    default_keys: list[str] = Field(default_factory=list)


class AutociteResult(BaseModel):
    doc_key: str
    doc_fingerprint: str
    suggestions: list[Suggestion]
    skipped_paragraphs: int  # 因太短、标题、表格、参考文献部分等未送分析的非空段落数
    llm_calls: int = 0


class AutociteChoice(BaseModel):
    sid: str
    citekeys: list[str]


class NotLocated(BaseModel):
    sid: str
    sentence: str


class AutociteApplyResult(BaseModel):
    inserted: list[str]
    not_located: list[NotLocated]
    refresh: RefreshResult | None = None  # 一处都没插入时不刷新
    warnings: list[str] = Field(default_factory=list)
    document: str = ""


# ---- 取正文（规格 6.2） ----
# 注意：下面两个"标题样式段 / 参考文献标题段"判断是本文件的私有实现；
# 旧文档升级（legacy.py）也要用同样的判断，合并时由架构档统一成公共函数。


def _heading_level(style_name: str) -> int | None:
    """标题样式段返回级别（无数字取 1）；不是标题样式返回 None。"""
    name = style_name.strip()
    low = name.lower()
    if low in ("title", "标题") or low.startswith("heading") or name.startswith("标题"):
        m = re.search(r"(\d+)\s*$", name)
        return int(m.group(1)) if m else 1
    return None


def _is_ref_heading(text: str, heading: str) -> bool:
    t = "".join(text.split()).replace(OBJECT_MARK, "")
    if not t:
        return False
    h = "".join(heading.split())
    return t.lower() in _REF_HEADINGS or (bool(h) and t == h)


def _clean(text: str) -> str:
    return text.replace(OBJECT_MARK, "")


def body_paragraphs(
    paragraphs: list[ParagraphText], bib_ranges: list[tuple[int, int]], heading: str
) -> tuple[list[ParagraphText], int]:
    """规格 6.2：返回要分析的段落与被跳过的非空段落数。"""
    out: list[ParagraphText] = []
    skipped = 0
    in_refs = False
    refs_level: int | None = None  # 参考文献标题段本身的标题级别；非标题样式为 None
    for p in paragraphs:
        level = _heading_level(p.style_name)
        if in_refs:
            if level is not None and (refs_level is None or level <= refs_level):
                in_refs = False
            else:
                skipped += bool(_clean(p.text).strip())
                continue
        if _is_ref_heading(p.text, heading):
            in_refs, refs_level = True, level
            skipped += 1
            continue
        text = _clean(p.text).strip()
        if not text:
            continue
        in_bib = any(a <= p.index <= b for a, b in bib_ranges) or p.style_name in (
            "书目",
            "Bibliography",
        )
        if level is not None or in_bib or p.in_table or len(text) < MIN_PARA_CHARS:
            skipped += 1
            continue
        out.append(p)
    return out, skipped


@dataclass
class _Block:
    paragraphs: list[ParagraphText]
    text: str  # 交给 analyze_text 的文字：段落前加【P<index>】，控件占位已去掉


def build_blocks(paragraphs: list[ParagraphText], limit: int = CHUNK_CHARS) -> list[_Block]:
    """按段落顺序拼块，每块 ≤ limit 字符（含标记）；单段超长则单独成块。"""
    blocks: list[_Block] = []
    cur: list[ParagraphText] = []
    parts: list[str] = []
    size = 0
    for p in paragraphs:
        piece = f"【P{p.index}】{_clean(p.text).strip()}"
        add = len(piece) + (2 if parts else 0)
        if parts and size + add > limit:
            blocks.append(_Block(cur, "\n\n".join(parts)))
            cur, parts, size, add = [], [], 0, len(piece)
        cur.append(p)
        parts.append(piece)
        size += add
    if parts:
        blocks.append(_Block(cur, "\n\n".join(parts)))
    return blocks


def estimate_calls(blocks: int, max_candidates: int) -> int:
    """规格 6.3 第 6 条：块数（P07）+ 论点上限（每块 5 条）× ⌈max_candidates / 批大小⌉（P06）。"""
    return blocks + blocks * MAX_CLAIMS_PER_BLOCK * math.ceil(max_candidates / BATCH_SIZE)


def fingerprint(paragraphs: list[ParagraphText]) -> str:
    h = hashlib.sha256()
    for p in paragraphs:
        h.update(p.text.encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


# ---- 读文档（持锁、尽快释放） ----


@dataclass
class _Snapshot:
    key: str
    name: str
    paragraphs: list[ParagraphText]
    bib_ranges: list[tuple[int, int]] = field(default_factory=list)
    selection_para: int | None = None
    has_selection: bool = False


def _read_document(ctx: ServiceContext, doc: str | None, need_selection: bool) -> _Snapshot:
    with word_lock(), W._com(ctx):
        d = W.resolve_document(W._get_port(ctx), doc)
        paragraphs = d.paragraphs()
        bibs: list[tuple[int, int]] = []
        for c in d.controls():
            if c.tag == BIB_TAG and c.story == "main":
                n = c.text.count("\n") + 1 if c.text else 1
                bibs.append((c.para_index, c.para_index + n - 1))
        snap = _Snapshot(d.info.key, d.info.name, paragraphs, bibs)
        if need_selection:
            sel = d.selection()
            snap.selection_para, snap.has_selection = sel.para_index, sel.has_selection
    return snap


def _scope_paragraphs(snap: _Snapshot, params: AutociteParams) -> list[ParagraphText]:
    if params.scope == "document":
        return snap.paragraphs
    if not snap.has_selection or snap.selection_para is None:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "请先在 Word 里选中要分析的文字")
    # 端口只给选区末尾所在段，多段选区只取这一段（保守）
    return [p for p in snap.paragraphs if p.index == snap.selection_para]


def _prepare(
    ctx: ServiceContext, params: AutociteParams
) -> tuple[_Snapshot, list[_Block], int, AutociteEstimate]:
    snap = _read_document(ctx, params.doc, params.scope == "selection")
    heading = ctx.library.config.word.bibliography_heading
    body, skipped = body_paragraphs(_scope_paragraphs(snap, params), snap.bib_ranges, heading)
    blocks = build_blocks(body)
    calls = estimate_calls(len(blocks), params.max_candidates)
    est = AutociteEstimate(
        document=snap.name,
        paragraphs=len(body),
        characters=sum(len(b.text) for b in blocks),
        chunks=len(blocks),
        estimated_calls_max=calls,
        needs_confirmation=calls > CITE_CONFIRM_THRESHOLD,
        selected_papers=len(select_papers(ctx, params.selection)),
    )
    return snap, blocks, skipped, est


def _confirmation_error(est: AutociteEstimate) -> PaperNestError:
    return PaperNestError(
        ErrorCode.CONFIRMATION_REQUIRED,
        f"预计最多调用 LLM {est.estimated_calls_max} 次（超过 {CITE_CONFIRM_THRESHOLD} 次），"
        "需要确认后才会执行",
        {"estimated_calls": est.estimated_calls_max, "threshold": CITE_CONFIRM_THRESHOLD},
    )


def estimate_autocite(ctx: ServiceContext, params: AutociteParams) -> AutociteEstimate:
    """同步、无 LLM：段落数、字数、分块数、预计调用上限。"""
    return _prepare(ctx, params)[3]


def prepare_autocite(ctx: ServiceContext, params: AutociteParams) -> AutociteEstimate:
    """提交任务前的确认关口（与 `cite_ops.prepare_cite` 同机制）：超阈值且未确认 → 报错。"""
    est = estimate_autocite(ctx, params)
    if est.needs_confirmation and not params.confirm:
        raise _confirmation_error(est)
    return est


# ---- 任务 ----


def _suggestions_for_block(
    block: _Block, claims: list[ClaimResult], start_sid: int
) -> list[Suggestion]:
    pairs = [(p.index, p.text) for p in block.paragraphs]
    texts = dict(pairs)
    out: list[Suggestion] = []
    for n, c in enumerate(claims, start=start_sid):
        sid = f"s{n}"
        support = [j for j in c.judged if j.verdict == "support"]
        contradict = [j for j in c.judged if j.verdict == "contradict"]
        base = {
            "sid": sid,
            "claim": c.text,
            "needs_citation": c.needs_citation,
            "reason_if_not": c.reason_if_not,
            "support": support,
            "contradict": contradict,
            "default_keys": [support[0].citekey] if support else [],
        }
        hit: Located | None = locate_claim(_MARKER_RE.sub("", c.text), pairs)
        sent = sentence_at(texts[hit.para_index], hit.end - 1) if hit else None
        if hit is None or sent is None:
            out.append(
                Suggestion(**base, para_index=-1, sentence=c.text, anchor=None, located=False)
            )
            continue
        text = texts[hit.para_index]
        anchor = make_anchor(text, sent)
        out.append(
            Suggestion(
                **base,
                para_index=hit.para_index,
                sentence=_clean(text[sent.start : sent.end]),
                anchor=anchor,
                located=anchor is not None,
                already_cited=has_citation(text, sent),
            )
        )
    return out


def run_autocite(ctx: ServiceContext, params: AutociteParams, job: JobHandle) -> AutociteResult:
    ctx.require_llm()
    snap, blocks, skipped, est = _prepare(ctx, params)  # 读完文档即放锁
    if est.needs_confirmation and not params.confirm:
        raise _confirmation_error(est)
    selected = {r.citekey: r for r in select_papers(ctx, params.selection)}
    calls = [0]
    suggestions: list[Suggestion] = []
    total = len(blocks)
    job.progress(0, total, "")
    for i, block in enumerate(blocks):
        job.check_cancelled()
        job.progress(i, total, f"第 {i + 1}/{total} 块")
        claims = analyze_text(
            ctx,
            block.text,
            params.selection,
            params.max_candidates,
            job,
            mode="paragraph",
            calls=calls,
            selected=selected,
            report_progress=False,
        )
        suggestions += _suggestions_for_block(block, claims, len(suggestions) + 1)
    job.progress(total, total, "")
    return AutociteResult(
        doc_key=snap.key,
        doc_fingerprint=fingerprint(snap.paragraphs),
        suggestions=suggestions,
        skipped_paragraphs=skipped,
        llm_calls=calls[0],
    )


register(JobKind(name=JOB_KIND, params_model=AutociteParams, fn=run_autocite, resumable=False))


# ---- 写入（规格 6.4） ----


@dataclass
class _Item:
    sid: str
    sentence: str
    para: int
    pos: int  # 锚点在段落文字里的起点，用于从后往前写
    anchor: str
    keys: list[str]


def _load_result(ctx: ServiceContext, job_id: str) -> AutociteResult:
    rec = get_job(ctx, job_id)
    if rec.kind != JOB_KIND or rec.status != "succeeded" or rec.result is None:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"任务 {job_id} 不是已完成的自动建议任务",
            {"kind": rec.kind, "status": rec.status},
        )
    return AutociteResult.model_validate(rec.result)


def apply_autocite(
    ctx: ServiceContext, doc: str | None, job_id: str, choices: list[AutociteChoice]
) -> AutociteApplyResult:
    result = _load_result(ctx, job_id)
    by_sid = {s.sid: s for s in result.suggestions}
    view = W._lib_view(ctx)
    picked: dict[str, list[str]] = {}
    for ch in choices:
        if ch.sid not in by_sid:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, f"建议里没有 {ch.sid}", {"sid": ch.sid}
            )
        keys = list(dict.fromkeys(ch.citekeys))
        if not keys:
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, f"{ch.sid} 没有选文献")
        if len(keys) > W.MAX_CITE_KEYS:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                f"一处引用最多 {W.MAX_CITE_KEYS} 篇，{ch.sid} 选了 {len(keys)} 篇",
            )
        missing = [k for k in keys if view.get_item(k) is None]
        if missing:
            raise PaperNestError(
                ErrorCode.CITEKEY_NOT_FOUND,
                f"库里没有这些文献：{', '.join(missing)}",
                {"missing": missing},
            )
        picked.setdefault(ch.sid, keys)  # 同一 sid 重复给：取第一次
    out = AutociteApplyResult(inserted=[], not_located=[])
    cfg = ctx.library.config.word
    before_punct = cfg.cite_position == "before_punct"
    with W._session(ctx, doc, write=True) as d:
        if d.info.key != result.doc_key:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                "这份文档不是生成建议时的文档",
                {"expected": result.doc_key, "actual": d.info.key},
            )
        out.document = d.info.name
        paras = d.paragraphs()
        if fingerprint(paras) != result.doc_fingerprint:
            out.warnings.append(FINGERPRINT_WARNING)
        pairs = [(p.index, p.text) for p in paras if p.style_name not in ("书目", "Bibliography")]
        text_of = dict(pairs)
        items: list[_Item] = []
        for sid, keys in picked.items():
            s = by_sid[sid]
            idx = (
                find_anchor_paragraph(pairs, s.para_index, s.anchor)
                if s.located and s.anchor
                else None
            )
            if idx is None or s.anchor is None:
                out.not_located.append(NotLocated(sid=sid, sentence=s.sentence))
                continue
            items.append(_Item(sid, s.sentence, idx, text_of[idx].find(s.anchor), s.anchor, keys))
        if not items:
            return out
        store, warns = W._load_store(d)
        style = W._style_of(ctx, store)
        out.warnings += warns
        controls = {c.handle: c for c in d.controls()}
        by_para = {p.index: p for p in paras}
        done: list[str] = []
        with d.undo_record("PaperNest：自动插入引用"):
            # 从文档末尾往前写：先写的位置不会改变还没写的锚点（锚点只向前延伸）
            for it in sorted(items, key=lambda x: (x.para, x.pos), reverse=True):
                if _write_one(
                    ctx, d, store, view, controls, by_para[it.para], it, before_punct, out
                ):
                    done.append(it.sid)
                else:
                    out.not_located.append(NotLocated(sid=it.sid, sentence=it.sentence))
            if done:
                out.refresh = W._refresh(ctx, d, store, style, [])
        out.inserted = [sid for sid in picked if sid in done]
    return out


def _adjacent_control(para: ParagraphText, anchor: str, punct: str) -> str | None:
    """句末已紧贴的控件 handle：在标点之前（锚点末字符是占位）或标点之后。"""
    text = para.text
    at = text.find(anchor)
    if at < 0:
        return None
    end = at + len(anchor)
    pos = end - 1 if anchor.endswith(OBJECT_MARK) else None
    if pos is None and end + len(punct) < len(text) and text[end + len(punct)] == OBJECT_MARK:
        pos = end + len(punct)
    if pos is None:
        return None
    n = text[:pos].count(OBJECT_MARK)
    return para.controls[n] if n < len(para.controls) else None


def _write_one(
    ctx: ServiceContext,
    d: DocPort,
    store: DocStore,
    view: LibraryView,
    controls: dict[str, ControlRef],
    para: ParagraphText,
    it: _Item,
    before_punct: bool,
    out: AutociteApplyResult,
) -> bool:
    punct = sentence_end_punct(para.text, it.anchor)
    adj = _adjacent_control(para, it.anchor, punct)
    ctl = controls.get(adj) if adj else None
    new_id = new_cite_id()
    tag = CITE_PREFIX + new_id
    if ctl is not None and (old_id := cite_id_of(ctl.tag)) is not None:
        entry = next((c for c in store.cites if c.id == old_id), None)
        old_keys = list(entry.keys) if entry else view.word_cite(old_id)
        if old_keys:  # 合并进句末已有的引用（规格 5.2 的合并）
            keys = list(dict.fromkeys([*old_keys, *it.keys]))
            ctx.state.add_word_cite(new_id, keys)
            store.cites = [c for c in store.cites if c.id != old_id]
            store.cites.append(CiteEntry(new_id, tuple(keys)))
            d.replace_control(ctl.handle, tag, _PLACEHOLDER)
            return True
        out.warnings.append(f"{it.sid}：句末已有无法识别的引用，没有合并，已在句末另插一处")
    anchor = it.anchor if before_punct else it.anchor + punct
    handle = d.insert_control_after_anchor(it.para, anchor, before_punct, tag, _PLACEHOLDER)
    if handle is None:
        return False
    ctx.state.add_word_cite(new_id, it.keys)
    store.cites.append(CiteEntry(new_id, tuple(it.keys)))
    return True
