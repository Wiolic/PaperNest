"""题录入库（规格 10e 第 3–5 节）。

本文件目前只登记任务种类 `ingest_meta`（让枚举、任务中文名与注册表先到位）；
核对、查重、P12、计划与任务逐条逻辑在 10e 第 1 段实现。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.context import ServiceContext
from papernest.services.jobs import JobHandle, JobKind, register

TASK_KIND = "ingest_meta"


class IngestMetaParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: str
    selected: list[str] | None = None
    write_notes: bool | None = None


class MetaIngestReport(BaseModel):
    model_config = ConfigDict(extra="forbid")


def run_ingest_meta(
    ctx: ServiceContext, params: IngestMetaParams, job: JobHandle
) -> MetaIngestReport:
    raise PaperNestError(ErrorCode.NOT_SUPPORTED, "题录入库任务尚未实现。")


register(JobKind(name=TASK_KIND, params_model=IngestMetaParams, fn=run_ingest_meta, resumable=True))
