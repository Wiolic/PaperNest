"""Word 引用（规格 10 第 10 节）：状态、样式、插入、刷新、换样式、自动建议、纯文本副本、旧文档升级。

这些路由改的是用户已打开的 Word 文档，在 Word 里一次 Ctrl+Z 可撤销，所以插入、刷新、换样式
不走 plan/apply；生成副本或大面积改写的（纯文本、旧文档升级）分 plan 与 apply 两条路由，
apply 的请求体就是 plan 响应本身，文档或文件在两步之间变了服务会报 `plan_expired`。
同步路由在 FastAPI 的线程池里执行，服务层自己持有 Word 全进程锁。自动建议调 LLM，返回 202
并提交任务；预计调用超过 20 次须 `confirm=true`，否则 409 confirmation_required。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, Field

from papernest.interfaces.api.deps import CtxDep, RunnerDep
from papernest.interfaces.api.schemas import ErrorBody, JobAccepted
from papernest.services import word
from papernest.services.word import (
    AutociteApplyResult,
    AutociteChoice,
    AutociteEstimate,
    AutociteParams,
    DocStatus,
    InsertResult,
    LegacyApplyResult,
    LegacyPlan,
    PlainCopyPlan,
    PlainCopyResult,
    RefreshResult,
    RevealFolderResult,
    SelCiteApplyResult,
    SelCiteParams,
    SelCiteTarget,
    StyleInfo,
)
from papernest.services.word.port import DocInfo

router = APIRouter(prefix="/word", tags=["word"])

_WORD_ERRORS: dict[int | str, dict[str, object]] = {
    404: {"model": ErrorBody},
    409: {"model": ErrorBody},
    501: {"model": ErrorBody},
}

DocQuery = Annotated[
    str | None, Query(description="文档 key 或名字；缺省取唯一或活动文档（响应里写明是哪份）")
]


class WordStatus(BaseModel):
    documents: list[DocInfo]


class DocRequest(BaseModel):
    doc: str | None = None


class InsertRequest(BaseModel):
    doc: str | None = None
    citekeys: list[str] = Field(description="1–20 篇，去重保序")
    merge_adjacent: bool = True


class StyleRequest(BaseModel):
    doc: str | None = None
    style: str


class AutociteApplyRequest(BaseModel):
    doc: str | None = None
    job_id: str
    choices: list[AutociteChoice]


class CiteSelectionApplyRequest(BaseModel):
    target: SelCiteTarget = Field(description="`word_cite_selection` 任务结果里的 target，原样回传")
    citekeys: list[str] = Field(description="1–20 篇，去重保序")


# ---- 只读 ----


@router.get("/status", response_model=WordStatus, responses=_WORD_ERRORS)
def word_status(ctx: CtxDep) -> WordStatus:
    """Word 里打开的文档列表。Word 没在运行时 409 `word_unavailable`（reason=not_running）。"""
    return WordStatus(documents=word.list_documents(ctx))


@router.get("/document", response_model=DocStatus, responses=_WORD_ERRORS)
def document_status(ctx: CtxDep, doc: DocQuery = None) -> DocStatus:
    return word.document_status(ctx, doc)


@router.get("/styles", response_model=list[StyleInfo])
def styles(ctx: CtxDep) -> list[StyleInfo]:
    return word.list_word_styles(ctx)


# ---- 改文档（可撤销） ----


@router.post("/insert", response_model=InsertResult, responses=_WORD_ERRORS)
def insert(body: InsertRequest, ctx: CtxDep) -> InsertResult:
    return word.insert_citation(ctx, body.doc, body.citekeys, body.merge_adjacent)


@router.post("/refresh", response_model=RefreshResult, responses=_WORD_ERRORS)
def refresh(body: DocRequest, ctx: CtxDep) -> RefreshResult:
    return word.refresh_document(ctx, body.doc)


@router.post("/style", response_model=RefreshResult, responses=_WORD_ERRORS)
def set_style(body: StyleRequest, ctx: CtxDep) -> RefreshResult:
    return word.set_style(ctx, body.doc, body.style)


@router.post("/bibliography/here", response_model=RefreshResult, responses=_WORD_ERRORS)
def bibliography_here(body: DocRequest, ctx: CtxDep) -> RefreshResult:
    return word.move_bibliography_here(ctx, body.doc)


# ---- 自动建议 ----


@router.post("/autocite/estimate", response_model=AutociteEstimate, responses=_WORD_ERRORS)
def autocite_estimate(body: AutociteParams, ctx: CtxDep) -> AutociteEstimate:
    return word.estimate_autocite(ctx, body)


@router.post("/autocite", response_model=JobAccepted, status_code=202, responses=_WORD_ERRORS)
def autocite(
    body: AutociteParams, ctx: CtxDep, runner: RunnerDep, response: Response
) -> JobAccepted:
    word.prepare_autocite(ctx, body)  # 超阈值且 confirm 缺省 → 409；文档选不到也在这里就报
    job_id = runner.submit("word_autocite", body.model_dump(mode="json"))
    response.headers["Location"] = f"/api/v1/jobs/{job_id}"
    return JobAccepted(job_id=job_id)


@router.post("/autocite/apply", response_model=AutociteApplyResult, responses=_WORD_ERRORS)
def autocite_apply(body: AutociteApplyRequest, ctx: CtxDep) -> AutociteApplyResult:
    return word.apply_autocite(ctx, body.doc, body.job_id, body.choices)


# ---- 选中文字引文献（10g） ----


@router.get("/selection-target", response_model=SelCiteTarget, responses=_WORD_ERRORS)
def selection_target(ctx: CtxDep, doc: DocQuery = None) -> SelCiteTarget:
    """读 Word 里选中的一句（无选区取光标所在句）；只读，不调 LLM。"""
    return word.read_selection_target(ctx, doc)


@router.post("/cite-selection", response_model=JobAccepted, status_code=202, responses=_WORD_ERRORS)
def cite_selection(
    body: SelCiteParams, ctx: CtxDep, runner: RunnerDep, response: Response
) -> JobAccepted:
    word.prepare_cite_selection(ctx, body)  # 选区不合格、超阈值未确认在这里就报
    job_id = runner.submit("word_cite_selection", body.model_dump(mode="json"))
    response.headers["Location"] = f"/api/v1/jobs/{job_id}"
    return JobAccepted(job_id=job_id)


@router.post("/cite-selection/apply", response_model=SelCiteApplyResult, responses=_WORD_ERRORS)
def cite_selection_apply(body: CiteSelectionApplyRequest, ctx: CtxDep) -> SelCiteApplyResult:
    return word.apply_cite_selection(ctx, body.target, body.citekeys)


# ---- 纯文本副本、旧文档升级 ----


@router.post("/plain/plan", response_model=PlainCopyPlan, responses=_WORD_ERRORS)
def plain_plan(body: DocRequest, ctx: CtxDep) -> PlainCopyPlan:
    return word.plan_plain_copy(ctx, body.doc)


@router.post("/plain/apply", response_model=PlainCopyResult, responses=_WORD_ERRORS)
def plain_apply(body: PlainCopyPlan, ctx: CtxDep) -> PlainCopyResult:
    return word.apply_plain_copy(ctx, body)


@router.post("/legacy/plan", response_model=LegacyPlan, responses=_WORD_ERRORS)
def legacy_plan(body: DocRequest, ctx: CtxDep) -> LegacyPlan:
    return word.plan_upgrade_legacy(ctx, body.doc)


@router.post("/legacy/apply", response_model=LegacyApplyResult, responses=_WORD_ERRORS)
def legacy_apply(body: LegacyPlan, ctx: CtxDep) -> LegacyApplyResult:
    return word.apply_upgrade_legacy(ctx, body)


@router.post("/reveal", response_model=RevealFolderResult, responses=_WORD_ERRORS)
def reveal(body: DocRequest, ctx: CtxDep) -> RevealFolderResult:
    """在系统文件管理器里打开已打开文档所在的文件夹（不接受任意路径）。"""
    return word.reveal_document_folder(ctx, body.doc)
