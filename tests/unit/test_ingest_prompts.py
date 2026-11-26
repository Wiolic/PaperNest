"""prompts/ingest_extract.py 与 prompts/si_identify.py（规格 05 第 4、5.2、12.2 节）。"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import SectionCfg
from papernest.core.textsim import MISSING_DOI_VALUES
from papernest.prompts import ingest_extract as P
from papernest.prompts import si_identify as S

SECTIONS = [
    SectionCfg(id="summary", heading="三句话总结"),
    SectionCfg(id="relevance", heading="与我课题的关联"),
    SectionCfg(id="caveats", heading="质疑与局限"),
]
IDS = [s.id for s in SECTIONS]


def good(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "is_journal_article": True,
        "title": "A fictional title",
        "authors": ["Ada Lovelace"],
        "year": 2024,
        "journal": "Journal of Imaginary Chemistry",
        "doi": "10.5555/fx.p1",
        "journal_abbr": "JImagChem",
        "condensed_title": "Fictional-Title",
        "type": "experimental",
        "tags": ["电池"],
        "keywords": ["a", "b", "c", "d", "e"],
        "methods": "m",
        "characterization": [],
        "system": "s",
        "sections": {"summary": "x", "relevance": "y", "caveats": "z"},
    }
    base.update(over)
    return base


def ctx_ids() -> dict[str, Any]:
    return {"section_ids": IDS}


# ---- system / user prompt ----


def test_prompt_versions_exist() -> None:
    assert P.PROMPT_VERSION == "ingest_extract/1"
    assert S.PROMPT_VERSION == "si_identify/1"


def test_system_prompt_contains_vocab_profile_and_all_section_ids() -> None:
    text = P.render_system(
        [("电池", "电池材料与器件"), ("膜", "")], "我研究质子交换膜电解水。", SECTIONS, "zh"
    )
    assert "- 电池：电池材料与器件" in text
    assert "- 膜" in text
    assert "我研究质子交换膜电解水。" in text
    for sec in SECTIONS:
        assert f'"{sec.id}"' in text
        assert sec.heading in text


@pytest.mark.parametrize("profile", [None, "", "   \n"])
def test_system_prompt_missing_profile_fixed_wording(profile: str | None) -> None:
    text = P.render_system([], profile, SECTIONS, "zh")
    assert P.NO_PROFILE_NOTE in text
    assert "词表为空" in text


def test_system_prompt_covers_all_required_constraints() -> None:
    text = P.render_system([("电池", "")], "课题", SECTIONS, "zh")
    required = [
        "只输出一个 JSON 对象",  # 1
        "只根据给定的文字判断",  # 2
        "填 null",  # 3
        "绝不编造",
        "教材或书籍章节",  # 4（R08）
        "专利",
        "研究论文与综述都算期刊论文",
        "1 到 4 个",  # 5
        "5 到 10 个",
        "近义词",
        "in situ",  # 6（R07）
        "operando",
        "ex situ",
        "纯计算论文填 []",
        "3 到 6 个英文单词",  # 7（R03）
        "ACIE",
        "全大写",
        "泛函",  # 8（R34、R14、R22）
        "ENCUT",
        "原文未提供该数值，建议查全文/SI",
        "原文摘录部分未见明确讨论局限性，建议精读全文/结论部分核实",
        "摘录部分未见明确引用线索，建议查全文参考文献列表",
        "恰好",  # 9
    ]
    for needle in required:
        assert needle in text, needle


def test_system_prompt_rejects_unsupported_language() -> None:
    with pytest.raises(PaperNestError) as ei:
        P.render_system([], None, SECTIONS, "en")
    assert ei.value.code == ErrorCode.NOT_SUPPORTED


def test_render_user_truncation_notice() -> None:
    full = P.render_user("abcdef", 6)
    assert "前" not in full.splitlines()[0]
    assert full.endswith("abcdef")
    cut = P.render_user("abc", 1000)
    assert "前 3 个字符" in cut
    assert "1000" in cut
    assert "未提供" in cut
    assert cut.endswith("abc")


# ---- IngestExtraction ----


def test_valid_extraction_passes_and_strips() -> None:
    ex = P.IngestExtraction.model_validate(
        good(title="  A title \n", authors=[" Ada Lovelace ", ""], tags=["电池", "电池 "]),
        context=ctx_ids(),
    )
    assert ex.title == "A title"
    assert ex.authors == ["Ada Lovelace"]
    assert ex.tags == ["电池"]


def test_extra_fields_forbidden() -> None:
    with pytest.raises(ValidationError):
        P.IngestExtraction.model_validate(good(surprise=1), context=ctx_ids())


@pytest.mark.parametrize("placeholder", ["unknown", "N/A", "none", "", "Untitled"])
def test_missing_title_placeholders_become_none(placeholder: str) -> None:
    ex = P.IngestExtraction.model_validate(
        good(is_journal_article=False, title=placeholder, journal=placeholder)
    )
    assert ex.title is None
    assert ex.journal is None


@pytest.mark.parametrize("placeholder", sorted(MISSING_DOI_VALUES - {""}) + ["  N/A  "])
def test_missing_doi_placeholders_become_none(placeholder: str) -> None:
    ex = P.IngestExtraction.model_validate(good(doi=placeholder), context=ctx_ids())
    assert ex.doi is None
    assert ex.warnings == []


def test_doi_is_normalized_and_invalid_doi_dropped_with_warning() -> None:
    ex = P.IngestExtraction.model_validate(
        good(doi="https://doi.org/10.5555/FX.P1."), context=ctx_ids()
    )
    assert ex.doi == "10.5555/fx.p1"
    bad = P.IngestExtraction.model_validate(good(doi="10.5555"), context=ctx_ids())
    assert bad.doi is None
    assert bad.warnings and "DOI" in bad.warnings[0]


@pytest.mark.parametrize(
    "over, needle",
    [
        ({"title": None}, "title"),
        ({"condensed_title": ""}, "condensed_title"),
        ({"tags": []}, "tags"),
        ({"tags": ["a", "b", "c", "d", "e"]}, "tags"),
        ({"keywords": ["a", "b", "c", "d"]}, "keywords"),
        ({"keywords": [str(i) for i in range(11)]}, "keywords"),
        ({"sections": {"summary": "x", "relevance": "y", "caveats": "   "}}, "空白"),
    ],
)
def test_journal_article_validation_failures(over: dict[str, Any], needle: str) -> None:
    with pytest.raises(ValidationError) as ei:
        P.IngestExtraction.model_validate(good(**over), context=ctx_ids())
    assert needle in str(ei.value)


def test_sections_error_lists_missing_and_extra() -> None:
    with pytest.raises(ValidationError) as ei:
        P.IngestExtraction.model_validate(
            good(sections={"summary": "x", "bogus": "y"}), context=ctx_ids()
        )
    msg = str(ei.value)
    assert "缺少：relevance, caveats" in msg
    assert "多出：bogus" in msg


def test_non_journal_skips_count_and_section_checks() -> None:
    ex = P.IngestExtraction.model_validate(
        good(is_journal_article=False, tags=[], keywords=[], sections={}, condensed_title=None),
        context=ctx_ids(),
    )
    assert ex.is_journal_article is False


def test_without_context_only_blank_check_applies() -> None:
    ex = P.IngestExtraction.model_validate(good(sections={"anything": "x"}))
    assert list(ex.sections) == ["anything"]
    with pytest.raises(ValidationError):
        P.IngestExtraction.model_validate(good(sections={}))


def test_schema_for_fixes_section_ids_without_context() -> None:
    strict = P.schema_for(IDS)
    assert strict.model_validate(good()).sections["summary"] == "x"
    with pytest.raises(ValidationError) as ei:
        strict.model_validate(good(sections={"summary": "x"}))
    assert "缺少" in str(ei.value)
    # 基类不被污染
    assert P.IngestExtraction.expected_section_ids is None


def test_dump_roundtrip_for_cache() -> None:
    ex = P.IngestExtraction.model_validate(good(), context=ctx_ids())
    again = P.IngestExtraction.model_validate(ex.model_dump(mode="json"), context=ctx_ids())
    assert again == ex


def test_type_literal_enforced() -> None:
    with pytest.raises(ValidationError):
        P.IngestExtraction.model_validate(good(type="计算"), context=ctx_ids())


# ---- si_identify ----


def test_si_prompts_and_model() -> None:
    assert "只输出一个 JSON" in S.render_system()
    assert "绝不要编造标题" in S.render_system()
    assert S.render_user("hello").endswith("hello")
    ok = S.SiIdentification.model_validate(
        {"is_si": True, "candidate_title": "  Some Title ", "confidence": "high"}
    )
    assert ok.candidate_title == "Some Title"
    blank = S.SiIdentification.model_validate(
        {"is_si": False, "candidate_title": "unknown", "confidence": "low"}
    )
    assert blank.candidate_title == ""
    none = S.SiIdentification.model_validate({"is_si": True, "candidate_title": None})
    assert none.candidate_title == ""
    with pytest.raises(ValidationError):
        S.SiIdentification.model_validate(
            {"is_si": True, "candidate_title": "x", "confidence": "?"}
        )
    with pytest.raises(ValidationError):
        S.SiIdentification.model_validate({"is_si": True, "extra": 1})
