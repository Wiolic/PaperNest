"""综述里的 `[[citekey]]` 提取：行内代码与围栏代码块里的 `[[…]]` 不算引用。"""

from __future__ import annotations

import re

_FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})")
# 反引号个数相同的一对（含多反引号）；两侧不能再紧挨反引号
_INLINE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.DOTALL)


def _blank(s: str) -> str:
    return "".join(c if c == "\n" else " " for c in s)


def mask_code(text: str) -> str:
    """把围栏代码块与行内代码换成等长空白（换行保留），其余原样；字符偏移不变。"""
    out: list[str] = []
    fence: str | None = None  # 当前围栏的字符与最小长度，如 "```"
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        if fence is None:
            m = _FENCE_OPEN.match(body)
            if m:
                fence = m.group(1)
                out.append(_blank(line))
            else:
                out.append(line)
        else:
            out.append(_blank(line))
            stripped = body.strip()
            if stripped and set(stripped) == {fence[0]} and len(stripped) >= len(fence):
                fence = None
    joined = "".join(out)
    return _INLINE.sub(lambda m: _blank(m.group(0)), joined)


def finditer_outside_code(pattern: re.Pattern[str], text: str) -> list[re.Match[str]]:
    """在遮掉代码后的文本上匹配；返回的 Match 的位置对应原文（可用原文切片）。"""
    return list(pattern.finditer(mask_code(text)))
