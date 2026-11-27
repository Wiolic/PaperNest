"""LLM 密钥、库配置与 profile。密钥只写不读：任何响应都不含密钥值。"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from papernest.interfaces.api.deps import CtxDep
from papernest.services import settings
from papernest.services.settings import (
    ConfigChange,
    KeyStatus,
    LibraryConfigInfo,
    TextChange,
    TextFile,
)

router = APIRouter(tags=["config"])


class KeyBody(BaseModel):
    key: str


class LibraryConfigPatch(BaseModel):
    """一次改一项：{"key": "llm.model_extract", "value": ..., "apply": false}。"""

    key: str
    value: Any
    apply: bool = False


class TextBody(BaseModel):
    text: str
    apply: bool = False


@router.get("/config/key", response_model=KeyStatus)
def get_key_status() -> KeyStatus:
    return settings.key_status()


@router.put("/config/key", response_model=KeyStatus)
def put_key(body: KeyBody, ctx: CtxDep) -> KeyStatus:
    return settings.set_llm_key(ctx, body.key)


@router.delete("/config/key", response_model=KeyStatus)
def delete_key(ctx: CtxDep) -> KeyStatus:
    return settings.delete_llm_key(ctx)


@router.get("/config/library", response_model=LibraryConfigInfo)
def get_library_config(ctx: CtxDep) -> LibraryConfigInfo:
    return settings.show_library_config(ctx)


@router.patch("/config/library", response_model=ConfigChange)
def patch_library_config(body: LibraryConfigPatch, ctx: CtxDep) -> ConfigChange:
    # 服务层按 CLI 的约定收字符串：字符串原样，其余类型转成 JSON 文本再由服务解析
    value = body.value if isinstance(body.value, str) else json.dumps(body.value)
    if body.apply:
        return settings.apply_set_library_config(ctx, body.key, value)
    return settings.plan_set_library_config(ctx, body.key, value)


@router.get("/config/profile", response_model=TextFile)
def get_profile(ctx: CtxDep) -> TextFile:
    return settings.show_profile(ctx)


@router.put("/config/profile", response_model=TextChange)
def put_profile(body: TextBody, ctx: CtxDep) -> TextChange:
    if body.apply:
        return settings.apply_set_profile(ctx, body.text)
    return settings.plan_set_profile(ctx, body.text)
