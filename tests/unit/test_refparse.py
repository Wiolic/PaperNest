"""题录文件解析器（规格 10e 第 2 节）。样例全部虚构，见 tests/fixtures/refs/。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.refparse import (
    RefRecord,
    clean_abstract,
    entry_type_from_crossref,
    entry_type_from_openalex,
    parse_refs,
)

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "refs"


def _bib(body: str) -> list[RefRecord]:
    return parse_refs(body.encode("utf-8")).records


def _one(body: str) -> RefRecord:
    recs = _bib(body)
    assert len(recs) == 1
    return recs[0]


def test_bib_nested_braces_and_entry_types() -> None:
    """LEGACY_MAP 回归用例：嵌套花括号、引号值、跨行字段与类型映射。"""
    r = _one("@article{k, title = {Stability of {Ir}O$_2$ and {DFT} study}, year = 2020}")
    assert r.title == "Stability of IrO2 and DFT study"
    r = _one('@article{k, title = "Quoted {value} with {nested {braces}} here", year = "2020"}')
    assert r.title == "Quoted value with nested braces here"
    assert r.year == 2020
    r = _one("@article{k,\n  title = {A title\n     spanning   lines},\n  year = {2020}\n}")
    assert r.title == "A title spanning lines"
    types = {
        "article": "article",
        "inproceedings": "conference",
        "conference": "conference",
        "proceedings": "conference",
        "incollection": "chapter",
        "inbook": "chapter",
        "book": "book",
        "phdthesis": "thesis",
        "mastersthesis": "thesis",
        "thesis": "thesis",
        "online": "webpage",
        "electronic": "webpage",
        "www": "webpage",
        "techreport": "other",
        "manual": "other",
        "misc": "other",
    }
    for src, want in types.items():
        assert _one(f"@{src.upper()}{{k, TITLE = {{T}}}}").entry_type == want, src
    assert _one("@misc{k, title={T}, url={https://example.org/x}}").entry_type == "webpage"
    assert (
        _one("@misc{k, title={T}, url={https://example.org/x}, doi={10.1234/x}}").entry_type
        == "other"
    )


def test_bib_sample_file() -> None:
    res = parse_refs((FIX / "sample.bib").read_bytes(), "sample.bib")
    assert res.format == "bibtex"
    assert len(res.records) == 15
    assert len(res.errors) == 1
    assert res.errors[0].line == 130
    by_title = {r.title: r for r in res.records}
    irox = by_title["Stability of IrO2 Catalysts for DFT-Guided Water Splitting"]
    assert irox.journal == "Journal of Imaginary Membranes"  # @string 宏
    assert irox.pages == "101-118"
    assert irox.authors == ["Wen Zhao", "Mei-Ling Liu"]
    assert any("others" in w for w in irox.warnings)
    assert irox.abstract is not None and "\n\n" in irox.abstract and "<" not in irox.abstract
    assert irox.keywords == ["electrocatalysis", "DFT", "water splitting"]
    book = by_title["Principles of Hypothetical Surface Science"]
    assert book.journal == "Fictional University Press (Second Edition)"  # # 连接
    assert [r.entry_type for r in res.records][:3] == ["article", "article", "conference"]
    # 恢复：坏条目后面的条目仍被读到
    assert res.records[-1].title == "The Entry After the Broken One"


def test_bib_strings_months_comments_delimiters() -> None:
    res = parse_refs(
        b"""@comment{ @article{x, title={no}} }
