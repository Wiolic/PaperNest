"""services/word/markers（规格 10f 第 3.2、3.3 节）。"""

from __future__ import annotations

import pytest

from papernest.services.word.markers import (
    Span,
    build_bracket_markers,
    build_superscript_markers,
    choose_form,
    expand_numbers,
    numbering_changes,
)


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("1", (1,)),
        ("2,3", (2, 3)),
        ("4–6", (4, 5, 6)),
        ("4-6", (4, 5, 6)),
        ("4—6", (4, 5, 6)),
        ("16–18", (16, 17, 18)),
        ("2,5–7", (2, 5, 6, 7)),
        ("2, 5 – 7", (2, 5, 6, 7)),
        ("26,28", (26, 28)),
        ("11，31", (11, 31)),
    ],
)
def test_expand(text: str, want: tuple[int, ...]) -> None:
    assert expand_numbers(text) == want


@pytest.mark.parametrize("text", ["6–4", "1–99", "1-3-5", "+", "-2", "2+", "®", "", "0", "a1"])
def test_not_citation(text: str) -> None:
    assert expand_numbers(text) is None


def test_out_of_range_numbers() -> None:
    assert expand_numbers("40", 40) == (40,)
    assert expand_numbers("41", 40) is None
    assert expand_numbers("38–41", 40) is None


def _sp(
    text: str, before: str = "text ", after: str = " more", para: int = 0, occ: int = 0
) -> Span:
    return Span(para, occ, text, before, after)


def test_charges_registered_and_units_are_not_plain_citations() -> None:
    spans = [_sp("+", "Co"), _sp("-2", "SO"), _sp("2+", "Fe"), _sp("®", "Nafion"), _sp("-1", "Cl")]
    markers, _ = build_superscript_markers(spans, 40)
    assert markers == []


def test_units_suspicious() -> None:
    spans = [
        _sp("1", "intro "),
        _sp("2", "area of 5 cm"),
        _sp("2", "per m", occ=1),
        _sp("2", "Fe(OH)", occ=2),
    ]
    markers, _ = build_superscript_markers(spans, 40)
    by_text = {(m.before, m.suspicious) for m in markers}
    assert ("intro ", False) in by_text
    assert ("area of 5 cm", True) in by_text
    assert ("per m", True) in by_text
    assert ("Fe(OH)", True) in by_text


def test_after_digit_and_paren() -> None:
    markers, _ = build_superscript_markers([_sp("1", "text 10"), _sp("2", "see (1)")], 40)
    assert [m.reasons for m in markers] == [("after_digit",), ("after_paren",)]


def test_word_not_unit_is_fine() -> None:
    markers, _ = build_superscript_markers([_sp("1", "as shown by Smith")], 40)
    assert markers[0].checked and not markers[0].reasons


def test_jump_introduction_suspicious() -> None:
    spans = [
        _sp("1", "a "),
        _sp("2,3", "b ", para=1),
        _sp("9", "c ", para=2),
        _sp("4", "d ", para=3),
    ]
    markers, _ = build_superscript_markers(spans, 40)
    assert [m.suspicious for m in markers] == [False, False, True, False]
    assert markers[2].reasons == ("jump",)


def test_repeat_is_not_jump() -> None:
    spans = [_sp("1", "a "), _sp("2", "b ", para=1), _sp("1", "c ", para=2)]
    markers, _ = build_superscript_markers(spans, 40)
    assert not any(m.suspicious for m in markers)


def test_glued_spans_merge_with_note() -> None:
    a = Span(0, 0, "1,", "x ", "2 y")
    b = Span(0, 1, "2", "x 1,", " y")
    markers, notes = build_superscript_markers([a, b], 40)
    assert len(markers) == 1 and markers[0].numbers == (1, 2)
    assert markers[0].text == "1,2" and len(markers[0].parts) == 2
    assert not markers[0].suspicious and len(notes) == 1


def test_non_adjacent_do_not_merge() -> None:
    a = Span(0, 0, "1", "x ", " and")
    b = Span(0, 1, "2", "and ", " y")
    markers, notes = build_superscript_markers([a, b], 40)
    assert len(markers) == 2 and notes == []


def test_bracket_markers_and_context() -> None:
    paras = [(0, "see [1] and [2,3] then [4–6] but [99] and [1] again")]
    markers = build_bracket_markers(paras, 40)
    assert [m.text for m in markers] == ["[1]", "[2,3]", "[4–6]", "[1]"]
    assert [m.occurrence for m in markers] == [0, 0, 0, 1]
    assert markers[0].before == "see " and markers[0].after.startswith(" and")
    assert markers[2].numbers == (4, 5, 6)


def test_choose_form_takes_more_and_ties_to_superscript() -> None:
    sup, _ = build_superscript_markers([_sp("1", "a "), _sp("2", "b ", para=1)], 40)
    br = build_bracket_markers([(0, "[1]")], 40)
    c = choose_form(sup, br)
    assert c.form == "superscript" and c.leftover == br
    assert choose_form(sup[:1], br).form == "superscript"  # 平手取上标
    c4 = choose_form(br, build_bracket_markers([(0, "[1] [2] [3]")], 40))
    assert c4.form == "bracket" and len(c4.markers) == 3


def test_numbering_changes() -> None:
    br = build_bracket_markers([(0, "[1] [3] [2,4]")], 10)
    assert numbering_changes(br) == [(3, 2), (2, 3)] or sorted(numbering_changes(br)) == [
        (2, 3),
        (3, 2),
    ]
    same = build_bracket_markers([(0, "[1] [2,3]")], 10)
    assert numbering_changes(same) == []
