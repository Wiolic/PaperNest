"""文献列表、详情、文件下载、检索与卷期页补齐。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse

from papernest.core.index import SearchQuery, SearchResult, SortKey
from papernest.core.models import PaperType, Status
from papernest.interfaces.api.deps import CtxDep
from papernest.services import enrich as enrich_service
from papernest.services import papers as papers_service
from papernest.services.enrich import EnrichOutcome, EnrichPlan, EnrichRequest
from papernest.services.papers import PaperDetail

router = APIRouter(tags=["papers"])


@router.get("/papers", response_model=SearchResult)
def list_papers(
    ctx: CtxDep,
    text: str | None = None,
    fulltext: bool = False,
    tag: Annotated[list[str] | None, Query(description="含任一标签，可重复")] = None,
    tag_all: Annotated[list[str] | None, Query(description="同时含全部标签，可重复")] = None,
    journal: Annotated[list[str] | None, Query()] = None,
    top_only: bool = False,
    year_from: int | None = None,
    year_to: int | None = None,
    type: Annotated[list[PaperType] | None, Query()] = None,
    status: Annotated[list[Status] | None, Query()] = None,
    has_pdf: bool | None = None,
    sort: SortKey = "added_desc",
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1)] = 50,
) -> SearchResult:
    return papers_service.list_papers(
        ctx,
        SearchQuery(
            text=text,
            include_fulltext=fulltext,
            tags_any=tag or [],
            tags_all=tag_all or [],
            journals=journal or [],
            top_journals_only=top_only,
            year_from=year_from,
            year_to=year_to,
            types=type or [],
            status=status or [],
            has_pdf=has_pdf,
            sort=sort,
            offset=offset,
            limit=limit,
        ),
    )


@router.get("/search", response_model=SearchResult)
def search(
    ctx: CtxDep,
    q: str,
    fulltext: bool = False,
    limit: Annotated[int, Query(ge=1)] = 20,
) -> SearchResult:
    return papers_service.search_papers(ctx, q, include_fulltext=fulltext, limit=limit)


# 固定路径放在 /papers/{ck} 之前
@router.post("/papers/enrich/plan", response_model=EnrichPlan)
def enrich_plan(body: EnrichRequest, ctx: CtxDep) -> EnrichPlan:
    return enrich_service.plan_enrich_request(ctx, body)


@router.post("/papers/enrich/apply", response_model=EnrichOutcome)
def enrich_apply(body: EnrichRequest, ctx: CtxDep) -> EnrichOutcome:
    return enrich_service.apply_enrich_request(ctx, body)


@router.get("/papers/{ck}", response_model=PaperDetail)
def show_paper(ck: str, ctx: CtxDep) -> PaperDetail:
    return papers_service.show_paper(ctx, ck)


@router.get("/papers/{ck}/files/{name}", response_class=FileResponse, response_model=None)
def paper_file(ck: str, name: str, ctx: CtxDep) -> FileResponse:
    path = papers_service.paper_file_by_name(ctx, ck, name)
    return FileResponse(path, filename=path.name, content_disposition_type="inline")
