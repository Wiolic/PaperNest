"""笔记文件的读写（DATA_MODEL 第 3 节）。输出确定：同一份 Note 永远写出相同字节。"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import atomic_write
from papernest.core.models import (
    ABSTRACT_HEADING,
    RESEARCH_NOTE_HEADING,
    Note,
    Paper,
    Section,
    SectionCfg,
)

__all__ = [
    "ABSTRACT_HEADING",
    "RESEARCH_NOTE_HEADING",
    "abstract_text",
    "dump_note",
    "order_new_sections",
    "parse_note",
    "read_note",
    "research_note_text",
    "with_research_note",
    "write_note",
]

_RISKY_CHARS = set(':,#[]{}"')
_RISKY_FIRST = set("-?:,[]{}#&*!|>'\"%@`")
_ESCAPE_EXTRA = {"\x7f": "\\u007f", "\x85": "\\u0085", " ": "\\u2028", " ": "\\u2029"}


# 研究笔记：用户所有的保留小节（DATA_MODEL 3.1），LLM 流程一律不写
# 摘要：题录带来的原文摘要，只有题录入库写（10e 第 1.2 节）；标题常量在 core.models
def abstract_text(note: Note) -> str:
    """保留小节"摘要"的正文；没有返回空串。"""
    for s in note.sections:
        if s.id is None and s.heading == ABSTRACT_HEADING:
            return s.content
    return ""


def order_new_sections(sections: list[Section]) -> list[Section]:
    """新建笔记用：配置小节 → 其他未知小节 → 摘要 → 研究笔记（稳定排序，其余相对顺序不变）。

    已有笔记读写不调用它：位置不对不纠正。
    """

    def rank(s: Section) -> int:
        if s.id is None and s.heading == RESEARCH_NOTE_HEADING:
            return 3
        if s.id is None and s.heading == ABSTRACT_HEADING:
            return 2
        if s.id is None and s.heading != "":
            return 1
        return 0  # 配置小节与前置内容

    return sorted(sections, key=rank)


def research_note_text(note: Note) -> str:
    """研究笔记正文；没有该节返回空串。"""
    for s in note.sections:
        if s.id is None and s.heading == RESEARCH_NOTE_HEADING:
            return s.content
    return ""


def with_research_note(note: Note, text: str) -> Note:
    """整节替换研究笔记并放到正文最后；空白文本删除该节。其余小节原样不动。"""
    rest = [s for s in note.sections if not (s.id is None and s.heading == RESEARCH_NOTE_HEADING)]
    if text.strip():
        rest.append(Section(id=None, heading=RESEARCH_NOTE_HEADING, content=text))
    return note.model_copy(update={"sections": rest})


# 可选键：为 null 时不写出（DATA_MODEL 3.2）
_OPTIONAL_KEYS = frozenset({"url", "accessed", "note_basis"})

_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def _err(message: str, **details: Any) -> PaperNestError:
    return PaperNestError(ErrorCode.NOTE_INVALID, message, details)


# ---- 解析 ----


def _split_frontmatter(text: str) -> tuple[str, str]:
    lines = text.split("\n")
    if not lines or lines[0].rstrip() != "---":
        raise _err("笔记缺少 frontmatter（首行应为 ---）")
    for i in range(1, len(lines)):
        if lines[i].rstrip() == "---":
            return "\n".join(lines[1:i]), "\n".join(lines[i + 1 :])
    raise _err("frontmatter 没有结束的 ---")


def _split_sections(body: str, sections_cfg: list[SectionCfg]) -> list[Section]:
    raw: list[tuple[str, list[str]]] = [("", [])]
    fence: tuple[str, int] | None = None  # (围栏字符, 开围栏长度)；未闭合则延续到文件末尾
    for line in body.split("\n"):
        m = _FENCE_RE.match(line)
        in_fence = fence is not None
        if fence is None:
            if m:
                fence = (m.group(1)[0], len(m.group(1)))
        elif (
            m
            and m.group(1)[0] == fence[0]
            and len(m.group(1)) >= fence[1]
            and not m.group(2).strip()
        ):
            fence = None
        if not in_fence and line.startswith("## ") and line[3:].strip():
            raw.append((line[3:].strip(), []))
        else:
            raw[-1][1].append(line)

    by_heading = {c.heading: c.id for c in sections_cfg}
    order = {c.id: i for i, c in enumerate(sections_cfg)}
    seen: set[str] = set()
    preamble: list[Section] = []
    known: list[Section] = []
    unknown: list[Section] = []
    for heading, lines in raw:
        content = "\n".join(lines)
        if heading == "":
            if content.strip():
                preamble.append(Section(id=None, heading="", content=content))
            continue
        sid = by_heading.get(heading)
        if sid is not None and sid not in seen:
            seen.add(sid)
            known.append(Section(id=sid, heading=heading, content=content))
        else:
            unknown.append(Section(id=None, heading=heading, content=content))
    known.sort(key=lambda s: order[s.id] if s.id is not None else 0)
    return preamble + known + unknown


def parse_note(text: str, sections_cfg: list[SectionCfg]) -> Note:
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    fm_text, body = _split_frontmatter(text)
    try:
        data = yaml.safe_load(fm_text)
    except yaml.YAMLError as e:
        raise _err(f"frontmatter 不是合法的 YAML：{e}") from e
    if not isinstance(data, dict):
        raise _err("frontmatter 必须是键值映射")
    try:
        paper = Paper.model_validate(data)
        return Note(paper=paper, sections=_split_sections(body, sections_cfg))
    except ValidationError as e:
        problems = [
            {"field": ".".join(str(x) for x in err["loc"]), "message": err["msg"]}
            for err in e.errors()
        ]
        summary = "; ".join(f"{p['field']}: {p['message']}" for p in problems)
        raise _err(f"笔记校验失败：{summary}", errors=problems) from e


# ---- 输出 ----


def _quote(s: str) -> str:
    out = json.dumps(s, ensure_ascii=False)
    for ch, esc in _ESCAPE_EXTRA.items():
        out = out.replace(ch, esc)
    return out


def _scalar(s: str, flow: bool) -> str:
    """能安全地写成无引号就不加引号，否则一律双引号；写出的值必须能原样读回。"""
    risky = (
        s == ""
        or s != s.strip()
        or any(c in _RISKY_CHARS for c in s)
        or s[0] in _RISKY_FIRST
        or any(ord(c) < 32 or ord(c) in (0x7F, 0x85, 0x2028, 0x2029, 0xFEFF) for c in s)
    )
    if not risky:
        try:
            probe = yaml.safe_load(f"[{s}]") if flow else yaml.safe_load(f"k: {s}")
            ok = probe == ([s] if flow else {"k": s})
        except yaml.YAMLError:
            ok = False
        if ok:
            return s
    return _quote(s)


def _value(v: Any) -> str:
    """返回 `key:` 之后的部分（含前导空格），null 时为空串。"""
    if v is None:
        return ""
    if isinstance(v, Enum):
        v = v.value
    if isinstance(v, datetime):
        return " " + v.isoformat(timespec="seconds")
    if isinstance(v, date):
        return " " + v.isoformat()
    if isinstance(v, bool):
        raise TypeError("frontmatter 不应出现布尔值")
    if isinstance(v, int):
        return f" {v}"
    if isinstance(v, str):
        return " " + _scalar(v, flow=False)
    if isinstance(v, list):
        return " [" + ", ".join(_scalar(str(x), flow=True) for x in v) + "]"
    raise TypeError(f"无法输出 frontmatter 值：{v!r}")


def dump_note(note: Note) -> str:
    lines = ["---"]
    for key in Paper.model_fields:
        if key in _OPTIONAL_KEYS and getattr(note.paper, key) is None:
            continue
        lines.append(f"{key}:{_value(getattr(note.paper, key))}")
    lines.append("---")
    out = "\n".join(lines) + "\n"
    body = note.body_markdown()
    if body:
        out += "\n" + body
    return out


# ---- 文件 ----


def read_note(path: Path, sections_cfg: list[SectionCfg]) -> Note:
    path = Path(path)
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise _err(f"笔记不是合法的 UTF-8：{path.name}", path=str(path)) from e
    try:
        note = parse_note(text, sections_cfg)
    except PaperNestError as e:
        e.details.setdefault("path", str(path))
        raise
    if note.paper.citekey != path.stem:
        raise _err(
            f"citekey 与文件名不符：{note.paper.citekey} ≠ {path.stem}",
            path=str(path),
            citekey=note.paper.citekey,
        )
    return note


def write_note(path: Path, note: Note) -> None:
    atomic_write(Path(path), dump_note(note))
