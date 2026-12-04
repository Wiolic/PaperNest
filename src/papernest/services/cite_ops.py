"""引文献的三入口共用薄包装（规格 07 第 8 节，架构档裁决 2）。

cite 不改笔记，所以不分预览与 apply；但可能花很多次 LLM 调用：先 `plan_cite`，
预计最大调用次数超过阈值时，必须带确认才放行（CLI `--yes`，REST/MCP `confirm=true`）。
这条判断只在这里写一次。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.citations import CiteParams, CitePlan, plan_cite
from papernest.services.context import ServiceContext
from papernest.services.papers import PaperSelection

CITE_CONFIRM_THRESHOLD = 20


class CiteRequest(BaseModel):
    """三入口共用的请求体：CiteParams 的字段加一个确认标志。"""

    text: str
    mode: Literal["sentence", "paragraph"] = "sentence"
    keywords: list[str] = Field(default_factory=list)
    selection: PaperSelection = Field(default_factory=PaperSelection)
    max_candidates: int = Field(default=30, ge=1, le=200)
    confirm: bool = False

    def to_params(self) -> CiteParams:
        return CiteParams.model_validate(self.model_dump(exclude={"confirm"}))


class CitePlanView(BaseModel):
    plan: CitePlan
    threshold: int = CITE_CONFIRM_THRESHOLD
    needs_confirmation: bool  # 预计最大调用次数超过阈值


def plan_cite_request(ctx: ServiceContext, req: CiteRequest) -> CitePlanView:
    plan = plan_cite(ctx, req.to_params())
    return CitePlanView(
        plan=plan, needs_confirmation=plan.estimated_calls_max > CITE_CONFIRM_THRESHOLD
    )


def confirmation_message(calls: int) -> str:
    return f"预计最多调用 LLM {calls} 次（超过 {CITE_CONFIRM_THRESHOLD} 次），需要确认后才会执行"


def prepare_cite(
    ctx: ServiceContext, req: CiteRequest, *, confirmed: bool | None = None
) -> CiteParams:
    """校验请求并做调用次数确认；通过则返回可交给 `run_cite` / 任务提交的参数。

    `confirmed` 缺省取 `req.confirm`（CLI 用 `--yes` 覆盖）。
    未确认且超阈值报 CONFIRMATION_REQUIRED，
    此时不会有任何 LLM 调用发生。
    """
    view = plan_cite_request(ctx, req)
    ok = req.confirm if confirmed is None else confirmed
    if view.needs_confirmation and not ok:
        calls = view.plan.estimated_calls_max
        raise PaperNestError(
            ErrorCode.CONFIRMATION_REQUIRED,
            confirmation_message(calls),
            {"estimated_calls": calls, "threshold": CITE_CONFIRM_THRESHOLD},
        )
    return req.to_params()
