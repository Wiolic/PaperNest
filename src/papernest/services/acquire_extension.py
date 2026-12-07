"""浏览器扩展的配对与安装位置（规格 8b 第 2、7 节）。

令牌只存系统凭据库（键 `extension_token`），从不写库目录与日志。`apply_pair` 把新令牌作为
返回值交给调用方：CLI 在用户终端里显示一次，REST 的 `pair/apply` 在响应里给一次（阶段 9，规格
09 第 7 节，这是唯一含令牌的响应）。本模块的数据模型里没有令牌字段，状态、`--json` 输出与 MCP
因此不可能带出它。
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from papernest.adapters import secrets
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services import jobs
from papernest.services.context import ServiceContext

__all__ = [
    "ExtensionStatus",
    "PairPlan",
    "RevealResult",
    "apply_pair",
    "extension_dir",
    "extension_status",
    "plan_pair",
    "reveal_dir",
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


def apply_pair(ctx: ServiceContext, *, reset: bool = False) -> str:
    """生成新令牌并存入凭据库，返回令牌（仅此一次，调用方只能给用户本人显示一次）。

    已配对且 reset=False → confirmation_required（不动旧令牌）；协助下载任务进行中 → locked，
    免得令牌在会话中途变化。
    """
    if plan_pair(ctx, reset=reset).action == "keep":
        raise PaperNestError(
            ErrorCode.CONFIRMATION_REQUIRED,
            "已配对：换新令牌会让旧令牌立即失效，需要明确确认（reset）",
            {"paired": True},
        )
    running = [j.id for j in jobs.active_jobs(ctx) if j.kind == "acquire_assist"]
    if running:
        raise PaperNestError(
            ErrorCode.LOCKED,
            "有协助下载正在运行，结束后再配对",
            {"active_jobs": running},
        )
    return secrets.new_extension_token()


class RevealResult(_Model):
    opened: bool = True


def reveal_dir(ctx: ServiceContext) -> RevealResult:
    """在系统文件管理器里打开扩展目录（只在运行本服务的机器上）。"""
    d = extension_dir()
    if d is None:
        raise PaperNestError(ErrorCode.NOT_FOUND, "找不到扩展目录（安装包里没有 extension/）")
    ctx.opener(d)
    return RevealResult()
