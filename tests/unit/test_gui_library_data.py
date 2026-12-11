"""文献页数据层的纯函数（不需要 PySide6）：DOI 识别、排序、日期、元数据行、研究笔记摘要。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from papernest.interfaces.gui.library_data import (
    ListFilter,
    RowData,
    added_label,
    detail_meta,
    doi_in,
    load_detail,
    load_rows,
    load_tags,
    note_date_label,
    note_snippet,
    sort_rows,
)
from papernest.services.context import ServiceContext


def _row(
    ck: str,
    *,
    title: str = "t",
    year: int | None = 2020,
    rating: int = 0,
    added: str = "2025-01-01T00:00:00",
    journal: str = "J",
) -> RowData:
    return RowData(ck, title, (), journal, year, rating, added, "", True)


def test_doi_in() -> None:
    assert doi_in("10.1021/jacs.4c14511") == "10.1021/jacs.4c14511"
    assert doi_in(" https://doi.org/10.1038/s41560-024-1.") == "10.1038/s41560-024-1"
    assert doi_in("doi: 10.1000/ABC") == "10.1000/ABC"
    assert doi_in("nickel catalyst") is None
    assert doi_in("10.1/x") is None


def test_sort_rows_missing_last_both_ways() -> None:
    rows = [_row("a", year=2020), _row("b", year=None), _row("c", year=2023)]
    assert [r.citekey for r in sort_rows(rows, "year", True)] == ["c", "a", "b"]
    assert [r.citekey for r in sort_rows(rows, "year", False)] == ["a", "c", "b"]
    rated = [_row("x", rating=0), _row("y", rating=5), _row("z", rating=2)]
    assert [r.citekey for r in sort_rows(rated, "rating", False)] == ["z", "y", "x"]


def test_sort_rows_title_and_note_times() -> None:
    rows = [_row("a", title="beta"), _row("b", title="Alpha"), _row("c", title="gamma")]
    assert [r.citekey for r in sort_rows(rows, "title", False)] == ["b", "a", "c"]
    times = {"c": "2026-01-02T00:00:00", "a": "2026-01-01T00:00:00"}
    assert [r.citekey for r in sort_rows(rows, "note", True, times)] == ["c", "a", "b"]


def test_sort_rows_ties_newest_first() -> None:
    rows = [_row("old", added="2024-01-01T00:00:00"), _row("new", added="2025-01-01T00:00:00")]
    assert [r.citekey for r in sort_rows(rows, "year", True)] == ["new", "old"]


def test_added_label() -> None:
    today = date(2026, 12, 11)
    assert added_label("2026-12-11T09:00:00", today) == "今天"
    assert added_label("2026-12-10T23:00:00", today) == "昨天"
    assert added_label("2026-03-02T00:00:00", today) == "03-02"
    assert added_label("2024-11-02T00:00:00", today) == "24-11-02"
    assert added_label("bad", today) == "bad"


def test_note_date_label() -> None:
    today = date(2026, 12, 11)
    assert note_date_label("2026-12-08T10:00:00", today) == "12 月 8 日"
    assert note_date_label("2025-12-08T10:00:00", today) == "2025 年 12 月 8 日"
    assert note_date_label(None, today) == ""


def test_detail_meta() -> None:
    meta = detail_meta("Joule", 2025, "9", "3", "612–630", ["A", "B", "C", "D", "E"], "ck")
    assert meta == "Joule 2025, 9(3), 612–630 · A, B, C, D 等 5 人 · ck"
    assert detail_meta(None, None, None, None, None, [], "ck") == "ck"


def test_note_snippet_strips_markdown() -> None:
    text = "- **结论**可用 [[2024-X|那篇]]\n\n```\ncode\n```\n第二段 RuO₂"
    assert note_snippet(text) == "结论可用 那篇 第二段 RuO2"


def test_load_from_fixture_library(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path, adapters="none")
    try:
        res = load_rows(ctx, ListFilter())
        assert res.total == res.library_total == len(res.rows) > 5
        jacs = next(r for r in res.rows if r.citekey == "2023-JACS-Nickel-Catalyst-Selective")
        assert jacs.rating == 4 and jacs.tags == ("电催化", "单原子")
        only = load_rows(ctx, ListFilter(tag="单原子", min_rating=4))
        assert {r.citekey for r in only.rows} == {"2023-JACS-Nickel-Catalyst-Selective"}
        hit = load_rows(ctx, ListFilter(text="10.1000/fix.0001"))
        assert hit.doi_hit == "2023-JACS-Nickel-Catalyst-Selective"
        tags = load_tags(ctx)
        assert tags[0].count >= tags[-1].count
        d = load_detail(ctx, "2023-JACS-Nickel-Catalyst-Selective")
        assert d.key == "虚构样例：这是一句话总结。 第二行。"
        assert [s.heading for s in d.sections] == ["研究问题与核心结论", "质疑与局限"]
        assert d.facts[0] == ("类型", "计算+实验")
        assert "XAS；in situ Raman；wacky probe" in d.facts[2][1]
    finally:
        ctx.close()