@preamble{"\\foo"}
@string{a = "Alpha"}
@string{b = {Beta}}
@article(k, title = a # " and " # b, year = 1999, month = jan)
"""
    )
    assert len(res.records) == 1 and not res.errors
    assert res.records[0].title == "Alpha and Beta"


def test_bib_bad_entries_skipped_and_resume() -> None:
    res = parse_refs((FIX / "broken_entries.bib").read_bytes())
    assert [r.title for r in res.records] == ["Fine", 'Quoted " brace']
    assert [e.line for e in res.errors] == [2, 3]
    assert [r.index for r in res.records] == [1, 4]


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ('{\\"o}', "ö"),
        ("\\'e", "é"),
        ("\\~n", "ñ"),
        ("\\^a", "â"),
        ("\\`a", "à"),
        ("\\c{c}", "ç"),
        ("\\v{s}", "š"),
        ("\\u{a}", "ă"),
        ("\\={a}", "ā"),
        ("\\.{z}", "ż"),
        ("\\H{o}", "ő"),
        ("\\'{\\i}", "í"),
        ("\\ss{}", "ß"),
        ("\\o", "ø"),
        ("\\O", "Ø"),
        ("\\aa", "å"),
        ("\\AA", "Å"),
        ("\\ae", "æ"),
        ("\\l", "ł"),
        ("\\L", "Ł"),
        ("a \\& b \\% c \\_ d \\$ e \\# f \\{ g \\}", "a & b % c _ d $ e # f { g }"),
        ("H$_{2}$O and Na$^{+}$", "H2O and Na+"),
        (
            "\\textsubscript{x} \\textsuperscript{y} \\emph{z} \\textit{i} \\textbf{b} \\mathrm{m}",
            "x y z i b m",
        ),
        ("a~b", "a b"),
        ("\\foo{bar}", "bar"),
    ],
)
def test_latex_decode(raw: str, want: str) -> None:
    r = _one(f"@article{{k, title = {{{raw}}}}}")
    assert r.title == want


def test_latex_title_dashes_and_bare_command_warning() -> None:
    r = _one("@article{k, title = {A--B and C---D \\relax end}}")
    assert r.title == "A–B and C—D end"
    assert len([w for w in r.warnings if "LaTeX" in w]) == 1


def test_authors() -> None:
    r = _one(
        "@article{k, author = {Doe, Jane and Roe, Jr., Richard and John Smith"
        ' and {IUPAC Commission} and M{\\"u}ller, Hans and others}}'
    )
    assert r.authors == [
        "Jane Doe",
        "Richard Roe Jr.",
        "John Smith",
        "IUPAC Commission",
        "Hans Müller",
    ]
    assert any("others" in w for w in r.warnings)


def test_title_trailing_period_and_pages_and_year() -> None:
    r = _one("@article{k, title = {What now?}, pages = {1 -- 5}, year = {2020a}}")
    assert r.title == "What now?" and r.pages == "1-5" and r.year == 2020
    assert _one("@article{k, title = {Done.}, pages = {7–9}}").pages == "7-9"
    r = _one("@article{k, title = {T}, date = {2018-03-04}}")
    assert r.year == 2018
    r = _one("@article{k, title = {T}, year = {1500}}")
    assert r.year is None and r.warnings
    r = _one("@article{k, title = {T}, year = {in press}}")
    assert r.year is None and r.warnings


def test_doi_url_handling() -> None:
    r = _one("@article{k, title={T}, doi={https://doi.org/10.1234/ABC.5}}")
    assert r.doi == "10.1234/abc.5"
    r = _one("@article{k, title={T}, url={https://doi.org/10.1234/ABC.5}}")
    assert r.doi == "10.1234/abc.5" and r.url is None
    r = _one("@article{k, title={T}, doi={garbage}}")
    assert r.doi is None and any("DOI" in w for w in r.warnings)
    r = _one("@online{k, title={T}, url={HTTPS://Example.ORG:443/a#frag}, urldate={2024/02/03}}")
    assert r.url == "https://example.org/a" and r.accessed == date(2024, 2, 3)
    r = _one("@misc{k, title={T}, eprint={2301.00001}, archivePrefix={arXiv}}")
    assert r.url == "https://arxiv.org/abs/2301.00001" and r.entry_type == "preprint"
    assert _one("@misc{k, title={T}, doi={10.1101/2020.01.01.1}}").entry_type == "preprint"
    assert _one("@unpublished{k, title={T}, note={x}}").entry_type == "other"


def test_venue_priority() -> None:
    r = _one("@inproceedings{k, title={T}, publisher={P}, booktitle={B}, organization={O}}")
    assert r.journal == "B"
    r = _one("@phdthesis{k, title={T}, school={S}}")
    assert r.journal == "S"
    r = _one("@article{k, title={T}, journaltitle={JT}, number={3}}")
    assert r.journal == "JT" and r.issue == "3"


def test_ris_sample_file() -> None:
    res = parse_refs((FIX / "sample.ris").read_bytes(), "sample.ris")
    assert res.format == "ris" and len(res.records) == 10 and not res.errors
    r1, r2, r3, r4, r5, r6, r7, r8, r9, r10 = res.records
    assert r1.doi == "10.9999/jmm.2021.233" and r1.url is None  # UR 是 doi.org 链接
    assert r1.pages == "233-247" and r1.authors == ["Ada Okonkwo", "Lukas Weber"]
    assert r1.title == "Imaginary Alloys under Fictional Strain"
    assert r1.keywords == ["alloys", "strain"] and r1.abstract is not None
    assert r2.entry_type == "conference" and r2.doi == "10.9999/pss.2020.55" and r2.year == 2020
    assert (
        r3.entry_type == "chapter"
        and r3.pages == "12"
        and r3.url == "https://example.org/handbook/12"
    )
    assert r4.entry_type == "thesis" and r4.journal == "University of Nowhere"
    assert r5.entry_type == "webpage" and r5.accessed == date(2023, 2, 1)
    assert r6.title is not None and r6.title.endswith("Across Two Lines In The Export")  # 续行
    assert r6.authors == ["Ivan Petrov", "John Smith Jr."]
    assert r6.abstract is None  # "Short." 不足 50 字符
    assert r7.entry_type == "preprint"
    assert r8.entry_type == "book" and r8.journal == "Fictional House"
    assert (
        r9.entry_type == "other"
        and r9.doi == "10.9999/gen.2011.9"
        and r9.url == "https://example.org/a"
    )
    assert r10.year is None and r10.warnings


def test_ris_misc_forms() -> None:
    text = "TY - JOUR\nT1 - A\nAU - Last, First\nSP - 5\nPY - 2020/01/02/\nER -\n"
    r = parse_refs(text.encode()).records[0]
    assert r.title == "A" and r.pages == "5" and r.year == 2020 and r.authors == ["First Last"]
    crlf = "TY  - JOUR\r\nTI  - Title\r\nT2  - J\r\nEP  - 9\r\nER  - \r\n"
    r = parse_refs(crlf.encode()).records[0]
    assert r.title == "Title" and r.pages == "9"
    # TI 优先于 T1；T2 优先于 JO
    r = parse_refs(b"TY  - JOUR\nT1  - one\nTI  - two\nJO  - jo\nT2  - t2\nER  -\n").records[0]
    assert r.title == "two" and r.journal == "t2"
    # UNPB 无线索 -> other
    assert parse_refs(b"TY  - UNPB\nTI  - x\nER  -\n").records[0].entry_type == "other"
    # 没有 TY 的记录是坏条目
    bad = parse_refs(b"TY  - JOUR\nTI  - ok\nER  -\n\nTY  - JOUR\nER  -\n")
    assert len(bad.records) == 2


@pytest.mark.parametrize(
    ("ty", "want"),
    [
        ("JOUR", "article"),
        ("JFULL", "article"),
        ("EJOUR", "article"),
        ("MGZN", "article"),
        ("CPAPER", "conference"),
        ("CONF", "conference"),
        ("CHAP", "chapter"),
        ("BOOK", "book"),
        ("EBOOK", "book"),
        ("EDBOOK", "book"),
        ("THES", "thesis"),
        ("ELEC", "webpage"),
        ("WEB", "webpage"),
        ("BLOG", "webpage"),
        ("RPRT", "other"),
        ("GEN", "other"),
    ],
)
def test_ris_type_mapping(ty: str, want: str) -> None:
    r = parse_refs(f"TY  - {ty}\nTI  - T\nER  -\n".encode()).records[0]
    assert r.entry_type == want


def test_ris_unpb_with_preprint_cue() -> None:
    r = parse_refs(b"TY  - UNPB\nTI  - T\nUR  - https://arxiv.org/abs/2301.00001\nER  -\n")
    assert r.records[0].entry_type == "preprint"


def test_encodings() -> None:
    res = parse_refs((FIX / "gbk.ris").read_bytes())
    assert res.records[0].title == "虚构的氧化物催化剂研究"
    assert res.records[0].journal == "虚构材料学报" and not res.warnings
    bom = b"\xef\xbb\xbf" + b"@article{k, title={T}}"
    assert parse_refs(bom).records[0].title == "T"
    # latin-1 兜底：0xe9 单独出现既不是合法 utf-8 也不是合法 gb18030 序列
    res = parse_refs(b"@article{k, title={Caf\xe9 ok}}")
    assert res.warnings and "latin-1" in res.warnings[0]


def test_format_detection_and_limits() -> None:
    with pytest.raises(PaperNestError) as e:
        parse_refs(b"just some prose\nnothing here")
    assert e.value.code == ErrorCode.INVALID_ARGUMENT and "RIS" in e.value.message
    with pytest.raises(PaperNestError):
        parse_refs(b"")
    with pytest.raises(PaperNestError) as e2:
        parse_refs(b"@article{k, title={x}}\n" + b" " * (5 * 1024 * 1024))
    assert e2.value.code == ErrorCode.INVALID_ARGUMENT
    many = "".join(f"@misc{{k{i}, title={{T}}}}\n" for i in range(2001))
    with pytest.raises(PaperNestError) as e3:
        parse_refs(many.encode())
    assert e3.value.code == ErrorCode.INVALID_ARGUMENT
    ris_many = "TY  - GEN\nER  -\n" * 2001
    with pytest.raises(PaperNestError):
        parse_refs(ris_many.encode())
    # 注释行后才出现的格式特征
    assert parse_refs(b"% comment\n\n@misc{k, title={x}}").format == "bibtex"
    # 恰好 2000 条可以
    ok = "".join(f"@misc{{k{i}, title={{T}}}}\n" for i in range(2000))
    assert len(parse_refs(ok.encode()).records) == 2000


def test_clean_abstract() -> None:
    long = "This is a sufficiently long abstract text for the fifty character floor to pass."
    assert clean_abstract(f"Abstract: {long}") == long
    assert clean_abstract(f"ABSTRACT {long}") == long
    assert clean_abstract(f"摘要：{long}") == long
    jats = (
        f"<jats:title>Abstract</jats:title><jats:p>{long}</jats:p>"
        "<jats:p>Second &amp; last.</jats:p>"
    )
    assert clean_abstract(jats) == f"{long}\n\nSecond & last."
    assert clean_abstract(f"<p>{long}</p>\n<p>b</p>") == f"{long}\n\nb"
    assert clean_abstract("too short") is None
    assert clean_abstract("") is None
    assert clean_abstract(f"Abstractions are great. {long}") == f"Abstractions are great. {long}"
    assert clean_abstract(f"x &lt; y and {long}") == f"x < y and {long}"


@pytest.mark.parametrize(
    ("work_type", "want"),
    [
        ("journal-article", "article"),
        ("posted-content", "preprint"),
        ("proceedings-article", "conference"),
        ("book-chapter", "chapter"),
        ("book", "book"),
        ("monograph", "book"),
        ("edited-book", "book"),
        ("dissertation", "thesis"),
        ("report", "other"),
        ("", "other"),
    ],
)
def test_crossref_type_mapping(work_type: str, want: str) -> None:
    assert entry_type_from_crossref(work_type) == want


@pytest.mark.parametrize(
    ("work_type", "want"),
    [
        ("article", "article"),
        ("review", "review"),
        ("preprint", "preprint"),
        ("book-chapter", "chapter"),
        ("book", "book"),
        ("dissertation", "thesis"),
        ("dataset", "other"),
        ("", "other"),
    ],
)
def test_openalex_type_mapping(work_type: str, want: str) -> None:
    assert entry_type_from_openalex(work_type) == want
