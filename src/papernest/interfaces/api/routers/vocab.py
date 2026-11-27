from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from papernest.interfaces.api.deps import CtxDep
from papernest.services import settings
from papernest.services.settings import TextChange, TextFile

router = APIRouter(tags=["vocab"])


class VocabBody(BaseModel):
    text: str
    apply: bool = False


@router.get("/vocab/{name}", response_model=TextFile)
def get_vocab(name: str, ctx: CtxDep) -> TextFile:
    return settings.show_vocab(ctx, name)


@router.put("/vocab/{name}", response_model=TextChange)
def put_vocab(name: str, body: VocabBody, ctx: CtxDep) -> TextChange:
    if body.apply:
        return settings.apply_set_vocab(ctx, name, body.text)
    return settings.plan_set_vocab(ctx, name, body.text)
