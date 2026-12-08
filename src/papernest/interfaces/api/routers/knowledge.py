"""知识功能：引文献、主题综述、重生成、性能数据（规格 07 第 8 节）。

耗时的（cite、起草、重生成、性能抽取）返回 202 + job_id；改库的（重生成、性能抽取）分
plan 与执行两条路由，plan 里带预计 LLM 调用次数。引文献超过 20 次调用须 `confirm=true`。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel

from papernest.core.models import PerformanceRow, Status
from papernest.interfaces.api.deps import CtxDep, RunnerDep
from papernest.interfaces.api.schemas import ErrorBody, JobAccepted
from papernest.services import cite_ops, topics
from papernest.services.knowledge_ops import (
    PerfPreview,
    RegenPreview,
    TopicDocx,
    TopicSaveOutcome,
    TopicSaveRequest,
    build_perf_query,
    preview_performance,
    preview_regenerate,
    save_topic_request,
    topic_docx_request,
)
from papernest.services.papers import PaperSelection, select_papers
from papernest.services.performance import PerfParams, query_performance
from papernest.services.regenerate import RegenParams
from papernest.services.topics import Digest, DraftParams, TopicCheck, TopicInfo

router = APIRouter(tags=["knowledge"])


def _accepted(response: Response, job_id: str) -> JobAccepted:
    response.headers["Location"] = f"/api/v1/jobs/{job_id}"
    return JobAccepted(job_id=job_id)


# ---- 引文献 ----


@router.post(
    "/cite",
    response_model=JobAccepted,
    status_code=202,
    responses={409: {"model": ErrorBody}},
)
def cite(
    body: cite_ops.CiteRequest, ctx: CtxDep, runner: RunnerDep, response: Response
) -> JobAccepted:
    params = cite_ops.prepare_cite(ctx, body)  # 超过 20 次调用且 confirm 缺省 → 409
    return _accepted(response, runner.submit("cite", params.model_dump(mode="json")))


# ---- 主题综述 ----


class TopicContent(BaseModel):
    name: str
    slug: str
    markdown: str


class TopicCheckRequest(BaseModel):
    markdown: str


class TopicDraftRequest(BaseModel):
    selection: PaperSelection


class TopicDocxResponse(TopicDocx):
    download_url: str  # GET /api/v1/exports/<相对 exports/ 的路径>


@router.post("/topics/digest", response_model=Digest)
def topic_digest(body: PaperSelection, ctx: CtxDep) -> Digest:
    return topics.build_digest(ctx, body)


@router.get("/topics", response_model=list[TopicInfo])
def list_topics(ctx: CtxDep) -> list[TopicInfo]:
    return topics.list_topics(ctx)


@router.post("/topics/check", response_model=TopicCheck)
def check_topic(body: TopicCheckRequest, ctx: CtxDep) -> TopicCheck:
    return topics.check_topic(ctx, body.markdown)


@router.get("/topics/{name}", response_model=TopicContent)
def show_topic(name: str, ctx: CtxDep) -> TopicContent:
    return TopicContent(
        name=name, slug=topics.topic_slug(name), markdown=topics.read_topic(ctx, name)
    )


@router.put("/topics/{name}", response_model=TopicSaveOutcome)
def save_topic(name: str, body: TopicSaveRequest, ctx: CtxDep) -> TopicSaveOutcome:
    return save_topic_request(ctx, name, body.markdown, body.apply)


@router.post("/topics/{name}/draft", response_model=JobAccepted, status_code=202)
def draft_topic(
    name: str, body: TopicDraftRequest, ctx: CtxDep, runner: RunnerDep, response: Response
) -> JobAccepted:
    params = DraftParams(name=name, selection=body.selection)
    topics.build_digest(ctx, params.selection)  # 选择器与名字不合格在这里就报 422，不等任务失败
    topics.topic_slug(name)
    return _accepted(response, runner.submit("topic_draft", params.model_dump(mode="json")))


@router.post("/topics/{name}/docx", response_model=TopicDocxResponse)
def topic_docx(name: str, ctx: CtxDep) -> TopicDocxResponse:
    res = topic_docx_request(ctx, name)
    return TopicDocxResponse(**res.model_dump(), download_url=f"/api/v1/exports/{res.export_path}")


# ---- 重生成 ----


@router.post("/regenerate/plan", response_model=RegenPreview)
def regenerate_plan(body: RegenParams, ctx: CtxDep) -> RegenPreview:
    return preview_regenerate(ctx, body)


@router.post("/regenerate", response_model=JobAccepted, status_code=202)
def regenerate(
    body: RegenParams, ctx: CtxDep, runner: RunnerDep, response: Response
) -> JobAccepted:
    select_papers(ctx, body.selection)  # 选择器不合格在这里就报 422
    return _accepted(response, runner.submit("regenerate", body.model_dump(mode="json")))


# ---- 性能数据 ----


@router.post("/performance/plan", response_model=PerfPreview)
def performance_plan(body: PerfParams, ctx: CtxDep) -> PerfPreview:
    return preview_performance(ctx, body)


@router.post("/performance", response_model=JobAccepted, status_code=202)
def performance_extract(
    body: PerfParams, ctx: CtxDep, runner: RunnerDep, response: Response
) -> JobAccepted:
    select_papers(ctx, body.selection)
    return _accepted(response, runner.submit("performance", body.model_dump(mode="json")))


@router.get("/performance", response_model=list[PerformanceRow])
def performance_query(
    ctx: CtxDep,
    citekey: Annotated[list[str] | None, Query(description="按 citekey 选，可重复")] = None,
    tag: Annotated[list[str] | None, Query(description="含任一标签，可重复")] = None,
    journal: Annotated[list[str] | None, Query()] = None,
    top_journals: bool = False,
    title_regex: str | None = None,
    keyword_regex: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    status: Annotated[list[Status] | None, Query()] = None,
    test_type: Annotated[
        list[str] | None, Query(description="half-cell / MEA / full-cell / unknown")
    ] = None,
    reaction: str | None = None,
    electrolyte: str | None = None,
    range_: Annotated[
        list[str] | None,
        Query(alias="range", description="数值范围 列=下限:上限，两端可空，可重复"),
    ] = None,
    sample_role: Annotated[str | None, Query(description="main / control")] = None,
    limit: Annotated[int | None, Query(ge=1)] = None,
) -> list[PerformanceRow]:
    years = None
    if year_from is not None or year_to is not None:
        years = (0 if year_from is None else year_from, 9999 if year_to is None else year_to)
    sel = PaperSelection(
        citekeys=citekey or [],
        tags=tag or [],
        journals=journal or [],
        top_journals=top_journals,
        title_regex=title_regex,
        keyword_regex=keyword_regex,
        years=years,
        status=status or [],
    )
    query = build_perf_query(
        sel,
        test_types=test_type,
        reaction=reaction,
        electrolyte=electrolyte,
        ranges=range_,
        sample_role=sample_role,
        limit=limit,
    )
    return query_performance(ctx, query)
