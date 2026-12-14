"""services/word/refmatch（规格 10f 第 4 节）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from papernest.services.word.refmatch import (
    LibItem,
    match_all,
    match_reference,
    parse_reference_text,
)

_DATA = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "word" / "refstrings.json").read_text("utf-8")
)
_LIB = [
    LibItem(p["citekey"], p["title"], p["authors"], p["year"], p.get("doi"))
    for p in _DATA["library"]
]
_CASES = _DATA["cases"]


def test_fixture_covers_six_styles() -> None:
    styles = {c["style"] for c in _CASES}
    assert styles == {"acs", "rsc", "nature", "angew", "apa", "gbt7714"}


@pytest.mark.parametrize("case", _CASES, ids=[c["id"] for c in _CASES])
def test_parse_fields(case: dict) -> None:
    g = parse_reference_text(case["text"])
    assert g.doi == case["doi"]
    if case["url"]:
        assert g.url == case["url"].rstrip(".")
    assert g.year == case["year"]
    if case["first_author"]:
        assert g.first_author == case["first_author"]


@pytest.mark.parametrize("case", _CASES, ids=[c["id"] for c in _CASES])
def test_verdicts_never_wrong(case: dict) -> None:
    """确定的必须全对（认错率 0）；样例标"sure"的至少不能被判成别的篇。"""
    m = match_reference(1, case["text"], _LIB)
    exp = case["expect"]
    if m.verdict == "sure":
        assert exp["verdict"] == "sure"
        assert m.citekey == exp["citekey"]
        assert m.by == exp["by"]
    if exp["verdict"] == "unknown":
        assert m.verdict == "unknown"
    if exp["verdict"] == "candidates":
        assert m.verdict == "candidates"


def test_doi_cases_are_sure_by_doi() -> None:
    for c in _CASES:
        if c["expect"]["by"] == "doi":
            m = match_reference(1, c["text"], _LIB)
            assert (m.verdict, m.by, m.citekey) == ("sure", "doi", c["expect"]["citekey"])


def test_most_title_cases_are_sure() -> None:
    wanted = [c for c in _CASES if c["expect"]["verdict"] == "sure"]
    ok = sum(match_reference(1, c["text"], _LIB).verdict == "sure" for c in wanted)
    assert ok >= len(wanted) * 0.9


def test_doi_beats_title() -> None:
    lib = [
        LibItem(
            "A",
            "Completely different title about something else entirely",
            ["X Y"],
            2020,
            "10.1000/a",
        ),
        LibItem("B", "Some quite specific research title on catalysis", ["Z W"], 2020, "10.1000/b"),
    ]
    text = (
        "(1) Zed, W. Some quite specific research title on catalysis. "
        "Nature 2020, 1, 2. doi:10.1000/a."
    )
    m = match_reference(1, text, lib)
    assert (m.verdict, m.by, m.citekey) == ("sure", "doi", "A")


def test_same_score_downgrades_to_candidates() -> None:
    lib = [
        LibItem("A", "Reversible hydrogen storage in porous frameworks", ["Q R"], 2020),
        LibItem("B", "Reversible hydrogen storage in porous frameworks", ["Q R"], 2020),
    ]
    m = match_reference(
        1, "Rho, Q. Reversible hydrogen storage in porous frameworks. Nat. Mater. 2020, 3, 4.", lib
    )
    assert m.verdict == "candidates" and len(m.candidates) == 2


def test_two_refs_same_paper_become_candidates() -> None:
    lib = [LibItem("A", "Reversible hydrogen storage in porous frameworks", ["Q Rho"], 2020)]
    t = "Rho, Q. Reversible hydrogen storage in porous frameworks. Nat. Mater. 2020, 3, 4."
    res = match_all([(1, t), (2, t)], lib)
    assert [r.verdict for r in res] == ["candidates", "candidates"]
    assert all(r.duplicate for r in res)


def test_year_mismatch_lowers_score() -> None:
    lib = [LibItem("A", "Reversible hydrogen storage in porous frameworks", ["Q Rho"], 2020)]
    same = match_reference(
        1, "Rho, Q. Reversible hydrogen storage in porous frameworks. J. X 2020, 3, 4.", lib
    )
    diff = match_reference(
        1, "Rho, Q. Reversible hydrogen storage in porous frameworks. J. X 2015, 3, 4.", lib
    )
    assert same.candidates[0].score > diff.candidates[0].score


def test_webpage_extracts_url_and_is_unknown() -> None:
    g = parse_reference_text(
        "(21) Ministry of Energy. Annual hydrogen outlook report. 2021. https://example.org/report/2021."
    )
    assert g.url == "https://example.org/report/2021"
    assert g.year == 2021
    assert match_reference(21, g.text, _LIB).verdict == "unknown"


def test_prefix_forms_stripped() -> None:
    for pre in ("(3) ", "[3] ", "3. ", "3 "):
        assert parse_reference_text(
            pre + "Berg, A. A title that is long enough here. J. X 2020, 1, 2."
        ).text.startswith("Berg")


def test_first_author_variants() -> None:
    assert (
        parse_reference_text(
            "Wang L, Li M. A long enough title for the test[J]. Chem, 2020, 1: 2."
        ).first_author
        == "Wang"
    )
    assert (
        parse_reference_text(
            "A. Berg, C. Mendez, A long enough title for the test. J. X 2020."
        ).first_author
        == "Berg"
    )
    assert (
        parse_reference_text(
            "张伟, 李明. 氢能源材料研究进展[J]. 化学学报, 2021, 12(3): 45-52."
        ).first_author
        == "张伟"
    )
