"""适配器的 Protocol 与数据类。服务层与测试替身都以此为准（规格 04 第 2 节）。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date, datetime
from pathlib import Path
from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict

M = TypeVar("M", bound=BaseModel)

Tier = Literal["extract", "summarize"]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class UsageRecord(_Frozen):
    at: datetime
    tier: Tier
    model: str
    prompt_tokens: int
    completion_tokens: int
    job_id: str | None = None


class LLMClient(Protocol):
    def complete_json(
        self,
        tier: Tier,
        system: str,
        user: str,
        schema: type[M],
        *,
        job_id: str | None = None,
        on_event: Callable[[str], None] | None = None,
    ) -> M: ...

    def complete_text(
        self, tier: Tier, system: str, user: str, *, job_id: str | None = None
    ) -> str: ...


class AuthorName(_Frozen):
    given: str | None = None
    family: str | None = None
    literal: str | None = None  # 机构作者只有 literal

    def display(self) -> str:
        """ "名 姓"，写进 Paper.authors。"""
        if self.given or self.family:
            return " ".join(p for p in (self.given, self.family) if p)
        return self.literal or ""


class WorkMeta(_Frozen):
    """Crossref / OpenAlex 的统一书目记录。"""

    source: Literal["crossref", "openalex"]
    doi: str | None = None
    title: str
    authors: list[AuthorName] = []
    year: int | None = None
    journal: str | None = None
    journal_short: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    work_type: str = ""
    issn: list[str] = []
    abstract: str | None = None
    url: str | None = None
    # 以下仅 OpenAlex 转换填写（阶段 8 查新用）
    openalex_id: str | None = None
    publication_date: date | None = None
    is_oa: bool | None = None
    oa_url: str | None = None
    landing_url: str | None = None


class TitleMatch(_Frozen):
    work: WorkMeta
    similarity: float


class CrossrefClient(Protocol):
    def by_doi(self, doi: str) -> WorkMeta | None: ...

    def search_title(self, title: str, *, threshold: float) -> TitleMatch | None: ...


class PdfText(_Frozen):
    pages: list[str]
    page_count: int
    char_count: int
    is_scanned: bool
    truncated: bool = False

    def text(self) -> str:
        return "\n\n".join(self.pages)


class PdfTextExtractor(Protocol):
    def extract(
        self, path: Path, *, max_chars: int | None = None, max_pages: int | None = None
    ) -> PdfText: ...


class OaResult(_Frozen):
    doi: str
    is_oa: bool
    pdf_url: str | None = None
    landing_url: str | None = None
    license: str | None = None
    host_type: Literal["publisher", "repository"] | None = None


class UnpaywallClient(Protocol):
    def lookup(self, doi: str) -> OaResult | None: ...


class SourceRef(_Frozen):
    id: str
    display_name: str
    issn_l: str | None = None


class JobHandleLike(Protocol):
    def check_cancelled(self) -> None: ...


class OpenAlexClient(Protocol):
    def work_by_doi(self, doi: str) -> WorkMeta | None: ...

    def find_source(self, journal_name: str) -> SourceRef | None: ...

    def iter_works(
        self,
        *,
        search: str | None,
        source_ids: list[str],
        from_date: date | None,
        to_date: date | None,
        search_scope: Literal["title_abstract", "all"] = "title_abstract",
        work_types: list[str] | None = None,
        job: JobHandleLike | None = None,
    ) -> Iterator[WorkMeta]: ...

    def count_works(
        self,
        *,
        search: str | None,
        source_ids: list[str],
        from_date: date | None,
        to_date: date | None,
        search_scope: Literal["title_abstract", "all"] = "title_abstract",
        work_types: list[str] | None = None,
    ) -> int: ...
