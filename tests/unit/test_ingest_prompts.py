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
FULL_SECTIONS = [*SECTIONS, SectionCfg(id="further_reading", heading="值得追的参考文献")]
IDS = [s.id for s in SECTIONS]


def good(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "entry_type": "article",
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
    assert P.PROMPT_VERSION == "ingest_extract/5"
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
    text = P.render_system([("电池", "")], "课题", FULL_SECTIONS, "zh")
    required = [
        "只输出一个 JSON 对象",  # 1
        "只根据给定的文字判断",  # 2
        "填 null",  # 3
        "绝不编造",
        "仪器操作或培训手册",  # 4（R08；阶段 10 起判 other）
        "专利",
        "期刊研究论文",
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
        P._MISSING_CAVEATS_TRUNCATED,
        P._MISSING_REFS,
        "批判性评估",
        "恰好",  # 9
    ]
    for needle in required:
        assert needle in text, needle


def test_system_prompt_uses_current_headings_not_hardcoded_titles() -> None:
    secs = [
        SectionCfg(id="summary", heading="Summary X"),
        SectionCfg(id="relevance", heading="Fit-A"),
        SectionCfg(id="caveats", heading="Critique-B"),
        SectionCfg(id="further_reading", heading="Refs-C"),
    ]
    text = P.render_system([], "课题", secs, "zh")
    for h in ("Fit-A", "Critique-B", "Refs-C"):
        assert h in text
    for old in ("与我课题的关联", "质疑与局限", "值得追的参考文献"):
        assert old not in text


def test_system_prompt_skips_rules_for_missing_ids() -> None:
    text = P.render_system([], "课题", [SectionCfg(id="summary", heading="S")], "zh")
    assert "批判性评估" not in text
    assert "课题背景来写" not in text
    assert P._MISSING_CAVEATS_TRUNCATED not in text
    assert P._MISSING_REFS not in text


def test_placeholders_do_not_say_excerpt_when_untruncated() -> None:
    assert "摘录" not in P._MISSING_CAVEATS_TRUNCATED
    assert "摘录" not in P._MISSING_REFS
    text = P.render_system([], "课题", FULL_SECTIONS, "zh")
    assert "摘录" not in text
    assert "全文未被截断时不要使用这句话" in text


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


def test_methods_and_system_accept_string_lists() -> None:
    d = good(methods=[" DFT ", "", "AIMD"], system=["IrO2", " (110) "])
    ex = P.IngestExtraction.model_validate(d, context=ctx_ids())
    assert ex.methods == "DFT; AIMD"
    assert ex.system == "IrO2; (110)"
    strict = P.schema_for(["summary", "relevance", "caveats"]).model_validate(
        good(methods=["x", "y"])
    )
    assert strict.methods == "x; y"


def test_methods_empty_list_same_as_empty_string() -> None:
    # 空字符串本来就合法（默认值 ""），空列表与之一致
    assert P.IngestExtraction.model_validate(good(methods=""), context=ctx_ids()).methods == ""
    assert P.IngestExtraction.model_validate(good(methods=[]), context=ctx_ids()).methods == ""


def test_extra_fields_forbidden() -> None:
    with pytest.raises(ValidationError):
        P.IngestExtraction.model_validate(good(surprise=1), context=ctx_ids())


@pytest.mark.parametrize("placeholder", ["unknown", "N/A", "none", "", "Untitled"])
def test_missing_title_placeholders_become_none(placeholder: str) -> None:
    ex = P.IngestExtraction.model_validate(
        good(entry_type="other", title=placeholder, journal=placeholder)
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
        good(entry_type="other", tags=[], keywords=[], sections={}, condensed_title=None),
        context=ctx_ids(),
    )
    assert ex.is_journal_article is False


@pytest.mark.parametrize(
    "kind", ["article", "review", "conference", "preprint", "chapter", "book", "thesis"]
)
def test_seven_scholarly_types_get_required_field_checks(kind: str) -> None:
    ex = P.IngestExtraction.model_validate(good(entry_type=kind), context=ctx_ids())
    assert ex.entry_type == kind
    assert ex.is_journal_article is (kind in ("article", "review"))
    with pytest.raises(ValidationError, match="tags 需要 1–4"):
        P.IngestExtraction.model_validate(good(entry_type=kind, tags=[]), context=ctx_ids())
    with pytest.raises(ValidationError, match="keywords 需要 5–10"):
        P.IngestExtraction.model_validate(good(entry_type=kind, keywords=["a"]), context=ctx_ids())


def test_entry_type_required_and_closed_set() -> None:
    data = good()
    del data["entry_type"]
    with pytest.raises(ValidationError):
        P.IngestExtraction.model_validate(data, context=ctx_ids())
    with pytest.raises(ValidationError):
        P.IngestExtraction.model_validate(good(entry_type="report"), context=ctx_ids())
    with pytest.raises(ValidationError):  # 旧字段不再接受
        P.IngestExtraction.model_validate(good(is_journal_article=True), context=ctx_ids())


def test_system_prompt_describes_entry_types() -> None:
    text = P.render_system([], None, SECTIONS, "zh")
    for token in ("entry_type", "Proceedings", "not peer-reviewed", "Dissertation", "Chapter"):
        assert token in text
    assert "is_journal_article" not in text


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
