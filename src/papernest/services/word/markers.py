"""正文引用标记的判定（规格 10f 第 3.2、3.3 节），纯函数。

输入是端口读出来的上标片段或段落文字，输出是"哪些算引用标记、哪些可疑"。
不碰 COM，也不依赖端口的数据类（端口增补在第 2 段，那边把 `MarkSpan` 转成这里的 `Span`）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal

Form = Literal["superscript", "bracket"]

MAX_RANGE_SPAN = 50  # 区间跨度超过它大概率不是引用（如 [1-300]）
CONTEXT_CHARS = 15  # 预览里前后文各取多少可见字符

# 单位表（规格 3.2）；乘除组合（mg cm、A cm）靠"末词在表里"覆盖
UNITS = frozenset(
    {"m", "cm", "mm", "nm", "μm", "µm", "km", "s", "g", "mg", "kg", "L", "mL", "mol"}
    | {"A", "V", "W", "J", "K", "Pa"}
)

# 候选：数字用逗号/分号分隔，或用连字符/en dash/em dash 连成区间；re.ASCII 让 \d 只认 0-9
_CANDIDATE_RE = re.compile(r"^\d{1,3}(?:\s*[,，;]\s*\d{1,3}|\s*[-–—]\s*\d{1,3})*$", re.ASCII)
_LIST_SEP_RE = re.compile(r"\s*[,，;]\s*")
_PART_RE = re.compile(r"(\d{1,3})(?:\s*[-–—]\s*(\d{1,3}))?", re.ASCII)
# 方括号形式与旧文档升级同一条正则（规格 10 第 8 节）
_BRACKET_RE = re.compile(r"\[(\d+(?:\s*[,，;]\s*\d+|\s*[-–—]\s*\d+)*)\]", re.ASCII)
_TRAILING_LETTERS_RE = re.compile(r"([A-Za-zμµ]+)$")


@dataclass(frozen=True)
class Span:
    """一个连续的上标片段。字段含义同端口的 `MarkSpan`（规格 10f 第 2.2 节）。"""

    para_index: int
    occurrence: int
    text: str
    before: str = ""
    after: str = ""


@dataclass(frozen=True)
class Marker:
    form: Form
    para_index: int
    occurrence: int  # 该文字在段内按出现顺序的序号（0 起），供 Find 定位
    text: str  # 标记原文（上标片段文字，或带方括号的整个标记）
    numbers: tuple[int, ...]  # 展开后的编号，升序去重
    before: str = ""
    after: str = ""
    suspicious: bool = False
    reasons: tuple[str, ...] = ()  # unit / after_digit / after_paren / jump
    parts: tuple[Span, ...] = ()  # 上标形式：合并前的片段（通常只有一个）
    note: str = ""

    @property
    def checked(self) -> bool:
        """预览里默认是否勾选：可疑的不勾。"""
        return not self.suspicious


# ---- 编号展开 ----


def expand_numbers(text: str, n_refs: int | None = None) -> tuple[int, ...] | None:
    """`2,5–7` → (2, 5, 6, 7)；不是引用写法、区间倒序、跨度过大、或编号越界返回 None。

    n_refs 给定时要求全部编号在 1..n_refs 内。
    """
    body = text.strip()
    if not _CANDIDATE_RE.match(body):
        return None
    found: set[int] = set()
    for part in _LIST_SEP_RE.split(body):
        m = _PART_RE.fullmatch(part)
        if m is None:
            return None  # "1-3-5" 这类连环区间
        lo = int(m.group(1))
        hi = int(m.group(2)) if m.group(2) else lo
        if hi < lo or hi - lo > MAX_RANGE_SPAN:
            return None
        found.update(range(lo, hi + 1))
    nums = tuple(sorted(found))
    if not nums or nums[0] < 1:
        return None
    if n_refs is not None and nums[-1] > n_refs:
        return None
    return nums


# ---- 可疑判断 ----


def _context_reasons(before: str) -> list[str]:
    """上标片段紧跟在单位、数字或右括号后：更像化学式或单位指数而不是引用。"""
    if not before:
        return []
    last = before[-1]
    if last.isdigit():
        return ["after_digit"]
    if last in ")）]】":
        return ["after_paren"]
    if last.isalpha():
        m = _TRAILING_LETTERS_RE.search(before)
        if m and m.group(1) in UNITS:
            return ["unit"]
    return []


def _flag_jumps(markers: list[Marker]) -> list[Marker]:
    """编号首次出现须递增引入：某编号 k 首次出现时此前最大编号 < k-1 即跳号。

    所有候选都参与追踪（单位类的假标记最多让漏报，不会让后面连环误报）。
    """
    seen: set[int] = set()
    top = 0
    out: list[Marker] = []
    for mk in markers:
        jump = False
        for k in mk.numbers:
            if k not in seen:
                if top < k - 1:
                    jump = True
                seen.add(k)
                top = max(top, k)
        if jump:
            mk = _with_reason(mk, "jump")
        out.append(mk)
    return out


def _with_reason(mk: Marker, reason: str) -> Marker:
    if reason in mk.reasons:
        return mk
    return Marker(
        mk.form,
        mk.para_index,
        mk.occurrence,
        mk.text,
        mk.numbers,
        mk.before,
        mk.after,
        True,
        (*mk.reasons, reason),
        mk.parts,
        mk.note,
    )


# ---- 上标形式 ----


def _glued(a: Span, b: Span) -> bool:
    """b 紧贴在 a 之后（中间没有任何字符）：a 的后文以 b 开头、b 的前文以 a 结尾。"""
    if a.para_index != b.para_index or not a.text or not b.text:
        return False
    return a.after.startswith(b.text) and b.before.endswith(a.text)


def merge_glued(spans: Sequence[Span]) -> list[tuple[Span, ...]]:
    """相邻且紧贴的片段并成一组（格式断开的两个上标）。"""
    groups: list[list[Span]] = []
    for sp in spans:
        if groups and _glued(groups[-1][-1], sp):
            groups[-1].append(sp)
        else:
            groups.append([sp])
    return [tuple(g) for g in groups]


def build_superscript_markers(spans: Sequence[Span], n_refs: int) -> tuple[list[Marker], list[str]]:
    """上标片段 → 标记（文档顺序）与提示。

    不是引用写法或编号越界的片段（`+`、`-2`、`®`、`2+`、编号 > N）直接丢掉，不进标记表。
    """
    markers: list[Marker] = []
    notes: list[str] = []
    for group in merge_glued(spans):
        text = "".join(sp.text for sp in group)
        nums = expand_numbers(text, n_refs)
        if nums is None:
            continue
        first, last = group[0], group[-1]
        note = ""
        if len(group) > 1:
            note = (
                f"第 {first.para_index + 1} 段的「{text}」由格式断开的 {len(group)} 个上标片段合并"
            )
            notes.append(note)
        reasons = _context_reasons(first.before)
        markers.append(
            Marker(
                "superscript",
                first.para_index,
                first.occurrence,
                text,
                nums,
                first.before,
                last.after,
                bool(reasons),
                tuple(reasons),
                group,
                note,
            )
        )
    return _flag_jumps(markers), notes


# ---- 方括号形式 ----


def build_bracket_markers(paragraphs: Iterable[tuple[int, str]], n_refs: int) -> list[Marker]:
    """段落文字里的 `[n]`、`[n,m]`、`[n–m]`。paragraphs 为 (段落序号, 文字)，文档顺序。"""
    markers: list[Marker] = []
    for idx, text in paragraphs:
        counts: dict[str, int] = {}
        for m in _BRACKET_RE.finditer(text):
            raw = m.group(0)
            occ = counts.get(raw, 0)
            counts[raw] = occ + 1
            nums = expand_numbers(m.group(1), n_refs)
            if nums is None:
                continue
            markers.append(
                Marker(
                    "bracket",
                    idx,
                    occ,
                    raw,
                    nums,
                    text[max(0, m.start() - CONTEXT_CHARS) : m.start()],
                    text[m.end() : m.end() + CONTEXT_CHARS],
                )
            )
    return _flag_jumps(markers)


# ---- 取舍与编号核对 ----


@dataclass(frozen=True)
class FormChoice:
    form: Form
    markers: list[Marker]
    leftover: list[Marker] = field(default_factory=list)  # 另一种形式的候选：列为"未处理"，不改


def choose_form(superscript: list[Marker], bracket: list[Marker]) -> FormChoice:
    """两种形式都有候选时取多的一种（平手取上标）；另一种列为未处理。"""
    if len(bracket) > len(superscript):
        return FormChoice("bracket", bracket, superscript)
    return FormChoice("superscript", superscript, bracket)


def numbering_changes(markers: Iterable[Marker]) -> list[tuple[int, int]]:
    """按勾选的标记、文档顺序模拟"首次出现排号"，返回编号会变的 (原编号, 新编号)。

    markers 传入已勾选的、文档顺序的标记；没被引用的条目不在结果里。
    """
    new_of: dict[int, int] = {}
    for mk in markers:
        for k in mk.numbers:
            if k not in new_of:
                new_of[k] = len(new_of) + 1
    return sorted((old, new) for old, new in new_of.items() if old != new)
