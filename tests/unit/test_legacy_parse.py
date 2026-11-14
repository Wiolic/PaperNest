"""旧笔记容错解析的逐条单测（规格 03 第 3 节）。全部使用虚构内容。"""

from __future__ import annotations

import pytest

from papernest.migrate.legacy_parse import (
    LegacyParseError,
    clean_list,
    parse_legacy_note,
    parse_list_value,
    split_quoted_commas,
    unquote,
)


def _note(*fm_lines: str, body: str = "\n## 三句话总结\n内容\n") -> str:
    return "---\n" + "\n".join(fm_lines) + "\n---\n" + body


# ---- 边界与键值切分 ----


def test_frontmatter_bounded_by_first_two_dashes_lines() -> None:
    n = parse_legacy_note("---\ntitle: T\n---\n正文\n---\n不是 frontmatter\n")
    assert n.fields == {"title": "T"}
    assert n.body == "正文\n---\n不是 frontmatter\n"


def test_missing_frontmatter_or_closing_raises() -> None:
    with pytest.raises(LegacyParseError):
        parse_legacy_note("没有 frontmatter\n")
    with pytest.raises(LegacyParseError):
        parse_legacy_note("---\ntitle: T\n没有结束\n")
    with pytest.raises(LegacyParseError):
        parse_legacy_note("")


def test_leading_blank_lines_and_bom_tolerated() -> None:
    n = parse_legacy_note("﻿\n---\ntitle: T\n---\n")
    assert n.scalar("title") == "T"


def test_split_only_at_first_colon() -> None:
    n = parse_legacy_note(_note("title: Nickel catalysts: a study: part 2", "doi: 10.1/x:y"))
    assert n.scalar("title") == "Nickel catalysts: a study: part 2"
    assert n.scalar("doi") == "10.1/x:y"


def test_empty_value_does_not_swallow_next_line() -> None:
    n = parse_legacy_note(_note("rating:", "status: read", "journal:   ", "year: 2020"))
    assert n.scalar("rating") == ""
    assert n.scalar("journal") == ""
    assert n.scalar("status") == "read"
    assert n.scalar("year") == "2020"


def test_empty_list_value_does_not_swallow_next_line() -> None:
    n = parse_legacy_note(_note("related:", "tags: [A, B]", "si_files:"))
    assert n.items("related") == []
    assert n.items("si_files") == []
    assert n.items("tags") == ["A", "B"]
    assert n.list_fallback_keys == ()


def test_crlf_and_cr_newlines_normalized() -> None:
    text = "---\r\ntitle: T\r\nrating:\r\nstatus: read\r\n---\r\n\r\n## 小节\r\n行一\r\n行二\r\n"
    n = parse_legacy_note(text)
    assert n.fields == {"title": "T", "rating": "", "status": "read"}
    assert n.body == "\n## 小节\n行一\n行二\n"
    assert "\r" not in n.body


def test_blank_lines_in_frontmatter_ignored_and_garbage_recorded() -> None:
    n = parse_legacy_note(_note("title: T", "", "这行没有冒号", "  缩进续行: x"))
    assert n.fields == {"title": "T"}
    assert n.unparsed_lines == ("这行没有冒号", "  缩进续行: x")


def test_duplicate_keys_recorded_last_wins() -> None:
    n = parse_legacy_note(_note("title: A", "title: B"))
    assert n.scalar("title") == "B"
    assert n.duplicate_keys == ("title",)


def test_unknown_keys_recorded_not_dropped() -> None:
    n = parse_legacy_note(_note("title: T", "mystery: 1", "mystery2: 2"))
    assert n.unknown_keys == ("mystery", "mystery2")
    assert n.scalar("mystery") == "1"


def test_chinese_keys_known() -> None:
    n = parse_legacy_note(
        _note(
            "类型: 实验+计算",
            "方法关键词: DFT；XRD",
            "表征方法: [XRD, unmapped:EQE]",
            "体系: 虚构体系",
        )
    )
    assert n.unknown_keys == ()
    assert n.scalar("类型") == "实验+计算"
    assert n.items("表征方法") == ["XRD", "unmapped:EQE"]


