"""P08：基于文献摘要（digest）起草主题综述的结构化初稿（规格 07 第 3 节，LEGACY_MAP P08）。

不依赖库内任何模块（仅标准库与 pydantic）；digest 以纯数据 `DigestPaper` 传入。
形态同 `performance_extract`：`PROMPT_VERSION`、`render_system`、`render_user`、返回模型。

审读提示：system 文字里每条约束的"为什么"写在注释里，不进提示词；
改提示词文字必须递增 `PROMPT_VERSION`。
与旧版（返回 Markdown）的区别：新版返回结构化 JSON，引用写在 `citekeys` 字段里，
服务层才能机器校验每个 citekey 都在 digest 里；Markdown 由服务层渲染。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field, create_model, field_validator, model_validator

PROMPT_VERSION = "topic_draft/1"

# 旧系统固定的节名；服务层渲染 Markdown 时也用它，所以放在这里作为单一出处
TRENDS_HEADING = "方法-性能关联的整体趋势"
INSUFFICIENT = "资料不足"

EMPTY_SECTION = "（该节为空）"


class DigestPaper(BaseModel):
    """digest 里的一篇文献（纯数据）。小节为空时给空串。"""

    citekey: str
    title: str
    year: int | None = None
    journal: str | None = None
    system: str = ""
    method_points: str = ""
    key_results: str = ""


def render_system() -> str:
    """system 提示词。不含任何库内数据；digest 在 user 消息里。"""
    # 每条约束为什么要有：
    # - "归 3–6 类"：太少没有结构，太多又退回成逐篇罗列；资料很少时允许更少，故写"通常"。
    # - "只用 digest 内容、不足写资料不足"：综述的价值在可信；模型自己的背景知识没有出处，
    #   一旦混进去就无法核对（R33：初稿禁止编造摘要之外的内容）。
    # - "citekey 原样照抄、每条要点至少一个"：服务层逐个校验引用，没有出处的要点没法审。
    # - 单独一节"方法-性能关联的整体趋势"：这是课题最关心的横向结论，旧系统固定有这一节。
    # - gaps 三类：R33 流程里"观点分歧/未来方向/数据缺口"这类需要判断的内容留给人补，
    #   模型只负责指出资料里能看出的缺口，不替人下结论。
    # - 疑似重复提示：同一工作的两个版本不能被当成两篇独立证据来"印证"同一结论。
    return f"""你是电化学与材料领域的文献综述助手。用户会给你一个主题下若干篇已精读文献的\
结构化摘要（digest），请基于这些摘要起草一份中文综述初稿。

# 输出格式
只输出一个 JSON 对象，不要任何解释，不要 Markdown 代码围栏。形如：
{{"groups": [{{"heading": "分类名", "summary": "一段思路小结", \
"points": [{{"text": "一条要点", "citekeys": ["citekey1", "citekey2"]}}]}}],
 "trends": {{"summary": "一段小结", "points": [{{"text": "...", "citekeys": ["..."]}}]}},
 "gaps": ["..."]}}

# 内容要求
1. "groups"：把文献按研究思路或方法归成 3 到 6 类（文献很少时可以更少，但不要为凑数硬拆）。\
每类给 "heading"（简短的类名）、"summary"（一段思路小结）和 "points"（要点列表）。
2. "trends"：写一节"{TRENDS_HEADING}"，概括方法、结构或体系与性能（活性、稳定性、选择性等）\
之间的整体关联趋势，同样是一段 "summary" 加若干 "points"。
3. "gaps"：字符串列表，列出你能从这批摘要里看出的三类问题：资料不足的地方、\
不同文献之间观点或数据相互分歧的地方、数据缺口（缺少对照、缺少关键条件、缺少长期稳定性等）。没有就给空列表。

# 引用规则
- 每一条 "points" 都必须带 "citekeys"：该要点依据的文献，至少一个。\
citekey 必须从 digest 里原样照抄，不得编造、改写、缩写或补全；digest 里没有的不能引用。
- 不要在 "text" 里自己写 [[ ]] 或 citekey，引用只放在 "citekeys" 字段里。
- 一条要点引用多篇时，只放这条要点确实都支持的文献。

