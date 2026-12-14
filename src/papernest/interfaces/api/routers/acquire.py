"""待下载清单与下载（规格 08 第 9 节）。"""

from __future__ import annotations

from typing import Annotated, Literal, cast

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import WantedItem, WantedStatus
from papernest.interfaces.api.deps import CtxDep, RunnerDep
from papernest.interfaces.api.schemas import JobAccepted
from papernest.interfaces.shared import install_acquire_ingest
from papernest.services import acquire as svc
from papernest.services import acquire_assist as assist_svc
from papernest.services import acquire_extension as ext_svc
from papernest.services import acquire_wanted as wanted_svc
from papernest.services import autologin as login_svc
from papernest.services.acquire import (
    AcquireParams,
    AcquirePlan,
    AcquireStatus,
    LogoutPlan,
    LogoutResult,
)
from papernest.services.acquire_assist import AssistParams, AssistPlan
from papernest.services.acquire_extension import PairPlan, RevealResult
from papernest.services.acquire_wanted import WantedAddResult
from papernest.services.autologin import (
    AutologinConfigPatch,
    AutologinConfigPlan,
    AutologinStatus,
)

router = APIRouter(tags=["acquire"])

# 下载任务完成后自动提交入库任务（ingest_job_id），见 interfaces/shared.py
install_acquire_ingest()


class WantedFromHits(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    from_: Literal["hits"] = Field(alias="from")
    run_id: str
    keys: list[str]


class WantedFromDois(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    from_: Literal["dois"] = Field(alias="from")
    dois: list[str]
    source_field: str | None = Field(default=None, alias="field")  # 记下所属领域


WantedAdd = Annotated[WantedFromHits | WantedFromDois, Field(discriminator="from_")]


class DismissBody(BaseModel):
    ids: list[str] = []
    run_id: str | None = None
    keys: list[str] = []
    reason: str = ""


class ResetBody(BaseModel):
    ids: list[str]


class LoginBody(BaseModel):
    url: str | None = None


class LoginOpened(BaseModel):
    opened: bool = True


class PairBody(BaseModel):
    reset: bool = False


class PairApplied(BaseModel):
    """配对结果。整个 REST 里只有这一个响应含令牌（规格 09 第 7.1 节），响应头 no-store。"""

    paired: bool = True
    port: int
    token: str


@router.post("/wanted", response_model=WantedAddResult)
def add_wanted(body: WantedAdd, ctx: CtxDep) -> WantedAddResult:
    if isinstance(body, WantedFromHits):
        return wanted_svc.wanted_from_hits(ctx, body.run_id, body.keys)
    return wanted_svc.wanted_from_dois(ctx, body.dois, field=body.source_field)


@router.get("/wanted", response_model=list[WantedItem])
def list_wanted(
    ctx: CtxDep, status: Annotated[list[str] | None, Query()] = None
) -> list[WantedItem]:
    return wanted_svc.list_wanted(ctx, cast("list[WantedStatus] | None", status or None))


@router.post("/wanted/dismiss", response_model=list[WantedItem])
def dismiss_wanted(body: DismissBody, ctx: CtxDep) -> list[WantedItem]:
    if bool(body.ids) == bool(body.run_id or body.keys):
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "请二选一：清单编号 ids，或 run_id + keys")
    if body.ids:
        return wanted_svc.dismiss(ctx, body.ids, body.reason)
    if not body.run_id or not body.keys:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "run_id 与 keys 要一起给")
    return wanted_svc.dismiss_hits(ctx, body.run_id, body.keys, body.reason)


@router.post("/wanted/reset", response_model=list[WantedItem])
def reset_wanted(body: ResetBody, ctx: CtxDep) -> list[WantedItem]:
    return wanted_svc.reset(ctx, body.ids)


@router.post("/acquire/plan", response_model=AcquirePlan)
def plan(body: AcquireParams, ctx: CtxDep) -> AcquirePlan:
    return svc.plan_acquire(ctx, body)


@router.post("/acquire", response_model=JobAccepted, status_code=202)
def start_acquire(body: AcquireParams, runner: RunnerDep, response: Response) -> JobAccepted:
    job_id = runner.submit("acquire", body.model_dump(mode="json"))
    response.headers["Location"] = f"/api/v1/jobs/{job_id}"
    return JobAccepted(job_id=job_id)


@router.post("/acquire/assist/plan", response_model=AssistPlan)
def assist_plan(body: AssistParams, ctx: CtxDep) -> AssistPlan:
    return assist_svc.plan_assist(ctx, body)


@router.post("/acquire/assist", response_model=JobAccepted, status_code=202)
def start_assist(body: AssistParams, runner: RunnerDep, response: Response) -> JobAccepted:
    job_id = runner.submit("acquire_assist", body.model_dump(mode="json"))
    response.headers["Location"] = f"/api/v1/jobs/{job_id}"
    return JobAccepted(job_id=job_id)


@router.get("/acquire/status", response_model=AcquireStatus)
def status(ctx: CtxDep) -> AcquireStatus:
    return svc.acquire_status(ctx)


@router.post("/acquire/login", response_model=LoginOpened)
def login(ctx: CtxDep, body: LoginBody | None = None) -> LoginOpened:
    """在运行 serve 的机器上打开登录窗口，立即返回。"""
    svc.open_login(ctx, body.url if body else None)
    return LoginOpened()


@router.delete("/acquire/session", response_model=LogoutPlan | LogoutResult)
def logout(ctx: CtxDep, apply: bool = False) -> LogoutPlan | LogoutResult:
    if apply:
        return svc.apply_logout(ctx)
    return svc.plan_logout(ctx)


@router.post("/acquire/extension/pair/plan", response_model=PairPlan)
def pair_plan(ctx: CtxDep, body: PairBody | None = None) -> PairPlan:
    return ext_svc.plan_pair(ctx, reset=body.reset if body else False)


@router.post("/acquire/extension/pair/apply", response_model=PairApplied)
def pair_apply(ctx: CtxDep, response: Response, body: PairBody | None = None) -> PairApplied:
    response.headers["Cache-Control"] = "no-store"
    token = ext_svc.apply_pair(ctx, reset=body.reset if body else False)
    return PairApplied(port=ctx.library.config.acquire.extension_port, token=token)


@router.post("/acquire/extension/reveal", response_model=RevealResult)
def reveal_extension(ctx: CtxDep) -> RevealResult:
    """在运行 serve 的机器上打开扩展目录。"""
    return ext_svc.reveal_dir(ctx)


# ---- 自动登录学校账号（规格 08c 第 6 节）：只有非秘密配置与状态；没有任何凭据端点 ----


@router.get("/acquire/autologin", response_model=AutologinStatus)
def autologin_status() -> AutologinStatus:
    return login_svc.autologin_status()


@router.post("/acquire/autologin/plan", response_model=AutologinConfigPlan)
def autologin_plan(body: AutologinConfigPatch) -> AutologinConfigPlan:
    return login_svc.plan_autologin_config(body)


@router.post("/acquire/autologin", response_model=AutologinStatus)
def autologin_apply(body: AutologinConfigPatch) -> AutologinStatus:
    return login_svc.apply_autologin_config(body)
