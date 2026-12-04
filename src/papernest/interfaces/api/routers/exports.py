"""导出：生成导出物，以及下载 exports/ 下的文件。"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import FileResponse

from papernest.interfaces.api.deps import CtxDep
from papernest.services import export_ops
from papernest.services.export_ops import DestPolicy, ExportKind, ExportRequest, ExportResult

router = APIRouter(tags=["exports"])


@router.post("/exports/{kind}", response_model=ExportResult)
def run_export(kind: ExportKind, body: ExportRequest, ctx: CtxDep) -> ExportResult:
    return export_ops.run_export(ctx, kind, body, dest_policy=DestPolicy.ABSOLUTE)


# 路径参数不含 /exports 之外的内容；规范化与越界检查在 resolve_export_file
@router.get("/exports/{path:path}")
def download_export(path: str, ctx: CtxDep) -> FileResponse:
    file = export_ops.resolve_export_file(ctx, path)
    return FileResponse(file, filename=file.name, content_disposition_type="attachment")
