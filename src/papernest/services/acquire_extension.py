"""浏览器扩展的配对与安装位置（规格 8b 第 2、7 节）。

令牌只存系统凭据库（键 `extension_token`），从不写库目录与日志。`apply_pair` 把新令牌作为
返回值交给调用方，由 CLI 在用户终端里显示一次；本模块的数据模型里没有令牌字段，REST、MCP、
`--json` 输出因此不可能带出它。
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from papernest.adapters import secrets
from papernest.services.context import ServiceContext

__all__ = [
    "ExtensionStatus",
    "PairPlan",
    "apply_pair",
    "extension_dir",
    "extension_status",
    "plan_pair",
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExtensionStatus(_Model):
    paired: bool
    port: int
    path: str | None = None  # 扩展目录；找不到（既非安装包也非源码仓库）为 None


class PairPlan(_Model):
    paired: bool
    port: int
    action: Literal["create", "keep", "reset"]
    message: str


def extension_dir(candidates: Iterable[Path] | None = None) -> Path | None:
    """扩展目录：安装后在包内 `papernest/extension/`，开发环境在仓库根的 `extension/`。"""
    here = Path(__file__).resolve()
    if candidates is None:
        candidates = (here.parents[1] / "extension", here.parents[3] / "extension")
    for c in candidates:
        if (c / "manifest.json").is_file():
            return c
    return None


def extension_status(ctx: ServiceContext) -> ExtensionStatus:
    d = extension_dir()
    return ExtensionStatus(
        paired=secrets.get_extension_token() is not None,
        port=ctx.library.config.acquire.extension_port,
        path=str(d) if d is not None else None,
    )


def plan_pair(ctx: ServiceContext, *, reset: bool = False) -> PairPlan:
    paired = secrets.get_extension_token() is not None
    port = ctx.library.config.acquire.extension_port
    if not paired:
        return PairPlan(paired=False, port=port, action="create", message="将生成配对令牌")
    if reset:
        return PairPlan(
            paired=True, port=port, action="reset", message="将换新令牌；旧令牌立即作废"
        )
    return PairPlan(paired=True, port=port, action="keep", message="已配对")


def apply_pair(ctx: ServiceContext) -> str:
    """生成新令牌并存入凭据库，返回令牌（仅此一次，调用方只能在用户终端显示）。"""
    return secrets.new_extension_token()
