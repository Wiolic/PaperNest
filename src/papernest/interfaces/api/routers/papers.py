"""文献列表、详情、文件下载、检索与卷期页补齐。"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

from papernest.core.index import Facets, SearchQuery, SearchResult, SortKey
from papernest.core.models import PaperType, Status
from papernest.interfaces.api.deps import CtxDep
from papernest.services import enrich as enrich_service
from papernest.services import papers as papers_service
from papernest.services.enrich import EnrichOutcome, EnrichPlan, EnrichRequest
from papernest.services.papers import OpenResult, PaperDetail

router = APIRouter(tags=["papers"])


class OpenBody(BaseModel):
    which: Literal["pdf", "note", "si"]
    si: int | None = None  # which="si" 时必填，从 1 起


def _filters(
    text: str | None,
    fulltext: bool,
    tag: list[str] | None,
    tag_all: list[str] | None,
    journal: list[str] | None,
    top_only: bool,
    year_from: int | None,
    year_to: int | None,
    type: list[PaperType] | None,
    status: list[Status] | None,
    has_pdf: bool | None,
    basis: str | None = None,
) -> SearchQuery:
    return SearchQuery(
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
        note_basis=papers_service.parse_note_basis(basis),
    )


_BASIS_DOC = "笔记来历，逗号分隔：fulltext（全文笔记）、abstract（仅据摘要）、metadata（只有题录）"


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
    basis: Annotated[str | None, Query(description=_BASIS_DOC)] = None,
    sort: SortKey = "added_desc",
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1)] = 50,
) -> SearchResult:
    query = _filters(
        text,
        fulltext,
        tag,
        tag_all,
        journal,
        top_only,
        year_from,
        year_to,
        type,
        status,
        has_pdf,
        basis,
    )
    query.sort, query.offset, query.limit = sort, offset, limit
    return papers_service.list_papers(ctx, query)


# 固定路径放在 /papers/{ck} 之前
@router.get("/papers/facets", response_model=Facets)
def paper_facets(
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
    basis: Annotated[str | None, Query(description=_BASIS_DOC)] = None,
) -> Facets:
    """参数同 GET /papers 的筛选部分；返回当前筛选下各维度的计数。"""
    return papers_service.facets(
        ctx,
        _filters(
            text,
            fulltext,
            tag,
            tag_all,
            journal,
            top_only,
            year_from,
            year_to,
            type,
            status,
            has_pdf,
            basis,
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


@router.post("/papers/{ck}/open", response_model=OpenResult)
def open_paper_file(ck: str, body: OpenBody, ctx: CtxDep) -> OpenResult:
    """在运行 serve 的机器上用系统默认程序打开；只返回文件名。"""
    return papers_service.open_file(ctx, ck, body.which, body.si)


# 快照是抓来的第三方 HTML：沙箱 CSP 让页面里的脚本不执行、不能访问本软件的 API
_SNAPSHOT_HEADERS = {"Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff"}


@router.get("/papers/{ck}/snapshot", response_class=FileResponse, response_model=None)
def paper_snapshot(ck: str, ctx: CtxDep) -> FileResponse:
    """网页条目的快照 HTML；非网页或没有快照时 404。"""
    path = papers_service.snapshot_path(ctx, ck)
    return FileResponse(
        path, media_type="text/html", content_disposition_type="inline", headers=_SNAPSHOT_HEADERS
    )


@router.get("/papers/{ck}/files/{name}", response_class=FileResponse, response_model=None)
def paper_file(ck: str, name: str, ctx: CtxDep) -> FileResponse:
    path = papers_service.paper_file_by_name(ctx, ck, name)
    # 网页快照的主文件也能从这里取到，同样加沙箱头，不留一条不设防的路
    headers = _SNAPSHOT_HEADERS if path.suffix.lower() in (".html", ".htm") else None
    return FileResponse(
        path, filename=path.name, content_disposition_type="inline", headers=headers
    )
