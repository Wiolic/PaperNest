"""查新测试的替身与环境：实现 `OpenAlexClient` 的假客户端（样例虚构，DOI 前缀 10.5555/）。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any, Literal

from papernest.adapters.base import AuthorName, JobHandleLike, SourceRef, WorkMeta
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.context import ServiceContext

FIELD = "虚构催化剂"
Q1 = "fictional iridium oxygen evolution"
Q2 = "fictional acidic OER catalyst"
TODAY = date(2026, 12, 5)


def work(
    doi: str | None,
    title: str,
    *,
    year: int = 2025,
    type_: str = "article",
    journal: str = "Nature",
    oa_id: str | None = None,
    is_oa: bool | None = None,
    abstract: str | None = None,
) -> WorkMeta:
    return WorkMeta(
        source="openalex",
        doi=doi,
        title=title,
        authors=[AuthorName(literal="Ann Author"), AuthorName(literal="Bo Writer")],
        year=year,
        journal=journal,
        work_type=type_,
        openalex_id=oa_id or ("W" + (doi or title).replace("/", "").replace(".", "")[-9:]),
        publication_date=date(year, 3, 1),
        is_oa=is_oa,
        oa_url="https://example.org/oa.pdf" if is_oa else None,
        landing_url=f"https://example.org/{doi or 'x'}",
        abstract=abstract,
    )


class FakeOpenAlex:
    """按检索式返回预置的作品；记录每次调用。"""

    def __init__(
        self,
        works: dict[str, list[WorkMeta]] | None = None,
        *,
        sources: dict[str, str] | None = None,
        counts: dict[str, int] | None = None,
        fail: dict[str, PaperNestError] | None = None,
        cancel_on: str | None = None,
    ) -> None:
        self.works = works or {}
        self.sources = sources  # None：任何名字都解析成功
        self.counts = counts or {}
        self.fail = fail or {}
        self.cancel_on = cancel_on
        self.calls: list[dict[str, Any]] = []
        self.count_calls: list[dict[str, Any]] = []
        self.find_calls: list[str] = []

    def work_by_doi(self, doi: str) -> WorkMeta | None:
        return None

    def find_source(self, journal_name: str) -> SourceRef | None:
        self.find_calls.append(journal_name)
        if self.sources is None:
            return SourceRef(id=f"S{abs(hash(journal_name)) % 10**8}", display_name=journal_name)
        sid = self.sources.get(journal_name)
        return SourceRef(id=sid, display_name=journal_name) if sid else None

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
    ) -> Iterator[WorkMeta]:
        self.calls.append(
            {
                "search": search,
                "source_ids": list(source_ids),
                "from_date": from_date,
                "to_date": to_date,
                "search_scope": search_scope,
                "work_types": work_types,
            }
        )
        assert len(source_ids) <= 50, "适配器不分批，服务层必须分批"
        if search == self.cancel_on:
            raise PaperNestError(ErrorCode.CANCELLED, "已取消")
        if search in self.fail:
            raise self.fail[search or ""]
        for i, w in enumerate(self.works.get(search or "", [])):
            if i and i % 2 == 0 and job is not None:
                job.check_cancelled()  # 模拟页间检查
            yield w

    def count_works(
        self,
        *,
        search: str | None,
        source_ids: list[str],
        from_date: date | None,
        to_date: date | None,
        search_scope: Literal["title_abstract", "all"] = "title_abstract",
        work_types: list[str] | None = None,
    ) -> int:
        self.count_calls.append({"search": search, "source_ids": list(source_ids)})
        return self.counts.get(search or "", len(self.works.get(search or "", [])))


def set_discovery_toml(root: Path, **discovery: Any) -> None:
    """往库的 papernest.toml 追加 [discovery] 段。"""
    if not discovery:
        return
    lines = ["", "[discovery]", *(f"{k} = {v}" for k, v in discovery.items()), ""]
    path = root / "papernest.toml"
    path.write_text(path.read_text(encoding="utf-8") + "\n".join(lines), encoding="utf-8")


def open_ctx(
    root: Path,
    fake: FakeOpenAlex,
    *,
    monkeypatch: Any | None = None,
    today: date = TODAY,
) -> ServiceContext:
    ctx = ServiceContext.open(root)
    ctx.openalex = fake
    if monkeypatch is not None:
        monkeypatch.setattr("papernest.services.discovery._today", lambda: today)
    return ctx


def default_works() -> dict[str, list[WorkMeta]]:
    return {
        Q1: [
            work("10.5555/a.0001", "IrO2 nanosheets for acidic water oxidation"),
            work("10.5555/a.0002", "Ruthenium oxide catalysts in PEM electrolysis", year=2024),
            work("10.5555/a.0003", "Iron-rich cobalt oxide for oxygen evolution"),
        ],
        Q2: [
            work("10.5555/a.0001", "IrO2 nanosheets for acidic water oxidation"),  # 与 Q1 重叠
            work("10.5555/a.0004", "Ir-Ru alloy for acidic OER", is_oa=True),
            work("10.5555/a.0005", "A review of acidic OER catalysts", type_="review"),
        ],
    }
