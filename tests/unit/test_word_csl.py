"""services/word/csl.paper_to_csl（规格 10 第 0.1、3.2 节）。"""

from __future__ import annotations

import pytest

from papernest.core.models import Paper
from papernest.core.vocab import Vocab
from papernest.services.word.csl import paper_to_csl
from tests.helpers.word_fixture import load_items

PAPERS, VOCAB = load_items()
BY_KEY = {p.citekey: p for p in PAPERS}


def _csl(key: str) -> dict:
    return paper_to_csl(BY_KEY[key], VOCAB)


@pytest.mark.parametrize(
    ("key", "csl_type"),
    [
        ("2024-JACS-Mesoporous-TiO2", "article-journal"),
        ("2023-ChemRev-Single-Atom", "article-journal"),  # review
        ("2021-Conf-Perovskite-Interface", "paper-conference"),
        ("2024-Preprint-Flow-Batteries", "article"),
        ("2020-Chapter-Catalyst-Testing", "chapter"),
        ("2019-Book-Surface-Science", "book"),
        ("2018-Thesis-Zeolite-Growth", "thesis"),
        ("unknown-JFC-Lab-Report", "document"),  # other
    ],
)
def test_type_map_covers_all_entry_types(key: str, csl_type: str) -> None:
    csl = _csl(key)
    assert csl["type"] == csl_type
    assert csl["id"] == key


def test_all_eight_entry_types_present_in_fixture() -> None:
    assert {str(p.entry_type) for p in PAPERS} == {
        "article",
        "review",
        "conference",
        "preprint",
        "chapter",
        "book",
        "thesis",
        "webpage",
        "other",
    }


def test_article_fields() -> None:
    csl = _csl("2024-JACS-Mesoporous-TiO2")
    assert csl["container-title"] == "Journal of the American Chemical Society"
    assert csl["container-title-short"] == "J. Am. Chem. Soc."
    assert csl["volume"] == "146" and csl["issue"] == "12"
    assert csl["page"] == "8001–8012"
    assert csl["DOI"] == "10.1000/jacs.0001"
    assert csl["issued"] == {"date-parts": [[2024]]}
    assert "genre" not in csl and "publisher" not in csl


def test_no_iso_abbr_means_no_short_title() -> None:
    csl = _csl("unknown-JFC-Lab-Report")
    assert csl["container-title"] == "Journal of Fictional Catalysis"
    assert "container-title-short" not in csl  # 表里有该刊但没有 iso_abbr
    # 表里没有的出处同样不写
    assert "container-title-short" not in _csl("2021-Conf-Perovskite-Interface")


def test_missing_optional_fields_not_written() -> None:
    csl = _csl("unknown-JFC-Lab-Report")
    for k in ("issued", "volume", "issue", "page", "DOI"):
        assert k not in csl


def test_preprint_has_genre_and_container() -> None:
    csl = _csl("2024-Preprint-Flow-Batteries")
    assert csl["genre"] == "Preprint"
    assert csl["container-title"] == "ChemRxiv"


@pytest.mark.parametrize("key", ["2019-Book-Surface-Science", "2018-Thesis-Zeolite-Growth"])
def test_book_and_thesis_journal_is_publisher(key: str) -> None:
    csl = _csl(key)
    assert csl["publisher"] == BY_KEY[key].journal
    assert "container-title" not in csl


def test_no_journal_no_container() -> None:
    p: Paper = BY_KEY["2024-JACS-Mesoporous-TiO2"].model_copy(update={"journal": None})
    csl = paper_to_csl(p, VOCAB)
    assert "container-title" not in csl and "publisher" not in csl


def test_authors_split() -> None:
    assert _csl("2022-Nature-Wall-Interaction")["author"] == [
        {"family": "van der Waals", "given": "Erik"},
        {"family": "Hassan", "given": "Fatima"},
    ]
    assert _csl("2021-Conf-Perovskite-Interface")["author"] == [
        {"literal": "张伟"},
        {"literal": "李娜"},
        {"literal": "王芳"},
    ]
    assert _csl("2020-Chapter-Catalyst-Testing")["author"] == [
        {"literal": "Global Catalysis Consortium"}
    ]
    assert len(_csl("2023-ChemRev-Single-Atom")["author"]) == 21


def test_author_suffix() -> None:
    p = BY_KEY["2024-JACS-Mesoporous-TiO2"].model_copy(update={"authors": ["John Smith Jr."]})
    assert paper_to_csl(p, VOCAB)["author"] == [
        {"family": "Smith", "given": "John", "suffix": "Jr."}
    ]


def test_year_none_not_written() -> None:
    p = BY_KEY["2024-JACS-Mesoporous-TiO2"].model_copy(update={"year": None})
    assert "issued" not in paper_to_csl(p, Vocab(VOCAB.vocab_dir, [], [], [], []))


def test_iso_abbr_matches_by_journal_name_normalization() -> None:
    # 大小写与标点差异走 Vocab 现有的期刊名归一化
    p = BY_KEY["2024-JACS-Mesoporous-TiO2"].model_copy(
        update={"journal": "journal of the american chemical society"}
    )
    assert paper_to_csl(p, VOCAB)["container-title-short"] == "J. Am. Chem. Soc."


# ---- 网页、文章号、language（阶段 10 第 0b 段） ----


def test_webpage_csl_fields() -> None:
    csl = _csl("2024-Web-Electrolyzer-Safety-Guidance")
    assert csl["type"] == "webpage"
    assert csl["container-title"] == "Hydrogen Standards Portal"
    assert csl["URL"] == "https://standards.example.org/guidance/electrolyzer-safety"
    assert csl["accessed"] == {"date-parts": [[2025, 3, 14]]}
    assert csl["issued"] == {"date-parts": [[2024]]}
    assert csl["author"] == [{"literal": "National Hydrogen Standards Institute"}]
    assert "DOI" not in csl and "publisher" not in csl


def test_url_on_other_types_only_without_doi() -> None:
    base = BY_KEY["2024-JACS-Mesoporous-TiO2"]
    with_doi = base.model_copy(update={"url": "https://example.org/x"})
    assert "URL" not in paper_to_csl(with_doi, VOCAB)  # 有 DOI 不写，避免 APA 重复印网址
    no_doi = base.model_copy(update={"url": "https://example.org/x", "doi": None})
    assert paper_to_csl(no_doi, VOCAB)["URL"] == "https://example.org/x"
    assert "accessed" not in paper_to_csl(no_doi, VOCAB)


@pytest.mark.parametrize(
    ("pages", "key"),
    [
        ("8001–8012", "page"),
        ("8001-8012", "page"),
        ("45", "page"),
        ("1234", "page"),  # 纯数字且短：页码
        ("12345", "number"),  # 长度 ≥ 5：文章号
        ("e202301234", "number"),
        ("L123", "number"),
        ("S12-S20", "page"),  # 含区间符的永远是页码
    ],
)
def test_article_number_vs_page(pages: str, key: str) -> None:
    p = BY_KEY["2024-JACS-Mesoporous-TiO2"].model_copy(update={"pages": pages})
    csl = paper_to_csl(p, VOCAB)
    assert csl["page"] == pages
    assert ("number" in csl) == (key == "number")
    if key == "number":
        assert csl["number"] == pages


def test_language_by_title_cjk() -> None:
    assert _csl("2024-JACS-Mesoporous-TiO2")["language"] == "en"
    p = BY_KEY["2024-JACS-Mesoporous-TiO2"].model_copy(update={"title": "介孔二氧化钛载体的合成"})
    assert paper_to_csl(p, VOCAB)["language"] == "zh"
