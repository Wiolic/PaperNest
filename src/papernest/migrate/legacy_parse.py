"""旧笔记的容错解析（规格 03 第 3 节）。

旧 frontmatter 不是合法 YAML（值不加引号，标题里常有 `: `），不能整体交给 yaml 解析，
所以逐行取键值。本模块只做"读"，不做字段映射；不对旧库写任何东西。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import yaml

# 值为列表的旧字段
LIST_KEYS = frozenset({"tags", "keywords", "authors_full", "表征方法", "related", "si_files"})
# 旧笔记允许出现的全部键；其余键由分析阶段判为阻断（不允许静默丢数据）
KNOWN_KEYS = LIST_KEYS | frozenset(
    {
        "citekey",
        "title",
        "authors",
        "year",
        "journal",
        "doi",
        "类型",
        "方法关键词",
        "体系",
        "status",
        "rating",
        "added",
    }
)

# 只在第一个冒号处切分；值用 [ \t]* 而不是 \s*，空值字段才不会吞到下一行
_KV_RE = re.compile(r"^([^:\s][^:]*?):[ \t]*(.*)$")

FieldValue = str | list[str]


class LegacyParseError(ValueError):
    """旧笔记结构上无法解析（缺 frontmatter 或没有结束的 ---）。"""


@dataclass(frozen=True)
class LegacyNote:
    fields: dict[str, FieldValue]
    body: str
    # 走了"引号感知逗号切分"回退路径的列表键（报告里的"需人工看一眼"）
    list_fallback_keys: tuple[str, ...] = ()
    unknown_keys: tuple[str, ...] = ()
    duplicate_keys: tuple[str, ...] = ()
    # frontmatter 里既不是空行也不是 `键: 值` 的行；有则分析阶段判阻断
    unparsed_lines: tuple[str, ...] = field(default_factory=tuple)

    def scalar(self, key: str) -> str:
        v = self.fields.get(key, "")
        if isinstance(v, list):
            raise TypeError(f"{key} 是列表字段")
        return v

    def items(self, key: str) -> list[str]:
        v = self.fields.get(key, [])
        if not isinstance(v, list):
            raise TypeError(f"{key} 是标量字段")
        return v


def normalize_newlines(text: str) -> str:
    return text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")


def unquote(value: str) -> str:
    """去首尾空格；被成对的单/双引号包住则去引号（只去一层）。"""
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def split_quoted_commas(inner: str) -> list[str]:
    """按逗号切分，引号内的逗号不切。

    引号只在项的开头才算开引号（`Fermi's level` 里的撇号不是引号）；
    开了引号但找不到"后面紧跟逗号或结尾"的闭引号时，按无引号项处理。
    项首尾的空格去掉，空项保留（由映射阶段决定丢弃）。
    """
    items: list[str] = []
    i, n = 0, len(inner)
    while i <= n:
        while i < n and inner[i] in " \t":
            i += 1
        if i < n and inner[i] in "\"'":
            q = inner[i]
            j = i + 1
            closed = -1
            while j < n:
                if inner[j] == q:
                    k = j + 1
                    while k < n and inner[k] in " \t":
                        k += 1
                    if k == n or inner[k] == ",":
                        closed = j
                        break
                j += 1
            if closed != -1:
                items.append(inner[i + 1 : closed])
                k = closed + 1
                while k < n and inner[k] in " \t":
                    k += 1
                i = k + 1  # 越过逗号；到结尾时 i > n，循环结束
                continue
        j = inner.find(",", i)
        if j == -1:
            items.append(inner[i:].strip())
            break
        items.append(inner[i:j].strip())
        i = j + 1
    return items


def parse_list_value(raw: str) -> tuple[list[str], bool]:
    """返回 (项列表, 是否走了回退路径)。

    `[...]` 先试 yaml.safe_load，且只在结果全是字符串时采用——yaml 会把 `yes`、`010`、`1.0`
    之类转成别的类型，那样就悄悄改了数据，宁可回退去保留原文。无括号的非空值也走回退。
    """
    v = raw.strip()
    if not v:
        return [], False
    if v.startswith("[") and v.endswith("]"):
        try:
            data = yaml.safe_load(v)
        except yaml.YAMLError:
            data = None
        if isinstance(data, list) and all(isinstance(x, str) for x in data):
            return [x.strip() for x in data], False
        return split_quoted_commas(v[1:-1]), True
    return split_quoted_commas(v), True


def clean_list(items: list[str]) -> list[str]:
    """去首尾空格、去空项、保序去重（规格 03 第 4 节对列表字段的通用处理）。"""
    out: list[str] = []
    for x in items:
        x = x.strip()
        if x and x not in out:
            out.append(x)
    return out


def split_frontmatter(text: str) -> tuple[list[str], str]:
    """文本须已换行归一化。返回 (frontmatter 行, 正文)；正文是结束 `---` 之后的原样内容。"""
    lines = text.split("\n")
    start = next((i for i, ln in enumerate(lines) if ln.strip()), None)
    if start is None or lines[start].rstrip() != "---":
        raise LegacyParseError("笔记缺少 frontmatter（首个非空行应为 ---）")
    for i in range(start + 1, len(lines)):
        if lines[i].rstrip() == "---":
            return lines[start + 1 : i], "\n".join(lines[i + 1 :])
    raise LegacyParseError("frontmatter 没有结束的 ---")


def parse_legacy_note(text: str) -> LegacyNote:
    fm_lines, body = split_frontmatter(normalize_newlines(text))
    fields: dict[str, FieldValue] = {}
    fallback: list[str] = []
    unknown: list[str] = []
    dups: list[str] = []
    unparsed: list[str] = []
    for line in fm_lines:
        if not line.strip():
            continue
        m = _KV_RE.match(line)
        if m is None:
            unparsed.append(line)
            continue
        key, raw = m.group(1).strip(), m.group(2)
        if key in fields:
            dups.append(key)
        if key not in KNOWN_KEYS and key not in unknown:
            unknown.append(key)
        if key in LIST_KEYS:
            items, used_fallback = parse_list_value(raw)
            fields[key] = items
            if used_fallback and key not in fallback:
                fallback.append(key)
        else:
            fields[key] = unquote(raw)
    return LegacyNote(
        fields=fields,
        body=body,
        list_fallback_keys=tuple(fallback),
        unknown_keys=tuple(unknown),
        duplicate_keys=tuple(dict.fromkeys(dups)),
        unparsed_lines=tuple(unparsed),
    )
