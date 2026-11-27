from __future__ import annotations

from fastapi import APIRouter

from papernest.core.index import SyncReport
from papernest.interfaces.api.deps import CtxDep
from papernest.services.papers import rebuild_index

router = APIRouter(tags=["index"])


@router.post("/index/rebuild", response_model=SyncReport)
def index_rebuild(ctx: CtxDep) -> SyncReport:
    return rebuild_index(ctx)
