"""P12（规格 10e 第 4 节）：提示词文字、user 消息、返回模型校验。不调 LLM。"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import NoteCfg
from papernest.prompts import abstract_note as P12
from papernest.prompts import ingest_extract as P01

SECTIONS = NoteCfg().sections
TAGS = [("电催化", "电催化反应与催化剂"), ("膜", "")]


def reply(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "entry_type": "article",
        "journal_abbr": None,
        "condensed_title": "Fictional-Oxide-Stability",
        "type": "experimental",
        "tags": ["电催化"],
        "keywords": ["a1", "b2", "c3", "d4", "e5"],
        "methods": "",
        "characterization": [],
        "system": "虚构体系",
        "sections": {"summary": "一句话。", "problem_conclusion": "问题。"},
    }
    base.update(kw)
    return base


IDS = [s.id for s in SECTIONS]


def test_prompt_version() -> None:
    assert P12.PROMPT_VERSION == "abstract_note/1"
    assert P12.PROMPT_VERSION != P01.PROMPT_VERSION


def test_system_mentions_abstract_only_and_injects_context() -> None:
    sys = P12.render_system(TAGS, "我研究虚构的氧化物催化剂。", SECTIONS, "zh", ["XPS", "TEM"])
    assert "你只看到题录与摘要，没有全文" in sys
    assert "我研究虚构的氧化物催化剂。" in sys
    assert "- 电催化：电催化反应与催化剂" in sys and "- 膜" in sys
    assert "XPS、TEM" in sys
    assert "绝不编造摘要里没有的数值、样品名、表征方法" in sys
    # 只列出配置里存在的三节；其余小节不出现
    for sid in ("summary", "problem_conclusion", "relevance"):
        assert f'"{sid}"' in sys
    assert '"caveats"' not in sys and '"method_points"' not in sys


def test_system_without_profile_uses_p01_note_and_empty_vocab_hint() -> None:
    sys = P12.render_system([], None, SECTIONS, "zh")
    assert P01.NO_PROFILE_NOTE in sys
    assert "词表为空" in sys


def test_system_skips_sections_missing_from_config() -> None:
    only = [s for s in SECTIONS if s.id == "summary"]
    sys = P12.render_system(TAGS, None, only, "zh")
    assert '"summary"' in sys and '"relevance"' not in sys
    none = [s for s in SECTIONS if s.id == "caveats"]
    assert '"sections" 一律填空对象 {}' in P12.render_system(TAGS, None, none, "zh")


def test_system_language_other_than_zh_rejected() -> None:
    with pytest.raises(PaperNestError) as ei:
        P12.render_system(TAGS, None, SECTIONS, "en")
    assert ei.value.code == ErrorCode.NOT_SUPPORTED


def test_p01_system_unchanged_by_shared_helpers() -> None:
    sys = P01.render_system(TAGS, "背景文字", SECTIONS, "zh")
    assert "# 课题背景\n背景文字\n" in sys
    assert "# 标签词表（名称：说明）\n- 电催化：电催化反应与催化剂\n- 膜\n" in sys
    assert P01.render_system([], "  ", SECTIONS, "zh").endswith(
        f"# 课题背景\n{P01.NO_PROFILE_NOTE}\n"
    )


def test_user_with_abstract() -> None:
    u = P12.render_user(
        title="T",
        authors=["A", "B"],
        year=2022,
        journal="J",
        entry_type="article",
        abstract="摘要正文",
    )
    assert "标题：T" in u and "作者：A、B" in u and "年份：2022" in u and "出处：J" in u
    assert "来源类型（entry_type）：article" in u
    assert u.endswith("摘要：\n摘要正文")
    assert "没有摘要" not in u


def test_user_without_abstract_says_title_only() -> None:
    u = P12.render_user(
        title="T", authors=[], year=None, journal=None, entry_type="article", abstract=None
    )
    assert "没有摘要，只按标题判断" in u
    assert "作者：未知" in u and "年份：未知" in u and "出处：未知" in u


def test_user_truncates_authors_to_ten() -> None:
    names = [f"Au{i}" for i in range(12)]
    u = P12.render_user(
        title="T", authors=names, year=2020, journal="J", entry_type="review", abstract="x"
    )
    assert "Au9" in u and "Au10" not in u and "共 12 位" in u


# ---- 返回模型 ----


def test_valid_reply_with_abstract() -> None:
    ex = P12.schema_for(IDS, True).model_validate(reply())
    assert ex.sections == {"summary": "一句话。", "problem_conclusion": "问题。"}


def test_extra_section_id_rejected() -> None:
    with pytest.raises(ValidationError, match="多出：caveats"):
        P12.schema_for(IDS, True).model_validate(reply(sections={"summary": "x", "caveats": "y"}))
    with pytest.raises(ValidationError, match="多出：bogus"):
        P12.AbstractExtraction.model_validate(reply(sections={"summary": "x", "bogus": "y"}))


def test_section_not_in_config_ignored() -> None:
    # 三节之内但配置里没有的 id：按规格 4 节忽略，不为此重试
    schema = P12.schema_for(["summary", "caveats"], True)
    ex = schema.model_validate(reply(sections={"summary": "x", "relevance": "y"}))
    assert ex.sections == {"summary": "x"}


def test_no_abstract_drops_sections_and_relaxes_keywords() -> None:
    schema = P12.schema_for(IDS, False)
    # 没摘要时写出的小节只能是编的：丢掉而不是拒收
    assert schema.model_validate(reply()).sections == {}
    assert schema.model_validate(reply(sections={"summary": "  "})).sections == {}
    # 只按标题判断，关键词可以少于 5 个
    assert schema.model_validate(reply(keywords=["IrO2"])).keywords == ["IrO2"]
    with pytest.raises(ValidationError, match="keywords 需要 5–10"):
        P12.schema_for(IDS, True).model_validate(reply(keywords=["IrO2"]))


def test_abstract_requires_summary() -> None:
    with pytest.raises(ValidationError, match="summary 不能为空"):
        P12.schema_for(IDS, True).model_validate(reply(sections={"relevance": "x"}))
    # 配置里没有 summary 时改要求第一个可用小节
    schema = P12.schema_for(["relevance"], True)
    assert schema.model_validate(reply(sections={"relevance": "x"})).sections == {"relevance": "x"}


def test_context_form_equals_schema_for() -> None:
    ctx_no = {"section_ids": IDS, "has_abstract": False}
    assert P12.AbstractExtraction.model_validate(reply(), context=ctx_no).sections == {}
    with pytest.raises(ValidationError, match="summary 不能为空"):
        P12.AbstractExtraction.model_validate(
            reply(sections={"relevance": "x"}), context={"section_ids": IDS, "has_abstract": True}
        )


@pytest.mark.parametrize("bad", ["conference", "preprint", "other", "book"])
def test_entry_type_only_article_or_review(bad: str) -> None:
    with pytest.raises(ValidationError):
        P12.schema_for(IDS, True).model_validate(reply(entry_type=bad))
    assert (
        P12.schema_for(IDS, True).model_validate(reply(entry_type="review")).entry_type == "review"
    )


def test_tags_and_keywords_ranges_and_title() -> None:
    schema = P12.schema_for(IDS, True)
    with pytest.raises(ValidationError, match="tags 需要 1–4 个"):
        schema.model_validate(reply(tags=[]))
    with pytest.raises(ValidationError, match="keywords 需要 5–10 个"):
        schema.model_validate(reply(keywords=["a", "b"]))
    with pytest.raises(ValidationError, match="condensed_title 不能为空"):
        schema.model_validate(reply(condensed_title="unknown"))
    # 去重后再数
    with pytest.raises(ValidationError, match="keywords"):
        schema.model_validate(reply(keywords=["a", "A", "b", "c", "d"]))


def test_list_methods_merged_and_extra_keys_forbidden() -> None:
    ex = P12.schema_for(IDS, True).model_validate(reply(methods=["DFT", "XPS"]))
    assert ex.methods == "DFT; XPS"
    with pytest.raises(ValidationError):
        P12.schema_for(IDS, True).model_validate(reply(title="not allowed"))
