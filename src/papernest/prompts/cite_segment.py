"""P07：把一段正文拆成独立论点，判断是否需要引用，并给检索关键词（规格 07 第 2 节）。

不依赖库内任何模块（仅标准库与 pydantic）。形态同 `performance_extract`。
审读提示：system 里每条约束的"为什么"写在注释里，不进提示词；改提示词文字必须递增 `PROMPT_VERSION`。
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

PROMPT_VERSION = "cite_segment/2"

Mode = Literal["sentence", "paragraph"]

_TRUE_WORDS = frozenset({"true", "yes", "y", "1", "是", "需要"})
_FALSE_WORDS = frozenset({"false", "no", "n", "0", "否", "不需要", "无需"})


def render_system() -> str:
    # 每条约束为什么要有：
    # - "2–5 条、不过度拆分不遗漏"：拆太细则检索与判断次数暴增，拆太粗则一条论点里夹带
    #   多个可独立引用的事实，判断标签会含混（旧系统的经验值）。
    # - "创新点、纯逻辑推导、过渡句不需要引用"：这类句子硬找文献只会引出无关或牵强的引用，
    #   而且必须在结果里留下原因（R26），不能静默丢弃。
    # - "text 尽量原样摘录"：用户要把结果对回自己的原文，改写后对不上。
    # - "keyword_regex 中英文并写、给同义说法与缩写、短语短"：笔记正文是中文而标题与关键词是英文，
    #   只写英文会漏掉正文命中；检索按词匹配（短语里的词全部出现即命中，不要求相邻），
    #   所以短语要短（1–4 个词），写整句只会让 AND 条件过严；服务层按 | 切开后当字面短语检索，
    #   写了 .* 之类只会变成检索噪声。
    # - "只输出 JSON"：服务层按结构解析，不再用正则抠 Markdown（旧系统的毛病）。
    return """你是学术写作助手。用户会给你一段论文正文（或一句话），\
请把它拆成若干条"独立论点"，判断每条是否需要引用文献，并为需要引用的论点给出检索关键词。

# 输出格式
只输出一个 JSON 对象，不要任何解释，不要 Markdown 代码围栏：
{"claims": [{"text": "...", "needs_citation": true, "reason_if_not": "", "keyword_regex": "..."}]}

# 拆分
- 一段话通常拆出 2 到 5 条论点。不要过度拆分（一个事实不要拆成几条），\
也不要遗漏（原文里每一个可独立引用的事实、结论或方法描述都要有对应论点）。
- 按原文顺序输出。
- "text"：该论点对应的原文片段，尽量原样摘录，不要改写、翻译或总结。

# 是否需要引用
- 需要引用：陈述已有研究的事实、数据、结论、方法或领域共识，"needs_citation" 填 true。
- 不需要引用："needs_citation" 填 false，并在 "reason_if_not" 里用一句中文说明原因。\
以下情况不需要引用：\
作者自己的创新点或本文贡献的表述、纯逻辑推导、过渡句与承上启下的句子、对本文结构的说明。
- 拿不准时填 true，让人来决定；不要把可引用的句子漏掉。