# 严禁编造
- 只能使用 digest 里给出的内容。digest 没有写到的数据、结论、机理，不要用你自己的知识补充。
- 某一方面的信息不够，就直接写"{INSUFFICIENT}"，并在 "gaps" 里说明缺什么。宁可少写也不要猜。
- 摘要里某一节为"{EMPTY_SECTION}"，表示该篇没有这部分内容，不要据此推测。
- digest 末尾若列出"疑似重复"的文献对，它们可能是同一工作的不同版本，\
不要把它们当作两篇独立证据来互相印证。
- 不要给出 digest 没有支持的价值判断（如"最好的""首个"）。
"""


def render_user(
    name: str, papers: list[DigestPaper], duplicates: list[tuple[str, str, float]]
) -> str:
    """user 消息：主题名、每篇文献的摘要、疑似重复提示。

    空节统一写 `EMPTY_SECTION`，不留空白，避免模型把相邻内容误读为该节内容。
    """
    parts: list[str] = [f"主题：{name}", f"共 {len(papers)} 篇文献。", ""]
    for p in papers:
        year = str(p.year) if p.year is not None else "年份未知"
        journal = p.journal or "期刊未知"
        parts.append(f"===== {p.citekey} =====")
        parts.append(f"标题：{p.title}")
        parts.append(f"年份与期刊：{year}，{journal}")
        parts.append(f"体系：{p.system or EMPTY_SECTION}")
        parts.append("方法要点：")
        parts.append(p.method_points.strip() or EMPTY_SECTION)
        parts.append("关键图表与数据：")
        parts.append(p.key_results.strip() or EMPTY_SECTION)
        parts.append("")
    if duplicates:
        parts.append("===== 疑似重复（标题高度相似，可能是同一工作的不同版本）=====")
        for a, b, score in duplicates:
            parts.append(f"{a} 与 {b}（相似度 {score:.2f}）")
        parts.append("")
    parts.append("请按要求只输出 JSON 对象。")
    return "\n".join(parts)


# ---- 返回模型 ----

_WIKILINK_RE = re.compile(r"^\s*\[\[(.*?)\]\]\s*$")
_SPLIT_RE = re.compile(r"[,;，；\s]+")


def _as_citekeys(v: Any) -> Any:
    """宽容形态：字符串（逗号/空白分隔）转列表；去掉 `[[ ]]` 包装与首尾空白；去重保序。"""
    if v is None:
        return []
    if isinstance(v, str):
        v = [t for t in _SPLIT_RE.split(v) if t]
    if not isinstance(v, list):
        return v
    out: list[Any] = []
    for item in v:
        if isinstance(item, str):
            m = _WIKILINK_RE.match(item)
            item = (m.group(1) if m else item).strip()
            if not item:
                continue
        if item not in out:
            out.append(item)
    return out


class Point(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: str
    citekeys: list[str]

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if "text" not in out:  # 常见偏差：用 point / content 代替 text
            for alt in ("point", "content", "statement"):
                if isinstance(out.get(alt), str):
                    out["text"] = out[alt]
                    break
        for alt in ("citations", "refs", "sources"):  # 常见偏差：别名
            if "citekeys" not in out and alt in out:
                out["citekeys"] = out[alt]
        out["citekeys"] = _as_citekeys(out.get("citekeys"))
        if isinstance(out.get("text"), str):
            out["text"] = out["text"].strip()
        return out

    @field_validator("text")
    @classmethod
    def _text_nonempty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("要点 text 不能为空")
        return v


def _points(v: Any) -> Any:
    """宽容形态：None 当空列表；单个对象包成列表。"""
    if v is None:
        return []
    if isinstance(v, dict):
        return [v]
    return v


class Group(BaseModel):
    model_config = ConfigDict(extra="ignore")
    heading: str
    summary: str = ""
    points: list[Point] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if "heading" not in out:
            for alt in ("title", "name", "category"):
                if isinstance(out.get(alt), str):
                    out["heading"] = out[alt]
                    break
        out["points"] = _points(out.get("points"))
        if out.get("summary") is None:
            out["summary"] = ""
        return out

    @field_validator("heading")
    @classmethod
    def _heading_nonempty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("分类 heading 不能为空")
        return v.strip()


class Trends(BaseModel):
    model_config = ConfigDict(extra="ignore")
    summary: str = ""
    points: list[Point] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        if isinstance(data, str):  # 只给了一段话
            return {"summary": data, "points": []}
        if not isinstance(data, dict):
            return data
        out = dict(data)
        out["points"] = _points(out.get("points"))
        if out.get("summary") is None:
            out["summary"] = ""
        return out


class TopicDraft(BaseModel):
    """P08 返回模型。

    引用的合法集合有两种给法：`model_validate(..., context={"citekeys": [...]})`，
    或 `schema_for(citekeys)` 得到固定集合的子类（`complete_json` 的修正重试里无法传 context）。
    都没给时只检查"每条要点至少一个 citekey"。
    """

    model_config = ConfigDict(extra="ignore")
    allowed_citekeys: ClassVar[frozenset[str] | None] = None

    groups: list[Group]
    trends: Trends = Field(default_factory=Trends)
    gaps: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        gaps = out.get("gaps")
        if gaps is None:
            out["gaps"] = []
        elif isinstance(gaps, str):
            out["gaps"] = [gaps] if gaps.strip() else []
        elif isinstance(gaps, list):
            out["gaps"] = [g.strip() if isinstance(g, str) else g for g in gaps]
            out["gaps"] = [g for g in out["gaps"] if g != ""]
        if out.get("trends") is None:
            out["trends"] = {}
        return out

    @model_validator(mode="after")
    def _semantic(self, info: Any) -> TopicDraft:
        ctx_keys = info.context.get("citekeys") if info.context else None
        allowed = frozenset(ctx_keys) if ctx_keys is not None else type(self).allowed_citekeys
        if not self.groups:
            raise ValueError("groups 不能为空")
        problems: list[str] = []
        sections: list[tuple[str, list[Point]]] = [(g.heading, g.points) for g in self.groups]
        sections.append((TRENDS_HEADING, self.trends.points))
        for where, points in sections:
            for i, p in enumerate(points, start=1):
                if not p.citekeys:
                    problems.append(f"「{where}」第 {i} 条要点没有引用（citekeys 不得为空）")
                    continue
                if allowed is not None:
                    bad = [c for c in p.citekeys if c not in allowed]
                    if bad:
                        problems.append(
                            f"「{where}」第 {i} 条要点引用了 digest 里没有的 citekey："
                            + ", ".join(bad)
                        )
        if problems:
            raise ValueError("；".join(problems))
        return self


def schema_for(citekeys: Iterable[str]) -> type[TopicDraft]:
    """带固定 citekey 集合的子类：`complete_json` 的校验与修正重试里无法传 context，用它代替。"""
    model = create_model("TopicDraftStrict", __base__=TopicDraft)
    model.allowed_citekeys = frozenset(citekeys)
    return model
