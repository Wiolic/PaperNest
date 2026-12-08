"""多个 router 共用的响应模型。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class JobAccepted(BaseModel):
    """任务型端点的 202 响应；进度走 GET /jobs/{id} 或 /jobs/{id}/events。"""

    job_id: str


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = {}


class ErrorBody(BaseModel):
    """统一错误体（形状同 app.py 的错误处理器），供路由声明非 2xx 响应。"""

    error: ErrorDetail