# 检索关键词
- "keyword_regex"（"needs_citation" 为 true 时必填，false 时填空串）：\
用于在文献笔记里检索的关键词，用 | 分隔。\
同一概念要同时给英文与中文写法，并给出常见的同义说法与缩写，\
例如 "two-dimensional|2D|二维"、"proton conduction|Grotthuss|质子传导"。
- 每一项都是一个普通的词或短语，不要写任何正则语法（不要用 .* \\s [] () ^ $ 等符号）。
- 给 4 到 12 项，每项 1 到 4 个词，不要写整句。\
包含最核心的概念、材料体系或方法名，不要放过于宽泛的词\
（如 "study"、"catalyst" 单独一项）。
"""


def render_user(text: str, mode: Mode = "paragraph", part: tuple[int, int] | None = None) -> str:
    """user 消息。`part=(i, n)` 表示这是长文的第 i 块（共 n 块）。

    sentence 模式把整段文字当作一条论点：调用方只取它的关键词，所以要告诉模型不要拆。
    """
    if mode == "sentence":
        head = (
            "下面是一句话。把它整体当作一条论点，不要拆分："
            '"claims" 里只给一条，"text" 原样照抄这句话，并给出检索关键词。\n\n'
        )
    elif part is not None and part[1] > 1:
        head = (
            f"下面是一篇较长文字的第 {part[0]} 块（共 {part[1]} 块）。"
            "只处理这一块里的内容，按上述规则拆分论点。\n\n"
        )
    else:
        head = "下面是一段正文，请按上述规则拆分论点。\n\n"
    return head + text


# ---- 返回模型 ----


def _to_bool(v: Any) -> Any:
    if isinstance(v, str):
        s = v.strip().casefold()
        if s in _TRUE_WORDS:
            return True
        if s in _FALSE_WORDS:
            return False
    if isinstance(v, int) and not isinstance(v, bool) and v in (0, 1):
        return bool(v)
    return v


def _join_regex(v: Any) -> Any:
    """关键词给成列表（或其中夹着 None）时，用 | 拼回字符串。"""
    if v is None:
        return ""
    if isinstance(v, list | tuple):
        return "|".join(str(x).strip() for x in v if x is not None and str(x).strip())
    return v


class ClaimOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: str
    needs_citation: bool = True
    reason_if_not: str | None = None
    keyword_regex: str = ""

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        if isinstance(data, str):  # 纯字符串论点：补成对象；没有关键词由语义校验拒绝
            return {"text": data}
        if not isinstance(data, dict):
            return data
        out: dict[str, Any] = dict(data)
        if "needs_citation" in out:
            out["needs_citation"] = _to_bool(out["needs_citation"])
        out["keyword_regex"] = _join_regex(out.get("keyword_regex", out.get("keywords")))
        reason = out.get("reason_if_not")
        if isinstance(reason, str):
            out["reason_if_not"] = reason.strip() or None
        if isinstance(out.get("text"), str):
            out["text"] = out["text"].strip()
        return out

    @model_validator(mode="after")
    def _semantic(self) -> ClaimOut:
        # 语义校验严格：空论点、需引用却没有关键词，都没法往下走，进修正轮
        if not self.text:
            raise ValueError("claims 里的 text 不能为空")
        if self.needs_citation and not re.search(r"\w", self.keyword_regex):
            raise ValueError(
                f"needs_citation 为 true 的论点必须给出非空的 keyword_regex：{self.text[:40]!r}"
            )
        if not self.needs_citation and not self.reason_if_not:
            raise ValueError(
                f"needs_citation 为 false 的论点必须在 reason_if_not 里说明原因：{self.text[:40]!r}"
            )
        return self


class SegmentResult(BaseModel):
    """P07 返回模型：`{"claims": [...]}`。"""

    model_config = ConfigDict(extra="ignore")

    claims: list[ClaimOut] = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def _wrap(cls, data: Any) -> Any:
        if isinstance(data, list):  # 模型直接给数组
            return {"claims": data}
        if isinstance(data, dict) and "claims" not in data and isinstance(data.get("text"), str):
            return {"claims": [data]}  # 只给了单条论点对象
        return data


# 服务层把 keyword_regex 切成字面短语：不把它当正则执行（不校验、不编译，规避非法与病态正则）
_ESCAPE_CLASS_RE = re.compile(r"\\[sSdDwWbBnrt]")
_META_RE = re.compile(r"[\\^$.*+?()\[\]{}]")
MAX_PHRASES = 20
MAX_PHRASE_LEN = 80


def regex_to_phrases(keyword_regex: str) -> list[str]:
    """`a|b c|d.*e` → ["a", "b c", "d e"]：按 | 切开，元字符换成空格，去空、去重、限量限长。"""
    seen: set[str] = set()
    out: list[str] = []
    for part in keyword_regex.split("|"):
        t = _META_RE.sub(" ", _ESCAPE_CLASS_RE.sub(" ", part))
        t = re.sub(r"\s+", " ", t).strip()
        if not t or not re.search(r"\w", t) or len(t) > MAX_PHRASE_LEN:
            continue
        if t.casefold() in seen:
            continue
        seen.add(t.casefold())
        out.append(t)
        if len(out) >= MAX_PHRASES:
            break
    return out
