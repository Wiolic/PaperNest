from __future__ import annotations

from datetime import date, datetime

from fastapi import APIRouter

from papernest.core.state import UsageSummaryRow
from papernest.interfaces.api.deps import CtxDep
from papernest.services import settings

router = APIRouter(tags=["usage"])


@router.get("/usage", response_model=list[UsageSummaryRow])
def usage(ctx: CtxDep, since: date | None = None) -> list[UsageSummaryRow]:
    since_dt = datetime(since.year, since.month, since.day) if since else None
    return settings.usage_summary(ctx, since_dt)
