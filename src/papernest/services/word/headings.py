"""段落是否标题、是否"参考文献标题段"的判断（规格 10 第 6.2 节），纯函数。

自动建议取正文与旧文档升级找旧参考文献小节共用；按整段比较，不用正则跨段匹配（R11）。
"""

from __future__ import annotations

import re

from papernest.services.word.port import OBJECT_MARK

_REF_HEADINGS = frozenset({"references", "reference", "bibliography", "参考文献"})


def _squash(text: str) -> str:
    return "".join(text.replace(OBJECT_MARK, "").split()).casefold()


def is_references_heading(text: str, heading_cfg: str = "References") -> bool:
    """段落文字去空白后（不区分大小写）为 References / Reference / Bibliography / 参考文献，
    或等于 `[word] bibliography_heading`（heading_cfg）。"""
    t = _squash(text)
    if not t:
        return False
    h = _squash(heading_cfg)
    return t in _REF_HEADINGS or (bool(h) and t == h)


_LOOSE_HEADINGS = frozenset(
    {
        "references",
        "reference",
        "referencesandnotes",
        "notesandreferences",
        "bibliography",
        "literaturecited",
        "参考文献",
    }
)


def is_references_heading_loose(text: str, heading_cfg: str = "References") -> bool:
    """接管用的宽松判断（规格 10f 第 2.1 节）：不要求标题样式，容许末尾冒号与"参 考 文 献"。

    只在接管时用；10 的既有调用点仍用 `is_references_heading`。
    """
    t = _squash(text).rstrip(":：")
    if not t:
        return False
    h = _squash(heading_cfg)
    return t in _LOOSE_HEADINGS or (bool(h) and t == h)


def heading_level(style_name: str) -> int | None:
    """标题样式段返回级别（Title/无数字取 1）；不是标题样式返回 None。

    样式名以"标题"或 Heading 开头，或为 Title（不区分大小写）。
    """
    name = style_name.strip()
    low = name.casefold()
    if low == "title" or low.startswith("heading") or name.startswith("标题"):
        m = re.search(r"(\d+)\s*$", name)
        return int(m.group(1)) if m else 1
    return None


def is_heading_style(style_name: str) -> bool:
    return heading_level(style_name) is not None


def is_heading1_style(style_name: str) -> bool:
    """ "标题 1" / Heading 1（旧参考文献小节到它为止）。"""
    return "".join(style_name.split()).casefold() in {"标题1", "heading1"}
