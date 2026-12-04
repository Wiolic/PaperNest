"""MCP 工具模块共用的小助手：预览/执行的统一返回形态，与选择条件的构造。"""

from __future__ import annotations

from typing import Any

from papernest.core.models import Status
from papernest.services.papers import PaperSelection


def preview(value: Any) -> dict[str, Any]:
    """`apply=false` 时的返回：只给预览，库没有任何变化。"""
    return {"applied": False, "preview": value}


def done(value: Any) -> dict[str, Any]:
    """`apply=true` 且同步执行完时的返回。"""
    return {"applied": True, "result": value}


def queued(job_id: str) -> dict[str, Any]:
    """已提交后台任务：之后用 job_wait 等待结果。"""
    return {"applied": True, "job_id": job_id, "status": "queued"}


def build_selection(
    citekeys: list[str] | None = None,
    tags: list[str] | None = None,
    journals: list[str] | None = None,
    top_journals: bool = False,
    title_regex: str | None = None,
    keyword_regex: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    status: list[Status] | None = None,
) -> PaperSelection:
    """只给一端年份时另一端取开放值；其余校验交给 `select_papers`。"""
    years: tuple[int, int] | None = None
    if year_from is not None or year_to is not None:
        years = (0 if year_from is None else year_from, 9999 if year_to is None else year_to)
    return PaperSelection(
        citekeys=citekeys or [],
        tags=tags or [],
        journals=journals or [],
        top_journals=top_journals,
        title_regex=title_regex,
        keyword_regex=keyword_regex,
        years=years,
        status=status or [],
    )
