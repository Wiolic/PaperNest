"""文献列表、详情、文件下载、检索与卷期页补齐。"""

from __future__ import annotations

import base64
import binascii
import shutil
import uuid
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.index import Facets, SearchQuery, SearchResult, SortKey
from papernest.core.models import PaperType, Status
from papernest.interfaces.api.deps import CtxDep
from papernest.services import acquire_wanted as wanted_service
from papernest.services import attach as attach_service
from papernest.services import enrich as enrich_service
from papernest.services import paper_edit as edit_service
from papernest.services import papers as papers_service
from papernest.services.acquire_wanted import WantedAddResult
from papernest.services.attach import AttachPlan, AttachResult
from papernest.services.context import ServiceContext
from papernest.services.enrich import EnrichOutcome, EnrichPlan, EnrichRequest
from papernest.services.ingest import max_upload_bytes
from papernest.services.paper_edit import ClearBasisResult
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


# ---- 只有题录的条目（规格 10e 第 9 节） ----


class AttachPlanRequest(BaseModel):
    filename: str
    data_b64: str  # PDF 内容；受 max_upload_mb


def _stage_dir(ctx: ServiceContext) -> Path:
    return ctx.library.state_dir / "cache" / "attach"


@router.post("/papers/{ck}/attach/plan", response_model=AttachPlan)
def attach_plan(ck: str, body: AttachPlanRequest, ctx: CtxDep) -> AttachPlan:
    """上传 PDF 内容并预览挂上去的结果（不写库）；文件暂存在 .papernest/cache/attach/。"""
    limit = max_upload_bytes(ctx)
    if len(body.data_b64) > limit * 4 // 3 + 8:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"文件超过上传上限 {limit // (1024 * 1024)} MB：{body.filename}",
            {"max_upload_mb": limit // (1024 * 1024)},
        )
    try:
        data = base64.b64decode(body.data_b64, validate=True)
    except (binascii.Error, ValueError) as e:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "上传内容不是合法的 base64") from e
    name = Path(body.filename.replace("\\", "/")).name or "upload.pdf"
    folder = _stage_dir(ctx) / uuid.uuid4().hex[:12]
    folder.mkdir(parents=True)
    staged = folder / name
    staged.write_bytes(data)
    try:
        return attach_service.plan_attach_pdf(ctx, ck, staged)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


@router.post("/papers/{ck}/attach/apply", response_model=AttachResult)
def attach_apply(ck: str, body: AttachPlan, ctx: CtxDep) -> AttachResult:
    """执行 attach/plan 给出的计划；只认暂存目录里的文件，不接受任意本机路径。"""
    staged = Path(body.path)
    root = _stage_dir(ctx).resolve()
    if body.citekey != ck or root not in staged.resolve().parents:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, "计划不是由 attach/plan 生成的，请重新预览"
        )
    try:
        return attach_service.apply_attach_pdf(ctx, body)
    finally:
        shutil.rmtree(staged.parent, ignore_errors=True)


@router.post("/papers/{ck}/wanted", response_model=WantedAddResult)
def paper_wanted(ck: str, ctx: CtxDep) -> WantedAddResult:
    """为没有主文件的库内条目找 PDF：加入待下载（citekey 预填），下好后自动挂回。"""
    return wanted_service.wanted_for_paper(ctx, ck)


@router.post("/papers/{ck}/clear-basis", response_model=ClearBasisResult)
def paper_clear_basis(ck: str, ctx: CtxDep) -> ClearBasisResult:
    """去掉“仅据摘要”标记（用户已按全文改好笔记）；没有标记时 changed 为 false。"""
    return edit_service.apply_clear_note_basis(ctx, ck)
