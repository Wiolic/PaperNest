"""总览页汇总。"""

from __future__ import annotations

from fastapi import APIRouter

from papernest.interfaces.api.deps import CtxDep
from papernest.services import overview as overview_service
from papernest.services.overview import Overview

router = APIRouter(tags=["overview"])


@router.get("/overview", response_model=Overview)
def get_overview(ctx: CtxDep) -> Overview:
    return overview_service.overview(ctx)
