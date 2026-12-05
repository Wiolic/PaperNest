"""P06：判断每篇候选文献对一条论点是 support / contradict / unclear（规格 07 第 2 节，R26）。

不依赖库内任何模块（仅标准库与 pydantic）。返回模型由 `schema_for(candidates)` 工厂生成，
citekey 必须在本批候选集里，越界进入修正轮。
审读提示：system 里每条约束的"为什么"写在注释里，不进提示词；改提示词文字必须递增 `PROMPT_VERSION`。
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PROMPT_VERSION = "cite_judge/2"

Verdict = Literal["support", "contradict", "unclear"]
BATCH_SIZE = 10  # 每批送判的候选数（规格 07 第 2.2 节）
SECTION_CAP = 3000  # 单个小节送入的字符上限，防止一批 10 篇撑爆上下文

_VERDICT_ALIASES = {
    "supports": "support",
    "supported": "support",
    "支持": "support",
    "contradicts": "contradict",
    "contradiction": "contradict",
    "contradicted": "contradict",
    "oppose": "contradict",
    "矛盾": "contradict",
    "反对": "contradict",
    "unknown": "unclear",
    "uncertain": "unclear",
    "不明": "unclear",
    "不明确": "unclear",
}


def render_system() -> str:
    # 每条约束为什么要有：
    # - 三值定义（R26）：最终引用决定权在人，标签必须有统一含义；信息不足就 unclear，
    #   不让模型为了"有结论"而猜。
    # - "理由只能基于给出的笔记内容"：用户据此决定是否去读原文；编造的理由比没有理由更糟。
    # - "部分支持部分矛盾要拆开说并填 contradicts_clause"：一个笼统标签会让用户引到
    #   只支持前半句的文献而不自知（R26）。
    # - "标题原样照抄"：旧系统要求输出带标题，便于用户肉眼核对 citekey 没被改写。
    # - "核心主张一致即 support"：第六段实测 189/203 判 unclear，原因是要求体系、材料牌号、
    #   器件类型逐项吻合；这些差别写进 reason 由用户取舍，不应让它挡住可引用的文献。
    # - "同类表征在不同体系里趋势可能相反"：旧系统踩过的坑——同一种表征（如 XANES 白线随电位
    #   的变化）在不同体系的论文里被报成相反趋势，只凭关键词会引到反对论点的文献。
    # - "每篇恰好一条、citekey 原样"：服务层按 citekey 对账，缺漏会被补成 unclear。
    return """你是学术写作助手。用户会给你一条陈述句（来自一篇论文的正文），\
以及一批候选文献的笔记摘要。请逐篇判断：这篇文献能不能作为该陈述句的引用依据。

# 输出格式
只输出一个 JSON 对象，不要任何解释，不要 Markdown 代码围栏：
{"judgments": [{"citekey": "...", "title": "...", "verdict": "support", "reason": "...", \
"contradicts_clause": null}]}
每篇候选恰好给一条判断，不要遗漏，不要重复，不要给候选之外的文献。

# 判断标准（verdict 只能取下面三个值）
- "support"：这篇文献的笔记内容支持陈述句的核心主张，即判 "support"。\
不要求体系、材料牌号、器件类型、测试条件与陈述句逐项吻合\
（例如陈述句说 PEMWE 而文献是 PEMFC，或陈述句泛称 Nafion 而文献用 Aquivion，\
只要核心主张一致就是 "support"）；这些差别写进 "reason"。
- "contradict"：这篇文献的数据或结论与陈述句矛盾。此时必须在 "contradicts_clause" 里写出\
矛盾落在陈述句的哪个分句（照抄该分句原文）。
- "unclear"：笔记内容与陈述句的核心主张无关，或信息不足以判断。
- verdict 不是 "contradict" 时，"contradicts_clause" 填 null。
- 笔记里没有支撑核心主张的内容就填 "unclear"，不要凭印象判 "support"。

