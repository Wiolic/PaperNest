"""库信息、创建与切换。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from pydantic import BaseModel

from papernest.interfaces.api import deps
from papernest.interfaces.api.deps import CtxDep
from papernest.interfaces.api.schemas import ErrorBody
from papernest.services import settings
from papernest.services.settings import InitPlan, LibraryInfo, RecentLibrary

router = APIRouter(tags=["library"])


class InitBody(BaseModel):
    path: Path
    name: str = "我的文献库"


class OpenBody(BaseModel):
    path: Path
    force: bool = False


@router.get("/library", response_model=LibraryInfo)
def get_library(ctx: CtxDep) -> LibraryInfo:
    return settings.library_info(ctx)


@router.get("/library/recent", response_model=list[RecentLibrary])
def recent_libraries() -> list[RecentLibrary]:
    return settings.recent_libraries()


@router.post("/library/init/plan", response_model=InitPlan, responses={409: {"model": ErrorBody}})
def init_library_plan(body: InitBody) -> InitPlan:
    return settings.plan_init_library(body.path, body.name)


@router.post("/library/init", response_model=LibraryInfo)
def init_library(body: InitBody) -> LibraryInfo:
    return settings.init_library(body.path, body.name)


@router.post("/library/open", response_model=LibraryInfo)
def open_library(body: OpenBody, request: Request) -> LibraryInfo:
    ctx = deps.swap_library(request, body.path, force=body.force)
    return settings.library_info(ctx)
