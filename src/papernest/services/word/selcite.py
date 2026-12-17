"""选中文字引文献（规格 10g）。

`read_selection_target` 同步读 Word 里选中的一句（或光标所在句），不调 LLM、读完即放锁；
`run_cite_selection`（JobKind `word_cite_selection`）把这句当一个论点找支持文献；
`apply_cite_selection` 把选定文献插到该句句末（找不到句末时才退回光标处）。
"""

from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from typing import Final

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services import word as W
from papernest.services.citations import ClaimResult, Judged, analyze_text
from papernest.services.cite_ops import CiteRequest, prepare_cite
from papernest.services.context import ServiceContext
from papernest.services.jobs import JobHandle, JobKind, get_job, register
from papernest.services.papers import PaperSelection, select_papers
from papernest.services.word._lock import word_lock
from papernest.services.word.autocite import (
    FINGERPRINT_WARNING,
    bib_ranges_of,
    classify_paragraphs,
)
from papernest.services.word.locate import (
    find_anchor_paragraph,
    has_citation,
    locate_claim,
    make_anchor,
    sentence_at,
    split_sentences,
)
from papernest.services.word.port import OBJECT_MARK
from papernest.services.word.refresh import RefreshResult
from papernest.services.word.sentence_insert import insert_at_sentence_end

JOB_KIND: Final = "word_cite_selection"
MIN_CHARS = 8
MAX_CHARS = 600
TOP_SUPPORT = 5
# 选区含多句（10g ★ 验收用户定：整段选中时分句插）：逐句找文献、各插各的句末
MAX_PARA_CHARS = 2000
MAX_PARTS = 6
PART_CANDIDATES = 10  # 每句的候选上限：几句同时跑，压住总耗时
PART_TOP = 3  # 小窗里每句列几条

__all__ = [
    "JOB_KIND",
    "SelCiteApplyResult",
    "SelCiteParams",
    "SelCitePart",
    "SelCitePartResult",
    "SelCiteResult",
    "SelCiteTarget",
    "activate_document",
    "apply_cite_selection",
    "apply_cite_selection_job",
    "apply_cite_selection_parts",
    "load_cite_selection_result",
    "prepare_cite_selection",
    "read_selection_target",
    "run_cite_selection",
]

# 不能在这些位置的段落里选（对应 classify_paragraphs 的 kind）
_REJECT_KINDS = {
    "heading": "标题里不能引用文献，请选正文里的句子",
    "table": "表格里的文字不能这样引用，请选正文里的句子",
    "bib": "这是参考文献表，请选正文里的句子",
    "refs": "这是参考文献部分，请选正文里的句子",
}


class SelCiteParams(BaseModel):
    doc: str | None = None
    selection: PaperSelection = Field(default_factory=PaperSelection)
    max_candidates: int = Field(default=20, ge=1, le=200)  # 10g ★ 验收：要快，30 → 20
    keywords: list[str] = Field(default_factory=list)
    # 规格没列：max_candidates 过大时的确认标志，与自动建议、cite 的机制一致（见 STATUS 待决）
    confirm: bool = False


class SelCitePart(BaseModel):
    """选区里的一句（选区含两句以上时才有）。"""

    sentence: str
    anchor: str | None  # None = 定位不到句末：这句不插
    already_cited: bool


class SelCiteTarget(BaseModel):
    doc_key: str
    document: str
    para_index: int
    sentence: str  # 要找文献的文字（选区文字或光标所在句），控件占位已去掉
    anchor: str | None  # 句末锚点；None = 定位不到，只能插在光标处
    already_cited: bool
    para_fingerprint: str  # 该段文字 sha256
    # 选区含两句以上时逐句；空 = 单句。`sentence`/`anchor` 仍是整段文字与最后一句的锚点，
    # 只认单句的入口（卡片、REST、MCP）照旧插到最后一句句末
    parts: list[SelCitePart] = Field(default_factory=list)


