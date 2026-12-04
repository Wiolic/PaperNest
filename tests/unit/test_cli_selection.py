"""CLI 选择器参数组：年份补全与字段映射。"""

from __future__ import annotations

from papernest.core.models import Status
from papernest.interfaces.cli.commands._selection import build_selection
from papernest.services.papers import PaperSelection


def test_empty_selection() -> None:
    sel = build_selection()
    assert sel == PaperSelection()
    assert sel.is_empty()


def test_years_completion() -> None:
    assert build_selection(year_from=2020).years == (2020, 9999)
    assert build_selection(year_to=2022).years == (0, 2022)
    assert build_selection(year_from=2020, year_to=2022).years == (2020, 2022)
    assert build_selection().years is None


def test_field_mapping() -> None:
    sel = build_selection(
        citekey=["a", "b"],
        tag=["膜"],
        journal=["JACS"],
        title_regex="Nickel",
        keyword_regex="cat.*",
        status=[Status.READ],
    )
    assert sel.citekeys == ["a", "b"]
    assert sel.tags == ["膜"]
    assert sel.journals == ["JACS"]
    assert not sel.top_journals
    assert sel.title_regex == "Nickel"
    assert sel.keyword_regex == "cat.*"
    assert sel.status == [Status.READ]
    assert build_selection(top_journals=True).top_journals
