"""作者姓名的格式转换（纯函数）。"""

from __future__ import annotations

# 姓前的小写助词；"Ben Yehuda" 这类首字母大写的复姓无法判断，不处理。
_PARTICLES = frozenset(
    {"van", "von", "der", "den", "de", "del", "della", "di", "da", "du", "la", "le"}
    | {"dos", "das", "ten", "ter", "bin", "al"}
)
_SUFFIXES = frozenset({"jr.", "jr", "sr.", "sr", "ii", "iii", "iv"})


def ris_author(name: str) -> str:
    """把"名 姓"显示串转成 RIS 的 `姓, 名`。

    为什么用启发式：库里只存显示串，没有结构化姓名；EndNote 实测把
    `AU  - Junhua Wang` 导成姓 "Junhua"。取最后一词为姓，向前并入小写助词，
    结尾的 Jr./III 等放到最后；已含逗号或只有单词时原样返回。
    """
    name = name.strip()
    if "," in name:
        return name
    tokens = name.split()
    suffix = ""
    if len(tokens) >= 2 and tokens[-1].lower() in _SUFFIXES:
        suffix = tokens.pop()
    if len(tokens) < 2:
        return name
    start = len(tokens) - 1
    while start > 1 and tokens[start - 1] in _PARTICLES:
        start -= 1
    family = " ".join(tokens[start:])
    given = " ".join(tokens[:start])
    return f"{family}, {given}, {suffix}" if suffix else f"{family}, {given}"