# ---- 标量 ----


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("  plain  ", "plain"),
        ('"quoted"', "quoted"),
        ("'single'", "single"),
        ("\"mismatch'", "\"mismatch'"),
        ('"', '"'),
        ('""', ""),
        ('say "hi" now', 'say "hi" now'),
        ('"Title: with colon"', "Title: with colon"),
    ],
)
def test_unquote(raw: str, expected: str) -> None:
    assert unquote(raw) == expected


def test_scalar_values_unquoted_in_note() -> None:
    n = parse_legacy_note(_note('title: "A: B"', "journal: 'Joule'", "system:  spaced  "))
    assert n.scalar("title") == "A: B"
    assert n.scalar("journal") == "Joule"
    assert n.scalar("system") == "spaced"


# ---- 列表 ----


def test_plain_flow_list_uses_yaml_without_fallback() -> None:
    items, fb = parse_list_value("[OER, 电催化, Ni-Fe LDH]")
    assert items == ["OER", "电催化", "Ni-Fe LDH"]
    assert fb is False


def test_yaml_quoted_commas_without_fallback() -> None:
    items, fb = parse_list_value('["a, b", c]')
    assert items == ["a, b", "c"]
    assert fb is False


def test_unquoted_colon_space_falls_back_and_keeps_text() -> None:
    # yaml 会把 `a: b` 读成映射，这里必须保住原文
    items, fb = parse_list_value("[Ni: active site, OER]")
    assert items == ["Ni: active site", "OER"]
    assert fb is True


def test_fallback_is_quote_aware() -> None:
    items, fb = parse_list_value("[\"Smith, J.\", 'Doe, A.', Lee B: x]")
    assert items == ["Smith, J.", "Doe, A.", "Lee B: x"]
    assert fb is True


def test_non_string_yaml_results_fall_back_to_preserve_text() -> None:
    # yes→True、010→8、3→3 都会改数据；回退保留原文
    items, fb = parse_list_value("[yes, 010, 2D, 3]")
    assert items == ["yes", "010", "2D", "3"]
    assert fb is True


def test_keyword_with_comma_inside_quotes_roundtrips_through_note() -> None:
    n = parse_legacy_note(_note('keywords: ["oxygen evolution, OER", HER, "a [b], c"]'))
    assert n.items("keywords") == ["oxygen evolution, OER", "HER", "a [b], c"]


def test_apostrophe_inside_item_is_not_a_quote() -> None:
    items, fb = parse_list_value("[Fermi's level: x, d-band's center]")
    assert items == ["Fermi's level: x", "d-band's center"]
    assert fb is True


def test_unclosed_quote_treated_as_plain_text() -> None:
    assert split_quoted_commas('"open, b') == ['"open', "b"]


def test_list_without_brackets_falls_back_and_is_flagged() -> None:
    n = parse_legacy_note(_note("tags: OER, HER"))
    assert n.items("tags") == ["OER", "HER"]
    assert n.list_fallback_keys == ("tags",)


def test_empty_brackets_and_blank() -> None:
    assert parse_list_value("[]") == ([], False)
    assert parse_list_value("[  ]") == ([], False)
    assert parse_list_value("") == ([], False)


def test_fallback_keys_reported_once_per_key() -> None:
    n = parse_legacy_note(_note("tags: [a: b]", "keywords: [c: d]", "tags: [e: f]"))
    assert n.list_fallback_keys == ("tags", "keywords")


def test_split_keeps_empty_items_and_clean_list_drops_them() -> None:
    assert split_quoted_commas("a,, b ,") == ["a", "", "b", ""]
    assert clean_list(["a", "", " b ", "a", "  "]) == ["a", "b"]


# ---- 正文 ----


def test_body_preserved_verbatim_after_lf_normalization() -> None:
    body = "\n## 三句话总结\n行首  空格保留\n\n```\n## 代码里的标题\n```\n\n结尾\n\n"
    n = parse_legacy_note(_note("title: T", body=body))
    assert n.body == body
