"""P01：论文入库抽取 + 七节笔记（规格 05 第 4 节）。

只依赖 core 的纯模块；词表、课题背景、小节配置由服务层传入。
"""

from __future__ import annotations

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

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import SectionCfg, is_valid_doi, normalize_doi
from papernest.core.textsim import is_missing_title

# prompt 文字改动必须递增：它是抽取缓存键的一部分
PROMPT_VERSION = "ingest_extract/5"

NO_PROFILE_NOTE = "未配置课题背景"

# 默认小节配置里需要单独提要求的小节 id；标题一律取传入配置的当前 heading
RELEVANCE_ID = "relevance"
CAVEATS_ID = "caveats"
REFS_ID = "further_reading"

# R22 占位话：措辞不能与是否截断矛盾（未截断时不说"摘录"）
_MISSING_CAVEATS_TRUNCATED = "全文被截断，已提供的部分不足以判断局限性，建议精读全文后续部分核实"
_MISSING_REFS = "已提供的文字中未见参考文献列表，建议查全文参考文献列表"
_MISSING_VALUE = "原文未提供该数值，建议查全文/SI"


def tag_lines(tags: list[tuple[str, str]]) -> str:
    if not tags:
        return "（词表为空，可自行拟定 1 个最贴切的标签）"
    lines = []
    for name, desc in tags:
        lines.append(f"- {name}：{desc.strip()}" if desc.strip() else f"- {name}")
    return "\n".join(lines)


def check_language(language: str) -> None:
    """笔记语言检查；P01 与 P12 共用。目前只支持 zh。"""
    if language != "zh":
        raise PaperNestError(
            ErrorCode.NOT_SUPPORTED,
            f"笔记语言 {language!r} 暂不支持，目前只支持 zh",
            {"language": language},
        )


def background_text(profile: str | None) -> str:
    """课题背景的注入文字；没有配置时写固定的"未配置课题背景"。P01 与 P12 共用。"""
    return profile.strip() if profile and profile.strip() else NO_PROFILE_NOTE