class SelCitePartResult(BaseModel):
    part: int  # 在 target.parts 里的下标
    claim: ClaimResult
    support: list[Judged] = Field(default_factory=list)  # 前 PART_TOP 条
    contradict: list[Judged] = Field(default_factory=list)
    default_keys: list[str] = Field(default_factory=list)


class SelCiteResult(BaseModel):
    target: SelCiteTarget
    claim: ClaimResult
    support: list[Judged] = Field(default_factory=list)  # 前 5 条
    contradict: list[Judged] = Field(default_factory=list)
    default_keys: list[str] = Field(default_factory=list)  # 第一条 support；没有则空
    llm_calls: int = 0
    parts: list[SelCitePartResult] = Field(default_factory=list)  # 多句时逐句；claim 等取最后一句


class SelCiteApplyResult(BaseModel):
    inserted: bool = False
    at_caret: bool = False  # 没有句末锚点，插在了光标处
    not_located: bool = False  # 句子找不到了，没有写文档
    rendered_text: str = ""
    refresh: RefreshResult | None = None
    warnings: list[str] = Field(default_factory=list)
    document: str = ""
    inserted_parts: int = 0  # 多句：插了几句
    skipped_parts: int = 0  # 多句：勾了但没插上的句数（句子找不到了）


CARET_MOVED_WARNING = "光标已经离开那句话，请回到原句重新选中后再按快捷键"


def _clean(text: str) -> str:
    return text.replace(OBJECT_MARK, "")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---- 取目标 ----


def read_selection_target(ctx: ServiceContext, doc: str | None) -> SelCiteTarget:
    with word_lock(), W._com(ctx):
        d = W.resolve_document(W._get_port(ctx), doc)
        sel = d.selection()
        if sel.para_index < 0:
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "只能在正文里选")
        if not sel.single_paragraph:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                "一次只选一句（选区跨段了）。整段或多段请用 Word 页的自动建议",
            )
        raw = sel.text if sel.has_selection else d.sentence_at_caret()
        paragraphs = d.paragraphs()
        bibs = bib_ranges_of(d.controls())
        key, name = d.info.key, d.info.name
    heading = ctx.library.config.word.bibliography_heading
    kind = next(
        (k for p, k in classify_paragraphs(paragraphs, bibs, heading) if p.index == sel.para_index),
        "body",
    )
    if kind in _REJECT_KINDS:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, _REJECT_KINDS[kind], {"kind": kind})
    text = _clean(raw).strip()
    if len(text) < MIN_CHARS:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "选中的文字太短")
    if len(text) > MAX_PARA_CHARS:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"选得太长（>{MAX_PARA_CHARS} 字），请少选几句；整篇用自动建议",
            {"length": len(text)},
        )
    para_text = next((p.text for p in paragraphs if p.index == sel.para_index), "")
    anchor: str | None = None
    cited = False
    hit = locate_claim(text, [(sel.para_index, para_text)])
    sent = sentence_at(para_text, hit.end - 1) if hit else None
    parts: list[SelCitePart] = []
    if hit is not None and sent is not None:
        cited = has_citation(para_text, sent)
        # 同一句话在段里出现不止一次时分不清选的是哪处：保守起见不给锚点
        unique = para_text.count(para_text[hit.start : hit.end]) == 1
        if unique:
            anchor = make_anchor(para_text, sent)
            parts = _parts_of(para_text, hit.start, hit.end)
    if len(parts) > MAX_PARTS:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"一次最多选 {MAX_PARTS} 句，现在 {len(parts)} 句；整段多句请用自动建议",
            {"sentences": len(parts)},
        )
    if not parts and len(text) > MAX_CHARS:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"选得太长（>{MAX_CHARS} 字），请只选一句；整段用自动建议",
            {"length": len(text)},
        )
    return SelCiteTarget(
        doc_key=key,
        document=name,
        para_index=sel.para_index,
        sentence=text,
        anchor=anchor,
        already_cited=cited,
        para_fingerprint=_sha(para_text),
        parts=parts,
    )


