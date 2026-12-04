"""PaperSelection 与 select_papers（规格 07 第 1.1 节）。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import Status
from papernest.services.context import ServiceContext
from papernest.services.papers import PaperSelection, select_papers

CK_JACS = "2021-JACS-Ruthenium-Acid-Stability"
CK_NATCOMM = "2023-NatCommun-Quoted-Title-Hash"


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    yield c
    c.close()


def _cks(ctx: ServiceContext, **kw: object) -> list[str]:
    return [r.citekey for r in select_papers(ctx, PaperSelection(**kw))]  # type: ignore[arg-type]


def test_empty_selection_returns_all_sorted(ctx: ServiceContext) -> None:
    sel = PaperSelection()
    assert sel.is_empty()
    rows = select_papers(ctx, sel)
    assert len(rows) == 12
    keys = [(r.year if r.year is not None else 0, r.citekey) for r in rows]
    assert keys == sorted(keys)


def test_is_empty_false_when_any_condition() -> None:
    assert not PaperSelection(top_journals=True).is_empty()
    assert not PaperSelection(years=(2020, 2021)).is_empty()
    assert not PaperSelection(status=[Status.READ]).is_empty()


def test_citekeys_intersect_with_other_conditions(ctx: ServiceContext) -> None:
    assert _cks(ctx, citekeys=[CK_JACS, CK_NATCOMM]) == [CK_JACS, CK_NATCOMM]
    assert _cks(ctx, citekeys=[CK_JACS, CK_NATCOMM], years=(2023, 2023)) == [CK_NATCOMM]
    assert _cks(ctx, citekeys=["nope-nope"]) == []


def test_tags_any_hit_case_insensitive(ctx: ServiceContext) -> None:
    row = next(r for r in select_papers(ctx, PaperSelection()) if r.citekey == CK_JACS)
    tag = row.tags[0]
    flipped = tag.swapcase()
    got = _cks(ctx, tags=[flipped, "不存在的标签"])
    assert CK_JACS in got
    assert all(tag in r.tags for r in select_papers(ctx, PaperSelection(tags=[tag])))


def test_top_journals_match_normalizes_journal_names(ctx: ServiceContext) -> None:
    # 别名与全名归一后等价
    by_alias = _cks(ctx, journals=["J. Am. Chem. Soc."])
    by_full = _cks(ctx, journals=["Journal of the American Chemical Society"])
    assert by_alias == by_full and CK_JACS in by_alias
    top = select_papers(ctx, PaperSelection(top_journals=True))
    assert top and all(r.is_top_journal for r in top)
    assert CK_NATCOMM not in [r.citekey for r in top]


def test_top_journals_and_journals_mutually_exclusive(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as e:
        select_papers(ctx, PaperSelection(top_journals=True, journals=["Nature"]))
    assert e.value.code == ErrorCode.INVALID_ARGUMENT


def test_years_and_status(ctx: ServiceContext) -> None:
    assert all(r.year == 2022 for r in select_papers(ctx, PaperSelection(years=(2022, 2022))))
    skim = select_papers(ctx, PaperSelection(status=[Status.SKIMMED]))
    assert [r.citekey for r in skim] == [CK_JACS]
    with pytest.raises(PaperNestError) as e:
        select_papers(ctx, PaperSelection(years=(2024, 2020)))
    assert e.value.code == ErrorCode.INVALID_ARGUMENT


def test_title_and_keyword_regex(ctx: ServiceContext) -> None:
    assert _cks(ctx, title_regex="ruthenium") == [CK_JACS]
    # 体系字段参与 keyword_regex
    assert "2023-JACS-Nickel-Catalyst-Selective" in _cks(ctx, keyword_regex=r"Ni-N-C")
    # 关键词字段参与
    assert "2022-AdvMater-Copper-Silver-Interface" in _cks(ctx, keyword_regex="STM")


@pytest.mark.parametrize("field", ["title_regex", "keyword_regex"])
def test_bad_or_long_regex_rejected(ctx: ServiceContext, field: str) -> None:
    for pattern in ("(unclosed", "a" * 301):
        with pytest.raises(PaperNestError) as e:
            select_papers(ctx, PaperSelection(**{field: pattern}))  # type: ignore[arg-type]
        assert e.value.code == ErrorCode.INVALID_ARGUMENT