def render_system(
    tags: list[tuple[str, str]],
    profile: str | None,
    sections: list[SectionCfg],
    language: str,
) -> str:
    """system 提示词。`language` 目前只支持 `zh`。"""
    check_language(language)
    background = background_text(profile)
    section_lines = "\n".join(f'- "{s.id}"：{s.heading}' for s in sections)
    ids = "、".join(f'"{s.id}"' for s in sections)
    by_id = {s.id: s.heading for s in sections}

    def ref(sid: str) -> str:
        return f'"{sid}"（{by_id[sid]}）'

    section_rules: list[str] = []
    if RELEVANCE_ID in by_id:
        section_rules.append(
            f"- {ref(RELEVANCE_ID)}一节必须基于下面给出的课题背景来写；"
            "关联度低就如实写关联度低，不要牵强附会；"
            f'如果课题背景是"{NO_PROFILE_NOTE}"，就如实写明未配置课题背景、无法判断关联。'
        )
    if CAVEATS_ID in by_id:
        section_rules.append(
            f"- {ref(CAVEATS_ID)}一节要以挑剔读者的视角做批判性评估：即使原文没有局限性段落，"
            "也要根据全文指出可检验的薄弱处，例如对照实验缺失、样本量或测试时长不足、"
            "测试条件与实际器件有差距、结论外推过度、数据前后不一致等；"
            "每一条都要落在文中的具体内容上（哪个结果、哪个条件），不要写泛泛的套话，也不要编造。"
            "只有当用户消息说明全文被截断、且已提供的部分确实不足以判断时，"
            f'才原样写："{_MISSING_CAVEATS_TRUNCATED}"；全文未被截断时不要使用这句话。'
        )
    if REFS_ID in by_id:
        section_rules.append(
            f"- {ref(REFS_ID)}一节列出文中被反复依赖、或被用作对比基准的文献，"
            "写出能从正文识别的信息（第一作者/年份/期刊或题目片段），不要只写编号；"
            "不要编造正文里没有的文献信息。"
            f'只有提供的文字里根本没有参考文献列表、也读不出任何线索时，才原样写："{_MISSING_REFS}"。'
        )
    caveats_ref = f"{ref(CAVEATS_ID)}一节" if CAVEATS_ID in by_id else "关于局限与质疑的小节"
    rules_text = "\n".join(section_rules)
    if rules_text:
        rules_text += "\n"
    return f"""你是文献精读助手。用户会给你一篇学术论文的全文文字（可能是全文的前一部分），\
请同时完成两件事：抽取元数据，并写出供研究者日后快速回顾的精读笔记正文。

# 输出格式
1. 只输出一个 JSON 对象。不要任何解释，不要 Markdown 代码围栏，JSON 之外不要有任何字符。
2. 只根据给定的文字判断，不要用文字之外的知识去补全或联想；信息不足就如实说明，不要脑补。
   如果用户消息说明只提供了全文的前 N 个字符，就把缺失的部分当作"没有提供"，如实写明。

# 元数据（字段名必须与下列完全一致）
- "entry_type"：文献类型，只能取下列 8 个值之一：
  "article"（期刊研究论文，默认）、"review"（期刊综述）、\
"conference"（会议论文：页眉或首页有 Proceedings / Conference / Symposium 字样）、\
"preprint"（预印本：有 arXiv、ChemRxiv、bioRxiv 等平台水印，或写有 not peer-reviewed）、\
"chapter"（书中的一章：有 Chapter 字样与书名页眉）、"book"（整本专著）、\
"thesis"（学位论文：封面有 Thesis / Dissertation / 学位论文）、\
"other"（非学术文献：仪器操作或培训手册、幻灯片、会议海报、专利文本、产品说明书、技术报告）。\
拿不准的研究论文判 "article"；\
所给文字明显不像学术文献（没有摘要段、没有页眉、不像投稿格式）时判 "other"。\
判 "other" 时，其余字段能填多少填多少，其余不必写满。
- "title"：论文英文原题（原文是中文就写中文原题）。拿不到填 null。
- "authors"：全部作者，原文顺序，每人写成"名 姓"（如 "Ada Lovelace"）。拿不到填 []。
- "year"：4 位整数的出版年份。文中没有明确出现就填 null，绝不编造年份。
- "journal"：期刊全名；非期刊条目写"出处"（会议论文写会议录名，没有就写会议名；预印本写平台名；\
书章写书名；专著写出版社；学位论文写学位授予单位）。拿不到填 null。
- "doi"：只填文中明确印在本文页眉页脚或首页上的本文 DOI，不要把参考文献里别人的 DOI 当作本文的。\
没有就填 null，绝不编造 DOI。不要写 "N/A"、"unknown" 之类的占位字符串，缺失一律用 null。
- "journal_abbr"：期刊简称，无空格、无句点；业界惯用全大写的保持全大写（如 JACS、PNAS），\
其余用驼峰式（如 ACSNano、NatCommun、AdvMater）。不要使用 ACIE 这类非规范缩写；\
这个值只在词表里没有该期刊时才被当作建议值使用，拿不准就填 null。
- "condensed_title"：提炼标题，3 到 6 个英文单词，用连字符连接\
（如 "Cobalt-Ketone-Hydrogenation"）。\
元素符号与领域缩写保持规范大小写（Ir、Co、Ru、Ti、Mn、Ni、Pt、OER、HER、PEM、PEMWE、AEM、AEMFC、\
TEM、SEM、DFT、AIMD、XPS、EELS、STEM、MEA、CCM 等），其余单词首字母大写。
- "type"：只能取 "computational"、"experimental"、"combined"、"review" 之一，拿不准填 null。
- "tags"：1 到 4 个，用于粗筛。优先从下面的标签词表里选名字（逐字照抄词表里的名称）；\
词表里确实没有合适的才新增 1 个。不要为了凑数把无关的标签硬塞给论文。
- "keywords"：5 到 10 个自由关键词，英文为主；意思相近的词只留一个，不要近义词并存\
（例如 DFT 与 first-principles 统一写 DFT；\
Ir dissolution 与 iridium dissolution 统一写 Ir dissolution）。\
不确定就少给，但不要少于 5 个。
- "methods"：方法关键词，必须是一个字符串（不是列表），多项之间用 "; " 分隔。\
计算类写泛函、AIMD 等；实验类写主要表征与制备手段；只写文中能确定的。
- "characterization"（字符串列表）：只列文中明确点名的表征技术；全文没有点名就填 []，\
纯计算论文填 []。\
缩写技术写成大写（DEMS、XPS、TEM、STEM、XRD、NMR、SEM、AFM、EELS、ICP-OES、GC-MS）；\
带实验条件前缀时，前缀只能是 "in situ"、"operando"、"ex situ" 之一（小写），\
与技术名之间只用一个空格，\
例如 "in situ Raman"，不要写 "insitu-Raman"、"in-situ-Raman"；\
in situ 与 operando 是不同的实验条件，不要合并。\
同一种技术全篇用同一个写法，不要缩写与全称并存。
- "system"：研究对象的简短描述，必须是一个字符串（不是列表）。

# 正文各节
"sections" 是一个对象，键必须恰好是下面这些 id，一个不多、一个不少，每一节都不能是空白：
{section_lines}
（合计 {len(sections)} 节：{ids}）
写作要求：
- 以中文为主；术语、化学式、材料与参数的名称保留英文原写法，不要硬译。
- 计算类论文的方法要点必须写明泛函、+U、k 点或 ENCUT、模型尺寸；\
实验类论文必须写明表征手段、关键条件、样品体系。
- 具体数值（泛函、+U 值、k 点、过电位、电流密度、稳定性时长等）只写文中明确出现的，并带原文单位；\
文中没有给出的数值，就写"{_MISSING_VALUE}"，绝不臆测。
- 关键数值要把测试条件和数值写在同一句里，不要把不同条件下的结果混在一起。
- 用户消息可能在正文之后附有"补充材料"（SI）。方法要点与关键数据可以引用补充材料，\
引用处标"（SI）"；补充材料与正文矛盾时以正文为准，并在{caveats_ref}指出这处矛盾。
{rules_text}- 其余各节同样只根据给定文字写，信息不足就明说。

# 标签词表（名称：说明）
{tag_lines(tags)}

# 课题背景
{background}
"""