# 理由
- "reason" 用一句中文，只能基于给出的笔记内容（体系、方法要点、关键图表与数据）；\
不要使用笔记之外的知识，不要编造笔记里没有的数据或结论。
- 一篇文献支持陈述句的一部分、又与另一部分矛盾时，在 reason 里拆开说明\
（哪部分被支持、哪部分被矛盾），verdict 填 "contradict" 并填写 "contradicts_clause"；\
不要笼统地打一个标签。
- 同一类表征或指标在不同材料体系里的变化趋势可能相反。\
关键词相同但结论方向与陈述句相反时，不能判 "support"，按上面的定义判 "contradict" 或 "unclear"；\
判断时核对的是核心主张的方向，不是体系或条件是否逐项相同。

# 标题
"title" 从输入里该篇的标题原样照抄，不翻译、不缩写、不改动。
"citekey" 同样必须与输入完全一致。
"""


@dataclass(frozen=True)
class Candidate:
    """送判的一篇候选（由服务层从索引与笔记里取好）。"""

    citekey: str
    year: int | None
    journal: str | None
    title: str
    system: str
    method_points: str
    key_results: str


def _section(content: str) -> str:
    s = content.strip()
    if not s or s.startswith("<!--"):  # 空或仅有模板占位注释视为空
        return "（无）"
    if len(s) > SECTION_CAP:
        return s[:SECTION_CAP] + f"\n……（已截断，原文共 {len(s)} 字符）"
    return s


def render_user(
    claim: str,
    candidates: Sequence[Candidate],
    headings: tuple[str, str] = ("方法要点", "关键图表与数据"),
) -> str:
    """user 消息。`headings` 是 (method_points, key_results) 两节当前配置里的标题。"""
    parts = [f"陈述句：{claim}", "", f"候选文献（共 {len(candidates)} 篇）："]
    for i, c in enumerate(candidates, start=1):
        parts += [
            "",
            f"### 候选 {i}",
            f"citekey: {c.citekey}",
            f"年份: {c.year if c.year is not None else '未知'}",
            f"期刊: {c.journal or '未知'}",
            f"标题: {c.title}",
            f"体系: {c.system.strip() or '（无）'}",
            f"【{headings[0]}】",
            _section(c.method_points),
            f"【{headings[1]}】",
            _section(c.key_results),
        ]
    return "\n".join(parts)


# ---- 返回模型 ----


class JudgeItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    citekey: str
    title: str = ""  # 只为让模型照抄标题以便肉眼核对；服务层用索引里的标题，不采信这里的
    verdict: Verdict
    reason: str
    contradicts_clause: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out: dict[str, Any] = dict(data)
        v = out.get("verdict")
        if isinstance(v, str):
            key = v.strip().casefold()
            out["verdict"] = _VERDICT_ALIASES.get(key, key)
        if isinstance(out.get("citekey"), str):
            out["citekey"] = out["citekey"].strip()
        for k in ("reason", "contradicts_clause", "title"):
            if isinstance(out.get(k), str):
                out[k] = out[k].strip()
        if not out.get("contradicts_clause"):
            out["contradicts_clause"] = None
        if out.get("title") is None:
            out["title"] = ""
        return out

    @field_validator("reason")
    @classmethod
    def _reason(cls, v: str) -> str:
        if not v:
            raise ValueError("reason 不能为空")
        return v


class JudgeResult(BaseModel):
    """P06 返回模型基类：`{"judgments": [...]}`。不检查 citekey 范围，请用 `schema_for`。"""

    model_config = ConfigDict(extra="ignore")

    judgments: list[JudgeItem] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _wrap(cls, data: Any) -> Any:
        if data is None:
            return {"judgments": []}
        if isinstance(data, list):
            return {"judgments": data}
        if isinstance(data, dict) and "judgments" not in data and "citekey" in data:
            return {"judgments": [data]}
        return data


def schema_for(candidates: Collection[str]) -> type[JudgeResult]:
    """生成只接受本批候选 citekey 的返回模型；越界 citekey 校验失败，由 LLM 适配器发起修正轮。"""
    allowed = frozenset(candidates)
    listing = ", ".join(sorted(allowed))

    class _Item(JudgeItem):
        @field_validator("citekey")
        @classmethod
        def _in_batch(cls, v: str) -> str:
            if v not in allowed:
                raise ValueError(f"citekey {v!r} 不在本批候选里；只能使用：{listing}")
            return v

    class _Result(JudgeResult):
        judgments: list[_Item] = Field(default_factory=list)  # type: ignore[assignment]

    return _Result
