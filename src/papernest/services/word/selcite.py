"""选中文字引文献（规格 10g）。

`read_selection_target` 同步读 Word 里选中的一句（或光标所在句），不调 LLM、读完即放锁；
`run_cite_selection`（JobKind `word_cite_selection`）把这句当一个论点找支持文献；
`apply_cite_selection` 把选定文献插到该句句末（找不到句末时才退回光标处）。
"""

from __future__ import annotations

import hashlib
from typing import Final

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services import word as W
from papernest.services.citations import ClaimResult, Judged, analyze_text
from papernest.services.cite_ops import CiteRequest, prepare_cite
from papernest.services.context import ServiceContext
from papernest.services.jobs import JobHandle, JobKind, get_job, register
from papernest.services.papers import PaperSelection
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
)
from papernest.services.word.port import OBJECT_MARK
from papernest.services.word.refresh import RefreshResult
from papernest.services.word.sentence_insert import insert_at_sentence_end

JOB_KIND: Final = "word_cite_selection"
MIN_CHARS = 8
MAX_CHARS = 600
TOP_SUPPORT = 5

__all__ = [
    "JOB_KIND",
    "SelCiteApplyResult",
    "SelCiteParams",
    "SelCiteResult",
    "SelCiteTarget",
    "activate_document",
    "apply_cite_selection",
    "apply_cite_selection_job",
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
    max_candidates: int = Field(default=30, ge=1, le=200)
    keywords: list[str] = Field(default_factory=list)
    # 规格没列：max_candidates 过大时的确认标志，与自动建议、cite 的机制一致（见 STATUS 待决）
    confirm: bool = False


class SelCiteTarget(BaseModel):
    doc_key: str
    document: str
    para_index: int
    sentence: str  # 要找文献的文字（选区文字或光标所在句），控件占位已去掉
    anchor: str | None  # 句末锚点；None = 定位不到，只能插在光标处
    already_cited: bool
    para_fingerprint: str  # 该段文字 sha256


class SelCiteResult(BaseModel):
    target: SelCiteTarget
    claim: ClaimResult
    support: list[Judged] = Field(default_factory=list)  # 前 5 条
    contradict: list[Judged] = Field(default_factory=list)
    default_keys: list[str] = Field(default_factory=list)  # 第一条 support；没有则空
    llm_calls: int = 0


class SelCiteApplyResult(BaseModel):
    inserted: bool = False
    at_caret: bool = False  # 没有句末锚点，插在了光标处
    not_located: bool = False  # 句子找不到了，没有写文档
    rendered_text: str = ""
    refresh: RefreshResult | None = None
    warnings: list[str] = Field(default_factory=list)
    document: str = ""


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
    if len(text) > MAX_CHARS:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"选得太长（>{MAX_CHARS} 字），请只选一句；整段用自动建议",
            {"length": len(text)},
        )
    para_text = next((p.text for p in paragraphs if p.index == sel.para_index), "")
    anchor: str | None = None
    cited = False
    hit = locate_claim(text, [(sel.para_index, para_text)])
    sent = sentence_at(para_text, hit.end - 1) if hit else None
    if hit is not None and sent is not None:
        cited = has_citation(para_text, sent)
        # 同一句话在段里出现不止一次时分不清选的是哪处：保守起见不给锚点
        if para_text.count(para_text[hit.start : hit.end]) == 1:
            anchor = make_anchor(para_text, sent)
    return SelCiteTarget(
        doc_key=key,
        document=name,
        para_index=sel.para_index,
        sentence=text,
        anchor=anchor,
        already_cited=cited,
        para_fingerprint=_sha(para_text),
    )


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
        # 取目标时就没定位到句末：插在当前光标处（即选区末尾），由界面提示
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
