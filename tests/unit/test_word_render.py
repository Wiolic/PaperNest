"""services/word/render（规格 10 第 3 节）：内置样式与期望文字逐字比对，纯单元测试，不触网。"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.word.render import (
    BUILTIN_NAMES,
    Run,
    collapse_numbers,
    fix_punctuation,
    html_to_runs,
    list_styles,
    render,
    runs_text,
    separate_label,
)
from tests.helpers.word_fixture import load_cites, load_csl_items, load_expected, runs_markup

ITEMS = load_csl_items()
CITES = load_cites()


@pytest.mark.parametrize("style", list(BUILTIN_NAMES))
def test_style_matches_expected_text(style: str) -> None:
    rendered = render(style, ITEMS, CITES)
    exp_cites, exp_bib = load_expected(style)
    assert [runs_markup(c) for c in rendered.citations] == exp_cites
    assert [runs_markup(b) for b in rendered.bibliography] == exp_bib


@pytest.mark.parametrize("style", list(BUILTIN_NAMES))
def test_render_is_deterministic(style: str) -> None:
    a = render(style, ITEMS, CITES)
    b = render(style, ITEMS, CITES)
    assert a == b


def test_numbering_follows_document_order_and_repeats_share_number() -> None:
    r = render("ieee", ITEMS, CITES)
    assert runs_text(r.citations[0]) == runs_text(r.citations[3]) == "[1]"
    assert runs_text(r.citations[2]) == "[4], [5]"
    assert runs_text(r.bibliography[0]).startswith("[1] ")
    assert len(r.bibliography) == 11


def test_swapping_citations_renumbers() -> None:
    swapped = [CITES[5], *CITES[1:5], CITES[0]]
    r = render("ieee", ITEMS, swapped)
    assert runs_text(r.citations[0]) == "[1], [2]"
    assert runs_text(r.citations[5]) == runs_text(r.citations[3]) == "[7]"  # 同一篇编号相同


def test_nature_superscript_and_acs_italic_runs() -> None:
    nature = render("nature", ITEMS, CITES)
    assert nature.style_kind == "numeric"
    assert nature.citations[0] == [Run("1", superscript=True)]
    acs = render("american-chemical-society", ITEMS, CITES)
    italics = [r.text for r in acs.bibliography[0] if r.italic]
    bolds = [r.text for r in acs.bibliography[0] if r.bold]
    assert italics == ["J. Am. Chem. Soc.", "146"]
    assert bolds == ["2024"]


def test_author_date_kind_and_order() -> None:
    r = render("apa", ITEMS, CITES)
    assert r.style_kind == "author-date"
    # 文献表按字顺而非引用顺序
    assert runs_text(r.bibliography[0]).startswith("Abbott")


def test_missing_fields_do_not_raise() -> None:
    bare = {"x": {"id": "x", "type": "article-journal", "title": "Only a title"}}
    for style in BUILTIN_NAMES:
        r = render(style, bare, [["x"]])
        assert r.citations and r.bibliography


def test_unknown_citekey_does_not_raise(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        r = render("ieee", ITEMS, [["no-such-key"]])
    assert len(r.bibliography) == 0
    assert any("no-such-key" in rec.getMessage() for rec in caplog.records)


def test_unknown_style_is_invalid_argument() -> None:
    with pytest.raises(PaperNestError) as ei:
        render("no-such-style", ITEMS, CITES)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert "ieee" in ei.value.details["available"]


# ---- 样式列表与用户目录 ----

_MIN_CSL = """<?xml version="1.0" encoding="utf-8"?>
<style xmlns="http://purl.org/net/xbiblio/csl" class="in-text" version="1.0">
  <info>
    <title>{title}</title>
    <id>http://example.invalid/{title}</id>
    <category citation-format="numeric"/>
    <updated>2026-01-01T00:00:00+00:00</updated>
  </info>
  <citation>
    <layout prefix="&lt;" suffix="&gt;" delimiter=";">
      <text variable="citation-number"/>
    </layout>
  </citation>
  <bibliography>
    <layout>
      <text variable="title"/>
    </layout>
  </bibliography>
