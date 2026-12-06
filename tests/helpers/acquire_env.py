"""清单与下载测试的共用环境：假时钟、Unpaywall/Crossref 替身、httpx.MockTransport、样例 PDF。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from papernest.adapters.base import AuthorName, OaLocation, OaResult, WorkMeta
from papernest.adapters.http import HttpClient
from papernest.adapters.pdf_text import PdfiumExtractor
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.acquire import AcquireRuntime
from papernest.services.context import ServiceContext
from tests.helpers.minipdf import make_pdf

START = datetime(2026, 12, 5, 10, 0, 0)


class FakeClock:
    """sleep 推进时间；random 取固定值（默认 0，即不加抖动）。"""

    def __init__(self, start: datetime = START, rand: float = 0.0) -> None:
        self.t = start
        self.rand = rand
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += timedelta(seconds=s)

    def runtime(self) -> AcquireRuntime:
        return AcquireRuntime(now=self.now, sleep=self.sleep, random=lambda: self.rand)


class FakeUnpaywall:
    def __init__(self, table: dict[str, OaResult | None | PaperNestError] | None = None) -> None:
        self.table = table or {}
        self.calls: list[str] = []

    def lookup(self, doi: str) -> OaResult | None:
        self.calls.append(doi)
        v = self.table.get(doi)
        if isinstance(v, PaperNestError):
            raise v
        return v


class FakeCrossref:
    def __init__(self, works: dict[str, WorkMeta] | None = None, fail: bool = False) -> None:
        self.works = works or {}
        self.fail = fail

    def by_doi(self, doi: str) -> WorkMeta | None:
        if self.fail:
            raise PaperNestError(ErrorCode.EXTERNAL_SERVICE, "Crossref 不可用")
        return self.works.get(doi)

    def search_title(self, title: str, *, threshold: float) -> None:
        return None


def oa(
    doi: str,
    pdf: str | None = "https://oa.example.org/p.pdf",
    landing: str | None = None,
    locations: list[OaLocation] | None = None,
) -> OaResult:
    return OaResult(
        doi=doi,
        is_oa=bool(pdf or locations),
        pdf_url=pdf,
        landing_url=landing,
        host_type="publisher",
        locations=locations or [],
    )


def loc(url: str, host_type: str = "repository") -> OaLocation:
    return OaLocation(pdf_url=url, host_type=host_type)  # type: ignore[arg-type]


def crossref_work(doi: str, title: str, year: int = 2025) -> WorkMeta:
    return WorkMeta(
        source="crossref",
        doi=doi,
        title=title,
        authors=[AuthorName(given="Ann", family="Author")],
        year=year,
        journal="Nature",
        url=f"https://doi.org/{doi}",
    )


def pdf_for(doi: str, title: str = "A Fictional Title") -> bytes:
    return make_pdf([f"{title}\nhttps://doi.org/{doi}\nBody text of the page."])


def mock_http(handler: Callable[[httpx.Request], httpx.Response]) -> HttpClient:
    return HttpClient(cache_dir=None, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def make_ctx(lib: Path, **adapters: Any) -> ServiceContext:
    ctx = ServiceContext.open(lib)
    ctx.pdf_text = PdfiumExtractor()
    for k, v in adapters.items():
        setattr(ctx, k, v)
    return ctx


def set_acquire(ctx: ServiceContext, **kw: Any) -> None:
    for k, v in kw.items():
        setattr(ctx.library.config.acquire, k, v)


def add_wanted(ctx: ServiceContext, doi: str | None, title: str = "A Fictional Title", **kw: Any):  # type: ignore[no-untyped-def]
    return ctx.state.wanted_add(doi=doi, title=title, **kw)
