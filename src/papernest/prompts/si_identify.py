"""P04：从疑似 SI 文件的首页文字识别它所属的主论文标题（规格 05 第 5.2 节）。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from papernest.core.textsim import is_missing_title

# prompt 文字改动必须递增：它是抽取缓存键的一部分
PROMPT_VERSION = "si_identify/1"


def render_system() -> str:
    return """你是文献整理助手。用户会给你一个文件的首页文字（最多 3000 个字符），\
这个文件可能是某篇论文的补充材料（Supporting Information，简称 SI）。

请判断并只输出一个 JSON 对象，不要任何解释，不要 Markdown 代码围栏：
{"is_si": 布尔值, "candidate_title": 字符串, "confidence": "high" | "medium" | "low"}

- "is_si"：这份文字是不是某篇论文的补充材料（补充图表、补充方法、附加数据等）。
- "candidate_title"：它声明所属的那篇主论文的标题，照文中写法原样抄录。\
只根据给定的文字判断，不要用文字之外的知识猜测；如果文字里识别不到所属主论文的标题，\
就把它留成空字符串 ""，绝不要编造标题。\
注意不要把补充材料自己的标题（如 "Supporting Information"）当作主论文标题。
- "confidence"：对上面判断的把握程度，只能是 "high"、"medium"、"low" 之一。
"""


def render_user(first_page_text: str) -> str:
    return "以下是该文件的首页文字：\n\n" + first_page_text


class SiIdentification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_si: bool
    candidate_title: str = ""
    confidence: Literal["high", "medium", "low"] = "low"

    @field_validator("candidate_title", mode="before")
    @classmethod
    def _strip(cls, v: Any) -> Any:
        if v is None:
            return ""
        return v.strip() if isinstance(v, str) else v

    @field_validator("candidate_title", mode="after")
    @classmethod
    def _missing(cls, v: str) -> str:
        return "" if is_missing_title(v) else v