def render_user(text: str, total_chars: int, si: list[tuple[str, str, int]] | None = None) -> str:
    """user 消息。`text` 是已截断的全文；`total_chars` 是截断前的原长。

    `si` 是 `(文件名, 已截断文字, 原长)` 列表，附在主文之后。
    """
    if total_chars > len(text):
        head = (
            f"以下为全文的前 {len(text)} 个字符（全文共 {total_chars} 个字符），"
            "后面的内容未提供，请在笔记里如实说明缺失的部分。\n\n"
        )
    else:
        head = "以下是论文的全文文字。\n\n"
    out = head + text
    for i, (name, si_text, si_total) in enumerate(si or [], start=1):
        provided = (
            "全部提供" if si_total <= len(si_text) else f"提供前 {len(si_text)} 字符，其余未提供"
        )
        out += f"\n\n===== 补充材料 {i}：{name}（共 {si_total} 字符，{provided}）=====\n{si_text}"
    return out


_STRING_FIELDS = (
    "title",
    "journal",
    "doi",
    "journal_abbr",
    "condensed_title",
)


EntryTypeName = Literal[
    "article", "review", "conference", "preprint", "chapter", "book", "thesis", "other"
]


class IngestExtraction(BaseModel):
    """P01 返回模型。小节 id 集合通过 `model_validate(..., context={"section_ids": [...]})`
    传入，或用 `schema_for(section_ids)` 得到带固定 id 集合的子类（供 `complete_json` 的
    修复重试使用）。两者都没给时只检查每节非空白。
    """

    model_config = ConfigDict(extra="forbid")
    expected_section_ids: ClassVar[tuple[str, ...] | None] = None

    entry_type: EntryTypeName
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    journal: str | None = None
    doi: str | None = None
    journal_abbr: str | None = None
    condensed_title: str | None = None
    type: Literal["computational", "experimental", "combined", "review"] | None = None
    tags: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    methods: str = ""
    characterization: list[str] = Field(default_factory=list)
    system: str = ""
    sections: dict[str, str] = Field(default_factory=dict)
    # 校验过程中产生的非致命警告（如 DOI 形态不合法被丢弃）
    warnings: list[str] = Field(default_factory=list)

    @property
    def is_journal_article(self) -> bool:
        return self.entry_type in ("article", "review")

    @field_validator(*_STRING_FIELDS, mode="before")
    @classmethod
    def _strip_str(cls, v: Any) -> Any:
        return v.strip() if isinstance(v, str) else v

    @field_validator("title", "journal", "journal_abbr", "condensed_title", mode="after")
    @classmethod
    def _missing_to_none(cls, v: str | None) -> str | None:
        return None if is_missing_title(v) else v

    @field_validator("authors", "keywords", "characterization", "tags", mode="before")
    @classmethod
    def _clean_list(cls, v: Any) -> Any:
        if not isinstance(v, list):
            return v
        out: list[Any] = []
        seen: set[str] = set()
        for item in v:
            if isinstance(item, str):
                item = item.strip()
                if not item:
                    continue
                if item.casefold() in seen:
                    continue
                seen.add(item.casefold())
            out.append(item)
        return out

    @field_validator("methods", "system", mode="before")
    @classmethod
    def _strip_text(cls, v: Any) -> Any:
        # 模型常把这两个字段写成字符串列表，直接合并省一轮修复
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
    def _check(self, info: ValidationInfo) -> IngestExtraction:
        # DOI：占位值 → None，归一化；不合法的置 None 并留警告（不判失败）
        if self.doi is not None:
            norm = normalize_doi(self.doi)
            if norm is None:
                self.doi = None
            elif not is_valid_doi(norm):
                self.warnings.append(f"抽取到的 DOI 形态不合法，已丢弃：{self.doi}")
                self.doi = None
            else:
                self.doi = norm
        if self.entry_type == "other":
            return self

        problems: list[str] = []
        if not self.title:
            problems.append("title 不能为空")
        if not self.condensed_title:
            problems.append("condensed_title 不能为空")
        if not 1 <= len(self.tags) <= 4:
            problems.append(f"tags 需要 1–4 个，实际 {len(self.tags)} 个")
        if not 5 <= len(self.keywords) <= 10:
            problems.append(f"keywords 需要 5–10 个，实际 {len(self.keywords)} 个")

        ids = self._section_ids(info)
        if ids is not None:
            missing = [i for i in ids if i not in self.sections]
            extra = [k for k in self.sections if k not in ids]
            if missing:
                problems.append(f"sections 缺少：{', '.join(missing)}")
            if extra:
                problems.append(f"sections 多出：{', '.join(extra)}")
        blank = [k for k, c in self.sections.items() if not c.strip()]
        if blank:
            problems.append(f"sections 有空白小节：{', '.join(blank)}")
        if ids is None and not self.sections:
            problems.append("sections 不能为空")
        if problems:
            raise ValueError("；".join(problems))
        return self

    @classmethod
    def _section_ids(cls, info: ValidationInfo) -> tuple[str, ...] | None:
        ctx = info.context
        if isinstance(ctx, dict) and ctx.get("section_ids") is not None:
            return tuple(ctx["section_ids"])
        return cls.expected_section_ids


def schema_for(section_ids: list[str]) -> type[IngestExtraction]:
    """带固定小节 id 集合的子类：`complete_json` 的校验与修复重试里无法传 context，用它代替。"""
    model = create_model("IngestExtractionStrict", __base__=IngestExtraction)
    model.expected_section_ids = tuple(section_ids)
    return model
