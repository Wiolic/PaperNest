"""P12：只据题录与摘要写简版笔记（规格 10e 第 4 节）。

只依赖 core 的纯模块与 P01 的公共片段（课题背景、标签词表、语言检查）；
词表、课题背景、小节配置由服务层传入。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, ClassVar, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    create_model,
    field_validator,
    model_validator,
)

from papernest.core.models import SectionCfg
from papernest.core.textsim import is_missing_title
from papernest.prompts.ingest_extract import background_text, check_language, tag_lines

# prompt 文字改动必须递增：它是抽取缓存键的一部分
PROMPT_VERSION = "abstract_note/1"

# 只据摘要能写的三节；其余配置小节由代码写成空串
SECTION_IDS: tuple[str, ...] = ("summary", "problem_conclusion", "relevance")

MAX_AUTHORS = 10
MAX_ABSTRACT_CHARS = 6000

NO_ABSTRACT_LINE = "没有摘要，只按标题判断；sections 必须是空对象 {}，不要写任何小节内容。"

_SECTION_GUIDE = {
    "summary": "用不超过三句话概括这篇论文做了什么、摘要里明确给出了什么结果。",
    "problem_conclusion": "写研究要解决的问题，以及摘要里明确给出的核心结论。",
    "relevance": (
        "必须基于下面给出的课题背景来写；关联度低就如实写关联度低，不要牵强附会；"
        "只能据摘要判断，判断依据不足就写明；"
        '如果课题背景是"未配置课题背景"，就如实写明未配置课题背景、无法判断关联。'
    ),
}


def _method_lines(methods: Sequence[str]) -> str:
    if not methods:
        return "（词表为空，只写摘要里明确点名的技术，名称照原文）"
    return "、".join(methods)


def render_system(
    tags: list[tuple[str, str]],
    profile: str | None,
    sections: list[SectionCfg],
    language: str,
    methods: Sequence[str] = (),
) -> str:
    """system 提示词。`language` 目前只支持 `zh`；`methods` 是表征方法词表里的规范名称。"""
    check_language(language)
    background = background_text(profile)
    by_id = {s.id: s.heading for s in sections}
    usable = [sid for sid in SECTION_IDS if sid in by_id]
    if usable:
        section_lines = "\n".join(
            f'- "{sid}"（{by_id[sid]}）：{_SECTION_GUIDE[sid]}' for sid in usable
        )
        sections_rule = (
            '"sections" 是一个对象，键只能取下面这些 id（可以少写，不能多写，不要写别的键）：\n'
            f"{section_lines}\n"
            '有摘要时至少要写出第一项的内容；没有摘要时 "sections" 必须是空对象 {}。'
        )
    else:
        sections_rule = '"sections" 一律填空对象 {}。'
    return f"""你是文献精读助手。用户会给你一篇学术论文的题录信息（标题、作者、年份、出处）和摘要。\
你只看到题录与摘要，没有全文。请据此抽取元数据，并写出供研究者日后快速回顾的简版笔记。

# 输出格式
1. 只输出一个 JSON 对象。不要任何解释，不要 Markdown 代码围栏，JSON 之外不要有任何字符。
2. 只根据给定的题录与摘要判断，不要用这些文字之外的知识去补全或联想；信息不足就如实说明，不要脑补。
3. 绝不编造摘要里没有的数值、样品名、表征方法；摘要没有说的方法与表征留空。

