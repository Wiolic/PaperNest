"""句子切分、论点定位与锚点（规格 10 第 6.3 节；纯模块，不碰端口）。

文字一律是端口给的段落文字：控件占位 U+FFFC 单字符，偏移都是这份字符串里的下标，
与 Word 的字符偏移无关（插入位置由端口按锚点文字自己找）。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from rapidfuzz import fuzz

from papernest.services.word.port import OBJECT_MARK

FUZZY_MIN = 85.0
ANCHOR_MIN = 60
ANCHOR_MAX = 200
NEIGHBOR_PARAS = 3  # apply 时先在原段前后各几段里找锚点

_END_ASCII = ".!?;"
_END_CJK = "。！？；"
_CLOSERS = "”’\"')]）】」』》"
# 句点前的词是这些时不算句末（小写比较；"et al" 另行处理）
_ABBREVS = frozenset(
    {
        "e.g", "i.e", "fig", "figs", "eq", "eqs", "ref", "refs", "vs", "cf",
        "dr", "mr", "mrs", "ms", "prof", "vol", "approx", "ca", "sec",
    }
)  # fmt: skip
_SINGLE_CAP_RE = re.compile(r"^[A-Z]$")


@dataclass(frozen=True)
class Sentence:
    start: int  # 句首（含）
    end: int  # 句末（不含）；含句末标点及其后紧邻的控件占位、收尾引号
    body_end: int  # 句末标点之前（不含标点；控件在标点之前时包含该占位）


def _is_abbrev_dot(text: str, dot: int) -> bool:
    """`text[dot]` 是句点，判断它是不是缩写或"单个大写字母加点"。"""
    j = dot
    while j > 0 and not text[j - 1].isspace():
        j -= 1
    token = text[j:dot].lstrip("([“\"'").lower()
    if token in _ABBREVS:
        return True
    if _SINGLE_CAP_RE.match(text[j:dot].lstrip("([“\"'")):
        return True
    if token == "al":  # et al.
        k = j
        while k > 0 and text[k - 1].isspace():
            k -= 1
        m = k
        while m > 0 and not text[m - 1].isspace():
            m -= 1
        return text[m:k].lower() == "et"
    return False


def _run_end(text: str, i: int) -> int:
    """从句末标点 i 起吞掉连续标点（`?!`、`...`）、收尾引号括号与紧随的控件占位。"""
    n = len(text)
    k = i
    while k < n and (text[k] in _END_ASCII or text[k] in _END_CJK):
        k += 1
    while k < n and (text[k] in _CLOSERS or text[k] == OBJECT_MARK):
        k += 1
    return k


def split_sentences(text: str) -> list[Sentence]:
    """按规格 6.3 第 3 条切句。

    句末：`. ! ? ;` 后接空白或段尾（中间允许收尾引号与控件占位）；`。！？；` 不要求后接空白
    （中文不写空格）。小数点、缩写、单个大写字母加点不算句末。
    """
    out: list[Sentence] = []
    n = len(text)
    start = 0
    i = 0
    while i < n:
        ch = text[i]
        is_cjk = ch in _END_CJK
        if not (is_cjk or ch in _END_ASCII):
            i += 1
            continue
        end = _run_end(text, i)
        if not is_cjk:
            if end < n and not text[end].isspace():
                i += 1  # 小数点、域名、"3.5" 之类：后面紧跟字符
                continue
            if ch == "." and _is_abbrev_dot(text, i):
                i = end
                continue
        # 句首跳过空白
        s = start
        while s < i and text[s].isspace():
            s += 1
        if s < i:
            out.append(Sentence(s, end, _body_end(text, s, i)))
        start = end
        i = end
    tail = start
    while tail < n and text[tail].isspace():
        tail += 1
    if tail < n:
        e = n
        while e > tail and text[e - 1].isspace():
            e -= 1
        out.append(Sentence(tail, e, e))
    return out


def _body_end(text: str, start: int, punct_at: int) -> int:
    e = punct_at
    while e > start and text[e - 1].isspace():
        e -= 1
    return e


# ---- 论点定位 ----

_PUNCT_MAP = str.maketrans(
    {
        "。": ".", "，": ",", "、": ",", "；": ";", "：": ":", "！": "!", "？": "?",
        "（": "(", "）": ")", "【": "[", "】": "]", "“": '"', "”": '"', "‘": "'", "’": "'",
        "—": "-", "–": "-", "－": "-",
    }
)  # fmt: skip


def normalize_with_map(text: str) -> tuple[str, list[int]]:
    """去空白与控件占位、全半角标点与大小写归一；返回归一串与"归一串下标 → 原下标"。"""
    chars: list[str] = []
    idx: list[int] = []
    for i, ch in enumerate(text):
        if ch.isspace() or ch == OBJECT_MARK:
            continue
        for c in unicodedata.normalize("NFKC", ch).translate(_PUNCT_MAP).casefold():
            chars.append(c)
            idx.append(i)
    return "".join(chars), idx


@dataclass(frozen=True)
class Located:
    para_index: int
    start: int  # 论点在段落文字里的范围 [start, end)
    end: int
    level: str  # exact | normalized | fuzzy
    score: float = 100.0


def locate_claim(claim: str, paragraphs: Sequence[tuple[int, str]]) -> Located | None:
    """在 `(段落序号, 段落文字)` 里找论点：精确 → 忽略空白与全半角标点 → 模糊（≥85，取最高）。"""
    claim = claim.strip()
    if not claim:
        return None
    for idx, text in paragraphs:
        at = text.find(claim)
        if at >= 0:
            return Located(idx, at, at + len(claim), "exact")
    cn, _ = normalize_with_map(claim)
    if not cn:
        return None
    normed = [(idx, text, *normalize_with_map(text)) for idx, text in paragraphs]
    for idx, _text, pn, pmap in normed:
        at = pn.find(cn)
        if at >= 0:
            return Located(idx, pmap[at], pmap[at + len(cn) - 1] + 1, "normalized")
    best: Located | None = None
    for idx, _text, pn, pmap in normed:
        if not pn or len(cn) > len(pn):
            continue
        al = fuzz.partial_ratio_alignment(cn, pn)
        if al is None or al.score < FUZZY_MIN or al.dest_end <= al.dest_start:
            continue
        if best is None or al.score > best.score:
            best = Located(
                idx, pmap[al.dest_start], pmap[al.dest_end - 1] + 1, "fuzzy", float(al.score)
            )
    return best


def sentence_at(text: str, offset: int) -> Sentence | None:
    """含 `offset`（论点末字符所在位置）的句子。"""
    sents = split_sentences(text)
    for s in sents:
        if s.start <= offset < s.end:
            return s
    # 落在句间空白里：取前一句
    prev = [s for s in sents if s.end <= offset]
    return prev[-1] if prev else (sents[0] if sents else None)


def has_citation(text: str, sentence: Sentence) -> bool:
    """句子范围（含句末标点前后紧邻处）里有控件占位，即已有引用。"""
    return OBJECT_MARK in text[sentence.start : sentence.end]


# ---- 锚点 ----


def _count_overlapping(text: str, sub: str) -> int:
    n = 0
    at = text.find(sub)
    while at >= 0:
        n += 1
        at = text.find(sub, at + 1)
    return n


def make_anchor(text: str, sentence: Sentence) -> str | None:
    """句末（不含标点）往前取 ≤60 字符；段内不唯一则向前加长到唯一（≤200）；仍不唯一返回 None。"""
    end = sentence.body_end
    if end <= sentence.start:
        return None
    n = min(ANCHOR_MIN, end - sentence.start)
    while n <= ANCHOR_MAX and n <= end:
        cand = text[end - n : end]
        if cand.strip() and _count_overlapping(text, cand) == 1:
            return cand
        n += 1
    return None


def find_anchor_paragraph(
    paragraphs: Sequence[tuple[int, str]], para_index: int, anchor: str
) -> int | None:
    """apply 时按锚点找段落：原段 → 前后各 3 段 → 全文；每一档要求唯一匹配。

    某一档里没有 → 扩大一档；有多处（含同段出现多次）→ 不唯一，返回 None。
    """
    if not anchor:
        return None
    scopes = (
        lambda i: i == para_index,
        lambda i: abs(i - para_index) <= NEIGHBOR_PARAS,
        lambda i: True,
    )
    for in_scope in scopes:
        total = 0
        found: int | None = None
        for idx, text in paragraphs:
            if not in_scope(idx):
                continue
            c = _count_overlapping(text, anchor)
            if c:
                total += c
                found = idx
        if total == 1:
            return found
        if total > 1:
            return None
    return None


def sentence_end_punct(text: str, anchor: str) -> str:
    """锚点之后紧跟的句末标点（原样）；没有则空串。after_punct 时端口要把它并入锚点。"""
    at = text.find(anchor)
    if at < 0:
        return ""
    k = at + len(anchor)
    j = k
    while j < len(text) and (text[j] in _END_ASCII or text[j] in _END_CJK):
        j += 1
    return text[k:j]