def _parts_of(para_text: str, start: int, end: int) -> list[SelCitePart]:
    """选区 [start, end) 碰到的句子；不足两句返回空（按单句处理）。过短的句子不算。"""
    out: list[SelCitePart] = []
    for s in split_sentences(para_text):
        if s.end <= start or s.start >= end:
            continue
        body = _clean(para_text[s.start : s.end]).strip()
        if len(body) < MIN_CHARS:
            continue
        out.append(
            SelCitePart(
                sentence=body,
                anchor=make_anchor(para_text, s),
                already_cited=has_citation(para_text, s),
            )
        )
    return out if len(out) >= 2 else []


# ---- 任务 ----


def prepare_cite_selection(ctx: ServiceContext, params: SelCiteParams) -> SelCiteTarget:
    """提交任务前的同步检查：要 LLM、读得到选区、超阈值须确认（入口层据此直接报错，不进任务）。"""
    ctx.require_llm()
    target = read_selection_target(ctx, params.doc)
    # 超阈值的确认与文案复用 cite_ops；句子模式只有一条论点
    prepare_cite(
        ctx,
        CiteRequest(
            text=target.sentence,
            mode="sentence",
            keywords=params.keywords,
            selection=params.selection,
            max_candidates=params.max_candidates,
            confirm=params.confirm,
        ),
    )
    return target


def run_cite_selection(ctx: ServiceContext, params: SelCiteParams, job: JobHandle) -> SelCiteResult:
    target = prepare_cite_selection(ctx, params)
    if target.parts:
        return _run_parts(ctx, params, target, job)
    calls = [0]
    claims = analyze_text(
        ctx,
        target.sentence,
        params.selection,
        params.max_candidates,
        job,
        mode="sentence",
        keywords=params.keywords,
        calls=calls,
        fast=True,
    )
    if len(claims) != 1:
        raise PaperNestError(ErrorCode.INTERNAL, f"句子模式应只有一条论点，实际 {len(claims)} 条")
    claim = claims[0]
    support = [j for j in claim.judged if j.verdict == "support"]
    contradict = [j for j in claim.judged if j.verdict == "contradict"]
    top = support[:TOP_SUPPORT]
    return SelCiteResult(
        target=target,
        claim=claim,
        support=top,
        contradict=contradict,
        default_keys=[top[0].citekey] if top else [],
        llm_calls=calls[0],
    )


def _run_parts(
    ctx: ServiceContext, params: SelCiteParams, target: SelCiteTarget, job: JobHandle
) -> SelCiteResult:
    """多句：每句当一个论点，几句同时跑（每句内部的各批也并发，总并发由 LLM 客户端限流）。"""
    selected = {r.citekey: r for r in select_papers(ctx, params.selection)}
    n_cand = min(params.max_candidates, PART_CANDIDATES)

    def one(i: int) -> tuple[ClaimResult, int]:
        calls = [0]
        claims = analyze_text(
            ctx,
            target.parts[i].sentence,
            params.selection,
            n_cand,
            job,
            mode="sentence",
            keywords=params.keywords,
            calls=calls,
            selected=selected,
            report_progress=False,
            fast=True,
        )
        if len(claims) != 1:
            raise PaperNestError(
                ErrorCode.INTERNAL, f"句子模式应只有一条论点，实际 {len(claims)} 条"
            )
        return claims[0], calls[0]

    with ThreadPoolExecutor(max_workers=len(target.parts)) as pool:
        outs = [f.result() for f in [pool.submit(one, i) for i in range(len(target.parts))]]
    results: list[SelCitePartResult] = []
    for i, (claim, _n) in enumerate(outs):
        support = [j for j in claim.judged if j.verdict == "support"]
        top = support[:PART_TOP]
        results.append(
            SelCitePartResult(
                part=i,
                claim=claim,
                support=top,
                contradict=[j for j in claim.judged if j.verdict == "contradict"],
                default_keys=[top[0].citekey] if top else [],
            )
        )
    last = results[-1]
    return SelCiteResult(
        target=target,
        claim=last.claim,
        support=last.support,
        contradict=last.contradict,
        default_keys=last.default_keys,
        llm_calls=sum(n for _c, n in outs),
        parts=results,
    )


