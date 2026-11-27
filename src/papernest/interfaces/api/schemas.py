"""多个 router 共用的响应模型。"""

from __future__ import annotations

from pydantic import BaseModel


class JobAccepted(BaseModel):
    """任务型端点的 202 响应；进度走 GET /jobs/{id} 或 /jobs/{id}/events。"""

    job_id: str