</style>
"""


def test_builtin_styles_all_available() -> None:
    infos = list_styles(None)
    assert [i.id for i in infos] == list(BUILTIN_NAMES)
    assert all(i.available and i.builtin and i.error is None for i in infos)
    by_id = {i.id: i for i in infos}
    assert by_id["apa"].kind == "author-date"
    assert by_id["nature"].kind == "numeric"
    assert by_id["ieee"].name == "IEEE"


def test_user_csl_dir_adds_and_overrides(tmp_path: Path) -> None:
    (tmp_path / "mine.csl").write_text(_MIN_CSL.format(title="Mine"), encoding="utf-8")
    (tmp_path / "ieee.csl").write_text(_MIN_CSL.format(title="My IEEE"), encoding="utf-8")
    infos = {i.id: i for i in list_styles(tmp_path)}
    assert infos["mine"].available and not infos["mine"].builtin and infos["mine"].name == "Mine"
    assert not infos["ieee"].builtin and infos["ieee"].name == "My IEEE"
    assert infos["nature"].builtin
    assert len(infos) == len(BUILTIN_NAMES) + 1
    # 用户的优先：渲染用用户那份
    r = render("ieee", ITEMS, [["2024-JACS-Mesoporous-TiO2"]], csl_dir=tmp_path)
    assert runs_text(r.citations[0]) == "<1>"
    assert (
        runs_text(r.bibliography[0]) == "Synthesis of mesoporous TiO2 supports for H2O2 production"
    )
    # 不给用户目录时仍是内置
    assert runs_text(render("ieee", ITEMS, [["2024-JACS-Mesoporous-TiO2"]]).citations[0]) == "[1]"


def test_bad_user_file_marked_unavailable_without_affecting_others(tmp_path: Path) -> None:
    (tmp_path / "broken.csl").write_text("<style><oops", encoding="utf-8")
    (tmp_path / "notcsl.csl").write_text('<?xml version="1.0"?><html/>', encoding="utf-8")
    infos = {i.id: i for i in list_styles(tmp_path)}
    for bad in ("broken", "notcsl"):
        assert not infos[bad].available
        assert infos[bad].error
    assert all(infos[s].available for s in BUILTIN_NAMES)
    with pytest.raises(PaperNestError) as ei:
        render("broken", ITEMS, CITES, csl_dir=tmp_path)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_missing_csl_dir_is_ignored(tmp_path: Path) -> None:
    assert len(list_styles(tmp_path / "nope")) == len(BUILTIN_NAMES)


# ---- HTML → Runs ----


def test_html_to_runs_formats_and_entities() -> None:
    runs = html_to_runs(
        "a <i>b</i><b>c</b> H<sub>2</sub>O x<sup>2</sup> "
        '<span style="font-variant:small-caps;">sc</span> &amp; &lt;t&gt; &quot;q&quot;'
    )
    assert runs_text(runs) == 'a bc H2O x2 sc & <t> "q"'
    assert any(r.italic and r.text == "b" for r in runs)
    assert any(r.bold and r.text == "c" for r in runs)
    assert any(r.subscript and r.text == "2" for r in runs)
    assert any(r.superscript and r.text == "2" for r in runs)
    assert any(r.small_caps and r.text == "sc" for r in runs)


def test_html_to_runs_merges_adjacent_same_format() -> None:
    runs = html_to_runs("<i>a</i><i>b</i> <i>c</i>")
    assert runs == [Run("ab", italic=True), Run(" "), Run("c", italic=True)]


def test_html_to_runs_nested_formats() -> None:
    assert html_to_runs("<b><i>x</i></b>") == [Run("x", italic=True, bold=True)]


def test_unknown_tags_keep_text_and_warn(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        runs = html_to_runs("keep <u>under</u> and <span style='color:red'>red</span>")
    assert runs_text(runs) == "keep under and red"
    assert all(not (r.italic or r.bold or r.small_caps) for r in runs)
    assert any("u" in rec.getMessage() and "span" in rec.getMessage() for rec in caplog.records)


# ---- 局部处理 ----


def test_fix_punctuation_double_dot_across_runs() -> None:
    runs = [Run("A. "), Run("et al.", italic=True), Run(". Title.")]
    assert runs_text(fix_punctuation(runs, punctuation_in_quote=False)) == "A. et al. Title."


def test_fix_punctuation_keeps_ellipsis() -> None:
    assert (
        runs_text(fix_punctuation([Run("a. . . b...c")], punctuation_in_quote=False))
        == "a. . . b...c"
    )
    assert runs_text(fix_punctuation([Run("x..y")], punctuation_in_quote=False)) == "x.y"


def test_fix_punctuation_in_quote() -> None:
    runs = [Run("“Title”, and “X”.")]
    assert runs_text(fix_punctuation(runs, punctuation_in_quote=True)) == "“Title,” and “X.”"
    assert runs_text(fix_punctuation(runs, punctuation_in_quote=False)) == runs_text(runs)


def test_separate_label() -> None:
    assert separate_label([Run("[1]A. Berg")], 1) == [Run("[1] A. Berg")]
    assert separate_label([Run("1.A")], 1) == [Run("1. A")]
    assert separate_label([Run("(12)"), Run("x", italic=True)], 12) == [
        Run("(12) "),
        Run("x", italic=True),
    ]
    assert separate_label([Run("[1] A")], 1) == [Run("[1] A")]  # 已有空格
    assert separate_label([Run("2024 report")], 1) == [Run("2024 report")]  # 不是本条编号
    assert separate_label([], 1) == []


# ---- 多语言 layout（规格 3.3a）：通用机制，不按样式 id ----

_MULTI_CSL = """<?xml version="1.0" encoding="utf-8"?>
<style xmlns="http://purl.org/net/xbiblio/csl" class="in-text" version="1.0">
  <info>
    <title>Multi</title>
    <id>http://example.invalid/multi</id>
    <category citation-format="numeric"/>
    <updated>2026-01-01T00:00:00+00:00</updated>
  </info>
  <citation>
    <layout prefix="[" suffix="]" delimiter=",">
      <text variable="citation-number"/>
    </layout>
    <layout locale="en" prefix="(" suffix=")" delimiter=";">
      <text variable="citation-number"/>
    </layout>
  </citation>
  <bibliography>
    <layout suffix="。">
      <text variable="citation-number" suffix=". "/>
      <text variable="title"/>
    </layout>
    <layout locale="en" suffix=".">
      <text variable="citation-number" suffix=") "/>
      <text variable="title"/>
    </layout>
  </bibliography>