# 字段（字段名必须与下列完全一致）
- "entry_type"：只能取 "article"（期刊研究论文，默认）或 "review"（期刊综述）。\
题录与摘要明确表明是综述时才判 "review"，拿不准判 "article"。
- "journal_abbr"：期刊简称，无空格、无句点；业界惯用全大写的保持全大写（如 JACS、PNAS），\
其余用驼峰式（如 ACSNano、NatCommun、AdvMater）。不要使用 ACIE 这类非规范缩写；\
这个值只在词表里没有该期刊时才被当作建议值使用，拿不准就填 null。
- "condensed_title"：提炼标题，3 到 6 个英文单词，用连字符连接\
（如 "Cobalt-Ketone-Hydrogenation"）。\
元素符号与领域缩写保持规范大小写（Ir、Co、Ru、Ti、Mn、Ni、Pt、OER、HER、PEM、PEMWE、AEM、AEMFC、\
TEM、SEM、DFT、AIMD、XPS、EELS、STEM、MEA、CCM 等），其余单词首字母大写。
- "type"：只能取 "computational"、"experimental"、"combined"、"review" 之一，\
摘要或标题看不出来就填 null。
- "tags"：1 到 4 个，用于粗筛。优先从下面的标签词表里选名字（逐字照抄词表里的名称）；\
词表里确实没有合适的才新增 1 个。不要为了凑数把无关的标签硬塞给论文。
- "keywords"：自由关键词，英文为主；有摘要时 5 到 10 个；没有摘要时只写标题里能确定的，\
0 到 10 个，不要凑数。意思相近的词只留一个，不要近义词并存。
- "methods"：方法关键词，必须是一个字符串（不是列表），多项之间用 "; " 分隔；\
只写摘要里能确定的，没有就写空字符串 ""。
- "characterization"（字符串列表）：只列摘要里明确点名的表征技术；没有点名就填 []。\
缩写技术写成大写（XPS、TEM、XRD、NMR、SEM、AFM、EELS、ICP-OES、GC-MS）；\
带实验条件前缀时，前缀只能是 "in situ"、"operando"、"ex situ" 之一（小写），\
与技术名之间只用一个空格，例如 "in situ Raman"。可参考的表征方法词表（规范名称）：
{_method_lines(methods)}
- "system"：研究对象的简短描述，必须是一个字符串（不是列表）；看不出来就写空字符串 ""。
- {sections_rule}

# 写作要求（sections 内）
- 以中文为主；术语、化学式、材料与参数的名称保留英文原写法，不要硬译。
- 具体数值只写摘要里明确出现的，并带原文单位；摘要里没有的数值不要写，也不要推算。
- 每一节只写正文，不要重复小节标题。

# 标签词表（名称：说明）
{tag_lines(tags)}

