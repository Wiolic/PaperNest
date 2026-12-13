"""入库预览与执行、inbox 列表与上传。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel
from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.concurrency import run_in_threadpool

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.api.deps import CtxDep, RunnerDep
from papernest.interfaces.api.schemas import JobAccepted
from papernest.services import ingest as ingest_service
from papernest.services import ingest_meta as meta_service
from papernest.services import ingest_web as web_service
from papernest.services.context import ServiceContext
from papernest.services.ingest import IngestParams, IngestPlan
from papernest.services.ingest_meta import FileSource, MetaPlan, MetaSource
from papernest.services.ingest_plan import InboxFile
from papernest.services.ingest_web import UrlIngestPlan

router = APIRouter(tags=["ingest"])

_MULTIPART_OPENAPI: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["files"],
                    "properties": {
                        "files": {
                            "type": "array",
                            "items": {"type": "string", "format": "binary"},
                        }
                    },
                }
            }
        },
    }
}


class UploadedFile(BaseModel):
    name: str  # 客户端给的文件名（只取最后一段）
    path: str  # 落在 inbox 里的相对路径，正斜杠
    size: int


class UploadResult(BaseModel):
    files: list[UploadedFile]


@router.post("/ingest/plan", response_model=IngestPlan)
def plan(body: IngestParams, ctx: CtxDep) -> IngestPlan:
    return ingest_service.plan_ingest(ctx, body)


@router.post("/ingest", response_model=JobAccepted, status_code=202)
def start_ingest(body: IngestParams, runner: RunnerDep, response: Response) -> JobAccepted:
    job_id = runner.submit("ingest", body.model_dump(mode="json"))
    response.headers["Location"] = f"/api/v1/jobs/{job_id}"
    return JobAccepted(job_id=job_id)


class UrlPlanRequest(BaseModel):
    urls: list[str]  # 1–20 个；单条非法网址在计划里标 invalid，不让整批失败


class UrlApplyRequest(BaseModel):
    plan_id: str
    selected: list[int] | None = None  # 缺省 = 全部可入库的条目


@router.post("/ingest/urls/plan", response_model=UrlIngestPlan)
def plan_urls(body: UrlPlanRequest, ctx: CtxDep) -> UrlIngestPlan:
    """抓取并分流（同步，不调 LLM）；同主机逐条间隔抓取，网址多时可能要几十秒。"""
    return web_service.plan_ingest_urls(ctx, body.urls)


@router.post("/ingest/urls/apply", response_model=JobAccepted, status_code=202)
def apply_urls(
    body: UrlApplyRequest, ctx: CtxDep, runner: RunnerDep, response: Response
) -> JobAccepted:
    rec = web_service.apply_ingest_urls(ctx, body.plan_id, body.selected, runner=runner)
    response.headers["Location"] = f"/api/v1/jobs/{rec.id}"
    return JobAccepted(job_id=rec.id)


class MetaPlanRequest(BaseModel):
    source: MetaSource  # file 来源只许 data_b64 + filename，不收本机路径
    write_notes: bool | None = None  # 缺省：文件否，DOI 与查新候选是


class MetaApplyRequest(BaseModel):
    plan_id: str
    selected: list[str] | None = None  # 缺省 = 计划里默认勾选的条目
    write_notes: bool | None = None
    confirm: bool = False  # LLM 调用超过 20 次时必须为真，否则 409


@router.post("/ingest/meta/plan", response_model=MetaPlan)
def plan_meta(body: MetaPlanRequest, ctx: CtxDep) -> MetaPlan:
    """题录入库预览（同步，不触网、不调 LLM）。文件用 data_b64 + filename，受 max_upload_mb。"""
    src = body.source
    if isinstance(src, FileSource):
        if src.path is not None:
            raise _bad("REST 不接受本机路径，请用 data_b64 与 filename 上传文件内容")
        # base64 编码后约为原文的 4/3，先按编码长度粗挡一道，真正的大小在服务层再核
        limit = ingest_service.max_upload_bytes(ctx)
        if src.data_b64 is not None and len(src.data_b64) > limit * 4 // 3 + 8:
            raise _too_big(limit, src.filename or "")
    return meta_service.plan_ingest_meta(ctx, src, write_notes=body.write_notes)


@router.post("/ingest/meta/apply", response_model=JobAccepted, status_code=202)
def apply_meta(
    body: MetaApplyRequest, ctx: CtxDep, runner: RunnerDep, response: Response
) -> JobAccepted:
    """提交任务 ingest_meta（后台）；LLM 调用 > 20 次且未 confirm 报 409。"""
    rec = meta_service.apply_ingest_meta(
        ctx,
        body.plan_id,
        body.selected,
        write_notes=body.write_notes,
        confirm=body.confirm,
        runner=runner,
    )
    response.headers["Location"] = f"/api/v1/jobs/{rec.id}"
    return JobAccepted(job_id=rec.id)


@router.get("/inbox", response_model=list[InboxFile])
def list_inbox(ctx: CtxDep) -> list[InboxFile]:
    return ingest_service.list_inbox(ctx)


def _too_big(limit: int, filename: str) -> PaperNestError:
    return PaperNestError(
        ErrorCode.INVALID_ARGUMENT,
        f"文件超过上传上限 {limit // (1024 * 1024)} MB：{filename}",
        {"max_upload_mb": limit // (1024 * 1024), "filename": filename},
    )


def _bad(message: str) -> PaperNestError:
    return PaperNestError(ErrorCode.INVALID_ARGUMENT, message)


async def _read_files(request: Request, limit: int) -> list[tuple[str, bytes]]:
    """流式解析 multipart：扩展名在读到文件内容之前就检查，超限在越界的那个数据块上立即中止。

    不用 Starlette 的 request.form()：它会先把整个上传落到临时文件再交给处理函数，
    没法在超限时提前停下。这里内存里最多同时有一个未完成的文件（<= limit）。
    """
    ctype = request.headers.get("content-type", "")
    mime, params = parse_options_header(ctype.encode("latin-1", "replace"))
    boundary = params.get(b"boundary")
    if mime != b"multipart/form-data" or not boundary:
        raise _bad("请求须为 multipart/form-data，文件放在字段 files 里")

    done: list[tuple[str, bytes]] = []
    headers: dict[bytes, bytes] = {}
    cur_field = bytearray()
    cur_value = bytearray()
    buf: bytearray | None = None  # 当前文件的内容；None 表示当前部分不是 files 文件
    name = ""

    def on_header_field(data: bytes, start: int, end: int) -> None:
        cur_field.extend(data[start:end])

    def on_header_value(data: bytes, start: int, end: int) -> None:
        cur_value.extend(data[start:end])

    def on_header_end() -> None:
        headers[bytes(cur_field).lower()] = bytes(cur_value)
        cur_field.clear()
        cur_value.clear()

    def on_headers_finished() -> None:
        nonlocal buf, name
        buf = None
        disp = headers.get(b"content-disposition", b"")
        headers.clear()
        _, dparams = parse_options_header(disp)
        filename = dparams.get(b"filename")
        if filename is None or dparams.get(b"name") != b"files":
            return  # 其他字段忽略
        name = filename.decode("utf-8", "replace")
        ingest_service.check_upload_name(name)
        buf = bytearray()

    def on_part_data(data: bytes, start: int, end: int) -> None:
        if buf is None:
            return
        if len(buf) + (end - start) > limit:
            raise _too_big(limit, name)
        buf.extend(data[start:end])

    def on_part_end() -> None:
        nonlocal buf
        if buf is None:
            return
        if not buf:
            raise _bad(f"文件是空的：{name}")
        done.append((name, bytes(buf)))
        buf = None

    parser = MultipartParser(
        boundary,
        {
            "on_header_field": on_header_field,
            "on_header_value": on_header_value,
            "on_header_end": on_header_end,
            "on_headers_finished": on_headers_finished,
            "on_part_data": on_part_data,
            "on_part_end": on_part_end,
        },
    )
    async for chunk in request.stream():
        parser.write(chunk)
    parser.finalize()
    return done


def _store(ctx: ServiceContext, files: list[tuple[str, bytes]]) -> UploadResult:
    inbox = ctx.library.root / "inbox"
    out: list[UploadedFile] = []
    for filename, data in files:
        target = ingest_service.add_to_inbox(ctx, filename, data)
        shown = filename.replace("\\", "/").rsplit("/", 1)[-1]
        out.append(
            UploadedFile(name=shown, path=target.relative_to(inbox).as_posix(), size=len(data))
        )
    return UploadResult(files=out)


@router.post(
    "/inbox",
    response_model=UploadResult,
    status_code=201,
    openapi_extra=_MULTIPART_OPENAPI,
)
async def upload(request: Request, ctx: CtxDep) -> UploadResult:
    files = await _read_files(request, ingest_service.max_upload_bytes(ctx))
    if not files:
        raise _bad("没有收到文件：请把文件放在 multipart 字段 files 里")
    # 全部读完且都合格才写盘：一次请求要么全进 inbox，要么都不进
    return await run_in_threadpool(_store, ctx, files)