</style>
"""


def _multi_items() -> dict[str, dict[str, object]]:
    return {
        "zh1": {"id": "zh1", "type": "book", "title": "中文书", "language": "zh"},
        "en1": {"id": "en1", "type": "book", "title": "English book", "language": "en"},
        "en2": {"id": "en2", "type": "book", "title": "Second", "language": "en-US"},
        "none": {"id": "none", "type": "book", "title": "No language"},
        "de1": {"id": "de1", "type": "book", "title": "Buch", "language": "de"},
    }


def test_multi_layout_picks_variant_by_item_language(tmp_path: Path) -> None:
    (tmp_path / "multi.csl").write_text(_MULTI_CSL, encoding="utf-8")
    cites = [["zh1"], ["en1"], ["en1", "en2"], ["zh1", "en1"], ["none"], ["de1"], ["en2"]]
    r = render("multi", _multi_items(), cites, csl_dir=tmp_path)
    got = [runs_text(c) for c in r.citations]
    # 单一语言且匹配 en → 英文 layout；中文、无语言、无匹配语言、混合 → 默认 layout
    assert got == ["[1]", "(2)", "(2;3)", "[1,2]", "[4]", "[5]", "(3)"]
    # 编号以默认变体（引用顺序）为准：zh1=1 en1=2 en2=3 none=4 de1=5
    bib = [runs_text(b) for b in r.bibliography]
    assert bib == ["1. 中文书。", "2) English book.", "3) Second.", "4. No language。", "5. Buch。"]


def test_multi_layout_is_not_applied_without_locale_layouts(tmp_path: Path) -> None:
    """多个 layout 但都没有 locale 时不拆变体，行为同旧（取第一个）。"""
    text = _MULTI_CSL.replace(' locale="en"', "")
    (tmp_path / "multi.csl").write_text(text, encoding="utf-8")
    r = render("multi", _multi_items(), [["en1"]], csl_dir=tmp_path)
    assert runs_text(r.citations[0]) == "[1]"


def test_gbt_english_items_use_et_al_and_chinese_use_deng() -> None:
    zh_authors = [{"literal": n} for n in ("张伟", "李娜", "王芳", "赵磊")]
    items = {
        "en": {
            "id": "en", "type": "article-journal", "title": "English paper", "language": "en",
            "author": [{"family": f, "given": "A"} for f in ("Aa", "Bb", "Cc", "Dd")],
            "container-title": "Nature", "issued": {"date-parts": [[2020]]},
        },
        "zh": {
            "id": "zh", "type": "article-journal", "title": "中文论文", "language": "zh",
            "author": zh_authors,
            "container-title": "化学学报", "issued": {"date-parts": [[2020]]},
        },
    }  # fmt: skip
    for sid in (
        "china-national-standard-gb-t-7714-2015-numeric",
        "china-national-standard-gb-t-7714-2015-author-date",
    ):
        r = render(sid, items, [["en"], ["zh"]])
        texts = [runs_text(b) for b in r.bibliography]
        en = next(t for t in texts if "English paper" in t)
        zh = next(t for t in texts if "中文论文" in t)
        assert "et al." in en and "等" not in en
        assert "等" in zh and "et al." not in zh


def test_collapse_double_punctuation() -> None:
    # 阶段 10b 验收：APA 网页标题以 ? 结尾时印出 "Production?."
    runs = html_to_runs("Tilton, J. (2025). <i>Could AEM Be the Game-Changer?</i>. IEEE Spectrum.")
    assert "".join(r.text for r in runs) == (
        "Tilton, J. (2025). Could AEM Be the Game-Changer? IEEE Spectrum."
    )
    assert "".join(r.text for r in html_to_runs("Wow!. Done..")) == "Wow! Done."
    assert "".join(r.text for r in html_to_runs("Wait... then")) == "Wait... then"  # 省略号不动
    assert "".join(r.text for r in html_to_runs("<i>J. Am. Chem. Soc.</i>. 2020")) == (
        "J. Am. Chem. Soc. 2020"
    )


@pytest.mark.parametrize(
    ("text", "delim", "want"),
    [
        ("2,3,4,5", ",", "2\u20135"),
        ("2,3,6", ",", "2,3,6"),
        ("1,2,3,5,6,7,9", ",", "1\u20133,5\u20137,9"),
        ("[4,5,6]", ",", "[4\u20136]"),
        ("7", ",", "7"),
        ("3, 4, 5", ", ", "3\u20135"),
    ],
)
def test_collapse_numbers(text: str, delim: str, want: str) -> None:
    assert runs_text(collapse_numbers([Run(text)], delim)) == want


def test_render_collapses_consecutive_numbers_only_when_style_says_so() -> None:
    # 10g ★ 验收：ACS 一处插 4 篇显示成 "2,3,4,5"，样式要求 "2–5"
    items = {
        f"k{i}": {
            "id": f"k{i}",
            "type": "article-journal",
            "title": f"T{i}",
            "author": [{"family": f"A{i}", "given": "B"}],
            "issued": {"date-parts": [[2020]]},
            "container-title": "J",
        }
        for i in range(1, 6)
    }
    cites = [["k1"], ["k2", "k3", "k4", "k5"]]
    acs = render("american-chemical-society", items, cites)
    assert runs_text(acs.citations[1]) == "2\u20135"
    ieee = render("ieee", items, cites)  # IEEE 样式未声明 collapse
    assert "\u2013" not in runs_text(ieee.citations[1])
