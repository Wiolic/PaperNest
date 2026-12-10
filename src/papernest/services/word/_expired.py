"""plan/apply 共用的小工具（纯，不碰端口）。"""

from __future__ import annotations

from typing import Any

from papernest.core.errors import ErrorCode, PaperNestError


def plan_expired(reason: str, **details: Any) -> PaperNestError:
    """预览之后文档、文件或库变了：apply 拒绝执行，请用户重新预览。

    仓库里没有专门的"计划已过期"错误码，沿用 invalid_argument 并在 details.reason 标明。
    """
    return PaperNestError(
        ErrorCode.INVALID_ARGUMENT,
        f"计划已过期（{reason}），请重新预览后再执行",
        {**details, "reason": "plan_expired", "why": reason},
    )
