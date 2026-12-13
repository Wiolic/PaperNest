"""总览页的只读汇总（规格 09 第 4.1 节）：只读、不触网。"""

from __future__ import annotations

from datetime import datetime, timedelta

from pydantic import BaseModel

from papernest.core.index import PaperRow, SearchQuery
from papernest.core.state import UsageSummaryRow
from papernest.services import jobs, review, settings
from papernest.services.context import ServiceContext
from papernest.services.ingest_plan import list_inbox
from papernest.services.settings import LibraryInfo

RECENT_COUNT = 5
USAGE_DAYS = 7


class Overview(BaseModel):
    library: LibraryInfo
    papers_total: int
    papers_with_pdf: int
    metadata_only: int = 0  # 只有题录、没有 PDF 的条目数（10e）
    inbox_files: int  # 与 GET /inbox 同口径
    reviews_open: int
    keywords_total: int  # 索引里不同关键词数（精确值）
    recent: list[PaperRow]  # 最近入库 5 条，按入库时间倒序
    wanted_counts: dict[str, int]  # 与 AcquireStatus.wanted_counts 同口径
    jobs_running: int  # 排队中 + 运行中
    llm_key_set: bool
    usage_7d: list[UsageSummaryRow]


def overview(ctx: ServiceContext, *, now: datetime | None = None) -> Overview:
    ctx.index.sync()
    total = ctx.index.search(SearchQuery(limit=1)).library_total
    with_pdf = ctx.index.count_pdf_papers()
    recent = ctx.index.search(SearchQuery(sort="added_desc", limit=RECENT_COUNT)).items
    counts: dict[str, int] = {}
    for w in ctx.state.wanted_list():
        counts[w.status] = counts.get(w.status, 0) + 1
    since = (now or datetime.now()) - timedelta(days=USAGE_DAYS)
    return Overview(
        library=settings.library_info(ctx),
        papers_total=total,
        papers_with_pdf=with_pdf,
        metadata_only=ctx.index.count_metadata_only(),
        inbox_files=len(list_inbox(ctx)),
        reviews_open=len(review.list_items(ctx, status="open")),
        keywords_total=len(ctx.index.keyword_counts()),
        recent=recent,
        wanted_counts=counts,
        jobs_running=len(jobs.active_jobs(ctx)),
        llm_key_set=settings.key_status().source != "none",
        usage_7d=settings.usage_summary(ctx, since),
    )