# 课题背景
{background}
"""


def render_user(
    *,
    title: str,
    authors: Sequence[str],
    year: int | None,
    journal: str | None,
    entry_type: str,
    abstract: str | None,
) -> str:
    """user 消息：题录与摘要。作者最多列 10 位；没有摘要时明说只按标题判断。"""
    shown = list(authors)[:MAX_AUTHORS]
    author_text = "、".join(shown) if shown else "未知"
    if len(authors) > MAX_AUTHORS:
        author_text += f" 等（共 {len(authors)} 位）"
    lines = [
        "以下是一篇论文的题录信息与摘要（没有全文）。",
        "",
        f"标题：{title}",
        f"作者：{author_text}",
        f"年份：{year if year is not None else '未知'}",
        f"出处：{journal or '未知'}",
        f"来源类型（entry_type）：{entry_type}",
        "",
    ]
    if abstract and abstract.strip():
        lines.append("摘要：")
        lines.append(abstract.strip()[:MAX_ABSTRACT_CHARS])
    else:
        lines.append(NO_ABSTRACT_LINE)
    return "\n".join(lines)


class AbstractExtraction(BaseModel):
    """P12 返回模型。

    小节 id 集合与"有无摘要"通过 `model_validate(..., context={"section_ids": [...],
    "has_abstract": bool})` 传入，或用 `schema_for(...)` 得到固定了这两项的子类
    （供 `complete_json` 的修复重试使用）。两者都没给时，id 只检查在三节之内，
    不检查有无摘要。
    """

    model_config = ConfigDict(extra="forbid")
    expected_section_ids: ClassVar[tuple[str, ...] | None] = None
    expected_has_abstract: ClassVar[bool | None] = None

    entry_type: Literal["article", "review"]
    journal_abbr: str | None = None
    condensed_title: str | None = None
    type: Literal["computational", "experimental", "combined", "review"] | None = None
    tags: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    methods: str = ""
    characterization: list[str] = Field(default_factory=list)
    system: str = ""
    sections: dict[str, str] = Field(default_factory=dict)

    @field_validator("journal_abbr", "condensed_title", mode="before")
    @classmethod
    def _strip_str(cls, v: Any) -> Any:
        return v.strip() if isinstance(v, str) else v

    @field_validator("journal_abbr", "condensed_title", mode="after")
    @classmethod
    def _missing_to_none(cls, v: str | None) -> str | None:
        return None if is_missing_title(v) else v

    @field_validator("tags", "keywords", "characterization", mode="before")
    @classmethod
    def _clean_list(cls, v: Any) -> Any:
        if not isinstance(v, list):
            return v
        out: list[Any] = []
        seen: set[str] = set()
        for item in v:
            if isinstance(item, str):
                item = item.strip()
                if not item or item.casefold() in seen:
                    continue
                seen.add(item.casefold())
            out.append(item)
        return out

    @field_validator("methods", "system", mode="before")
    @classmethod
    def _strip_text(cls, v: Any) -> Any:
        if isinstance(v, list) and all(isinstance(i, str) for i in v):
            v = "; ".join(i.strip() for i in v if i.strip())
        return v.strip() if isinstance(v, str) else v

    @field_validator("sections", mode="before")
    @classmethod
    def _strip_sections(cls, v: Any) -> Any:
        if isinstance(v, dict):
            return {k: (c.strip() if isinstance(c, str) else c) for k, c in v.items()}
        return v

    @model_validator(mode="after")
    def _check(self, info: ValidationInfo) -> AbstractExtraction:
        problems: list[str] = []
        if not self.condensed_title:
            problems.append("condensed_title 不能为空")
        if not 1 <= len(self.tags) <= 4:
            problems.append(f"tags 需要 1–4 个，实际 {len(self.tags)} 个")
        ids, has_abstract = self._expectations(info)
        # 没有摘要时只按标题判断，关键词不强求下限，免得模型凑数编造
        low = 0 if has_abstract is False else 5
        if not low <= len(self.keywords) <= 10:
            problems.append(f"keywords 需要 {low}–10 个，实际 {len(self.keywords)} 个")

        allowed = [i for i in SECTION_IDS if ids is None or i in ids]
        # 三节之外的 id 说明模型没守规矩，拒收重试；三节之内但配置里没有的按规格 4 节忽略
        extra = [k for k in self.sections if k not in SECTION_IDS]
        if extra:
            problems.append(
                f"sections 只许 {', '.join(allowed) or '空对象'}，多出：{', '.join(extra)}"
            )
        filled = {k: c for k, c in self.sections.items() if c.strip() and k in allowed}
        if has_abstract is False:
            filled = {}  # 没摘要时写出的小节只能是编的，直接丢掉，不为此重试
        if has_abstract is True and not extra:
            need = "summary" if "summary" in allowed else (allowed[0] if allowed else None)
            if need is not None and need not in filled:
                problems.append(f"有摘要时 sections 里 {need} 不能为空")
        if problems:
            raise ValueError("；".join(problems))
        self.sections = filled  # 空白小节丢掉，由代码写成空串
        return self

    @classmethod
    def _expectations(cls, info: ValidationInfo) -> tuple[tuple[str, ...] | None, bool | None]:
        ids = cls.expected_section_ids
        has = cls.expected_has_abstract
        ctx = info.context
        if isinstance(ctx, dict):
            if ctx.get("section_ids") is not None:
                ids = tuple(ctx["section_ids"])
            if ctx.get("has_abstract") is not None:
                has = bool(ctx["has_abstract"])
        return ids, has


def schema_for(section_ids: list[str], has_abstract: bool) -> type[AbstractExtraction]:
    """固定了配置小节 id 集合与"有无摘要"的子类：`complete_json` 的校验与修复重试用。"""
    model = create_model("AbstractExtractionStrict", __base__=AbstractExtraction)
    model.expected_section_ids = tuple(section_ids)
    model.expected_has_abstract = has_abstract
    return model
