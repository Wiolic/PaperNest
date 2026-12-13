"""审核队列：列表、查看、裁决。"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Query

from papernest.core.state import ReviewItem
from papernest.interfaces.api.deps import CtxDep, RunnerDep
from papernest.services import review as review_service
from papernest.services.review import AnyDecision, ResolveResult

router = APIRouter(tags=["reviews"])

ReviewKindParam = Literal[
    "duplicate",
    "doi_unverified",
    "si_pairing",
    "metadata_missing",
    "non_journal",
    "needs_ocr",
    "meta_check",
    "fulltext_rewrite",
]


class ReviewDetail(ReviewItem):
    actions: list[str]  # 该类型条目可选的 action


@router.get("/reviews", response_model=list[ReviewItem])
def list_reviews(
    ctx: CtxDep,
    status: Annotated[Literal["open", "resolved", "dismissed", "all"], Query()] = "open",
    kind: ReviewKindParam | None = None,
) -> list[ReviewItem]:
    return review_service.list_items(ctx, status=status, kind=kind)


@router.get("/reviews/{item_id}", response_model=ReviewDetail)
def show_review(item_id: str, ctx: CtxDep) -> ReviewDetail:
    item = review_service.get_item(ctx, item_id)
    return ReviewDetail(**item.model_dump(), actions=review_service.ACTIONS[item.kind])


@router.post("/reviews/{item_id}/resolve", response_model=ResolveResult)
def resolve_review(
    item_id: str, decision: AnyDecision, ctx: CtxDep, runner: RunnerDep
) -> ResolveResult:
    # 与 CLI 一致：不分预览与执行，立即裁决；只传调用方给了的字段。
    # 传入执行器：fulltext_rewrite 的 rewrite 要让 regenerate 在后台跑，不占请求线程
    return review_service.resolve(
        ctx, item_id, decision.model_dump(exclude_unset=True), "user:web", runner=runner
    )