register(JobKind(name=JOB_KIND, params_model=SelCiteParams, fn=run_cite_selection, resumable=False))


# ---- 写入 ----


def apply_cite_selection(
    ctx: ServiceContext, target: SelCiteTarget, citekeys: list[str]
) -> SelCiteApplyResult:
    keys = list(dict.fromkeys(citekeys))
    if not keys:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "请至少选择一篇文献")
    if len(keys) > W.MAX_CITE_KEYS:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"一处引用最多 {W.MAX_CITE_KEYS} 篇，当前 {len(keys)} 篇",
            {"max": W.MAX_CITE_KEYS},
        )
    view = W._lib_view(ctx)
    missing = [k for k in keys if view.get_item(k) is None]
    if missing:
        raise PaperNestError(
            ErrorCode.CITEKEY_NOT_FOUND,
            f"库里没有这些文献：{', '.join(missing)}",
            {"missing": missing},
        )
    out = SelCiteApplyResult(document=target.document)
    if target.anchor is None:
        # 取目标时就没定位到句末：插在当前光标处（即选区末尾），由界面提示。
        # 等结果期间用户可能已在 Word 里点到别处（小窗不抢焦点），光标不在原段或原段改过就不插
        with W._session(ctx, target.doc_key, write=False) as d:
            sel = d.selection()
            cur = next((p.text for p in d.paragraphs() if p.index == sel.para_index), None)
        if (
            sel.para_index != target.para_index
            or cur is None
            or _sha(cur) != target.para_fingerprint
        ):
            out.not_located = True
            out.warnings.append(CARET_MOVED_WARNING)
            return out
        res = W.insert_citation(ctx, target.doc_key, keys, merge_adjacent=True)
        out.inserted, out.at_caret = True, True
        out.rendered_text, out.refresh = res.rendered_text, res.refresh
        out.warnings = list(res.refresh.warnings)
        return out
    with W._session(ctx, target.doc_key, write=True) as d:
        if d.info.key != target.doc_key:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                "这份文档不是取选区时的文档",
                {"expected": target.doc_key, "actual": d.info.key},
            )
        out.document = d.info.name
        paras = d.paragraphs()
        pairs = [(p.index, p.text) for p in paras if p.style_name not in ("书目", "Bibliography")]
        idx = find_anchor_paragraph(pairs, target.para_index, target.anchor)
        if idx is None:
            out.not_located = True
            out.warnings.append("那句话改动过，找不到了，请重新选中")
            return out
        para = next(p for p in paras if p.index == idx)
        if _sha(para.text) != target.para_fingerprint:
            out.warnings.append(FINGERPRINT_WARNING)
        store, warns = W._load_store(d)
        out.warnings += warns
        style = W._style_of(ctx, store)
        controls = {c.handle: c for c in d.controls()}
        before_punct = ctx.library.config.word.cite_position == "before_punct"
        with d.undo_record("PaperNest：插入引用"):
            cite_id = insert_at_sentence_end(
                ctx, d, store, view, controls, para, target.anchor, keys, before_punct,
                out.warnings, "这句",
            )  # fmt: skip
            if cite_id is None:
                out.not_located = True
                out.warnings.append("那句话改动过，找不到了，请重新选中")
                return out
            out.refresh = W._refresh(ctx, d, store, style, [])
        out.inserted = True
        out.rendered_text = next((c.text for c in d.controls() if c.tag.endswith(cite_id)), "")
    return out


def apply_cite_selection_parts(
    ctx: ServiceContext, target: SelCiteTarget, picks: dict[int, list[str]]
) -> SelCiteApplyResult:
    """多句：`picks` 是"句下标 → 文献"，每句插到它自己的句末；一条撤销记录、只刷新一次。

    从后往前插，前面句子的锚点不受后面插入影响；某句找不到了就跳过并提示，不退回光标处。
    """
    picks = {i: list(dict.fromkeys(k)) for i, k in picks.items() if k}
    if not picks:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "请至少选择一篇文献")
    for i, keys in picks.items():
        if not 0 <= i < len(target.parts):
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, f"没有第 {i + 1} 句", {"part": i})
        if len(keys) > W.MAX_CITE_KEYS:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                f"一处引用最多 {W.MAX_CITE_KEYS} 篇，第 {i + 1} 句勾了 {len(keys)} 篇",
                {"max": W.MAX_CITE_KEYS, "part": i},
            )
    view = W._lib_view(ctx)
    missing = sorted({k for keys in picks.values() for k in keys if view.get_item(k) is None})
    if missing:
        raise PaperNestError(
            ErrorCode.CITEKEY_NOT_FOUND,
            f"库里没有这些文献：{', '.join(missing)}",
            {"missing": missing},
        )
    out = SelCiteApplyResult(document=target.document)
    with W._session(ctx, target.doc_key, write=True) as d:
        if d.info.key != target.doc_key:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                "这份文档不是取选区时的文档",
                {"expected": target.doc_key, "actual": d.info.key},
            )
        out.document = d.info.name
        store, warns = W._load_store(d)
        out.warnings += warns
        style = W._style_of(ctx, store)
        before_punct = ctx.library.config.word.cite_position == "before_punct"
        first = True
        ids: list[str] = []
        with d.undo_record("PaperNest：插入引用"):
            for i in sorted(picks, reverse=True):
                part = target.parts[i]
                paras = d.paragraphs()
                pairs = [
                    (p.index, p.text) for p in paras if p.style_name not in ("书目", "Bibliography")
                ]
                idx = (
                    find_anchor_paragraph(pairs, target.para_index, part.anchor)
                    if part.anchor
                    else None
                )
                if idx is None:
                    out.skipped_parts += 1
                    out.warnings.append(f"第 {i + 1} 句找不到了，没有插")
                    continue
                para = next(p for p in paras if p.index == idx)
                if first and _sha(para.text) != target.para_fingerprint:
                    out.warnings.append(FINGERPRINT_WARNING)
                first = False
                controls = {c.handle: c for c in d.controls()}
                cite_id = insert_at_sentence_end(
                    ctx, d, store, view, controls, para, part.anchor or "", picks[i],
                    before_punct, out.warnings, f"第 {i + 1} 句",
                )  # fmt: skip
                if cite_id is None:
                    out.skipped_parts += 1
                    out.warnings.append(f"第 {i + 1} 句找不到了，没有插")
                    continue
                out.inserted_parts += 1
                ids.append(cite_id)
            if not ids:
                out.not_located = True
                return out
            out.refresh = W._refresh(ctx, d, store, style, [])
        out.inserted = True
        ctls = d.controls()
        out.rendered_text = "、".join(
            next((c.text for c in ctls if c.tag.endswith(cid)), "") for cid in reversed(ids)
        )
    return out


def load_cite_selection_result(ctx: ServiceContext, job_id: str) -> SelCiteResult:
    rec = get_job(ctx, job_id)
    if rec.kind != JOB_KIND or rec.status != "succeeded" or rec.result is None:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"任务 {job_id} 不是已完成的选中文字引文献任务",
            {"kind": rec.kind, "status": rec.status},
        )
    return SelCiteResult.model_validate(rec.result)


def apply_cite_selection_job(
    ctx: ServiceContext, job_id: str, citekeys: list[str]
) -> SelCiteApplyResult:
    """按任务结果里的 target 写入：调用方（MCP）不传 target，免得 agent 编造锚点。"""
    return apply_cite_selection(ctx, load_cite_selection_result(ctx, job_id).target, citekeys)


def activate_document(ctx: ServiceContext, doc_key: str | None) -> None:
    """把那份文档的 Word 窗口提到前台（插入成功后用）；不改文档、不动选区。"""
    with W._session(ctx, doc_key, write=False) as d:
        d.activate()
