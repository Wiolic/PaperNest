"""标题与文件名的归一化和相似度。全系统只有这一份实现（ARCHITECTURE 第 4 节）。"""

from __future__ import annotations

import html
import re
import unicodedata

import numpy as np
from rapidfuzz import fuzz, process

# LEGACY_MAP R05：缺失值占位集合，全系统只在这里定义一份（小写比较）
MISSING_DOI_VALUES = frozenset(
    {"n/a", "na", "unknown", "none", "null", "", "not available", "not found", "not provided"}
)
MISSING_TITLE_VALUES = frozenset(
    {"unknown", "n/a", "na", "none", "null", "", "untitled", "not available", "not found"}
)

# LEGACY_MAP R02：SI 标记词；另有 Elsevier 的 mmc\d+ 与 Springer/Nature 的 moesm\d+
SI_MARKERS = frozenset(
    {"si", "esi", "esm", "sup", "supp", "suppmat", "supporting", "supplementary", "supplemental"}
)
SI_TOKEN_RE = re.compile(r"^(?:mmc\d+|moesm\d+)$")

_CHUNK = 500
_TAG_RE = re.compile(r"</?[A-Za-z][^<>]*>")
# 开标签前只去含换行的空白（排版缩进）；普通空格保留，如 "the <sup>13</sup>C NMR"
_SUBSUP_OPEN_RE = re.compile(r"(?:[ \t]*\n\s*)?(<su[bp]\b[^<>]*>)\s*", re.IGNORECASE)
_SUBSUP_CLOSE_RE = re.compile(r"\s+(</su[bp]>)", re.IGNORECASE)
# 闭标签后的空白，仅当紧跟"元素符号串 + 上下标"（如 </sub> O<sub>）时去掉
_SUBSUP_GAP_RE = re.compile(r"(</su[bp]>)\s+(?=(?:[A-Z][a-z]?)+<su[bp]\b)")
_NON_WORD_RE = re.compile(r"[\W_]+")
# ACS 用斜体写非整数计量比："RuO\n   <i>x</i>\n Improves"。只在"元素符号结尾 + 换行 + 斜体里 1–2 个
# 计量符号"时并回前一个词（得到 RuOx），普通斜体词不动（10e 验收发现 "RuO x" 被样式大写成 "RuO X"）
_ITALIC_STOICH_RE = re.compile(
    r"([A-Z][a-z]?\d*)[ \t]*\n\s*<[iI]>\s*(\d?[+\-−]?[xyzδXYZ](?:[+\-−]?[xyzδ\d])?)\s*</[iI]>"
)
# 闭标签后的空白，当下一个非空白字符是紧贴性标点时去掉（例如 Co<sup>2+</sup> 换行 /Co 得到 Co2+/Co）
# 连字符类只在后面紧贴字符时才算紧贴（"TiO<sub>2</sub> – a review" 的破折号是分隔，保留空格）
_SUBSUP_PUNCT_RE = re.compile(r"(</su[bp]>)\s+(?=[/)\]},.;:]|[+\-–−·]\S)", re.IGNORECASE)


def is_missing_doi(doi: str | None) -> bool:
    return doi is None or doi.strip().strip("\"'").lower() in MISSING_DOI_VALUES


def is_missing_title(title: str | None) -> bool:
    return title is None or title.strip().strip("\"'").lower() in MISSING_TITLE_VALUES


def strip_html(s: str) -> str:
    """去掉 `<i>`、`<sub>` 一类标签与 HTML 实体，折叠空白（Crossref 标题常带）。"""
    # 化学式的上下标两侧常带换行缩进，先收紧，否则折叠后得到 "Co 3 O 4"
    s = _ITALIC_STOICH_RE.sub(r"\1\2", s)
    s = _SUBSUP_OPEN_RE.sub(r"\1", s)
    s = _SUBSUP_CLOSE_RE.sub(r"\1", s)
    s = _SUBSUP_GAP_RE.sub(r"\1", s)
    s = _SUBSUP_PUNCT_RE.sub(r"\1", s)
    return re.sub(r"\s+", " ", html.unescape(_TAG_RE.sub("", s))).strip()


def normalize_title(s: str) -> str:
    """去 HTML 标签、NFKC、casefold，标点一律视作空白后压缩。"""
    s = unicodedata.normalize("NFKC", strip_html(s)).casefold()
    return _NON_WORD_RE.sub(" ", s).strip()


def title_similarity(a: str, b: str) -> float:
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return 0.0
    return float(fuzz.ratio(na, nb)) / 100


def normalize_journal_name(name: str) -> str:
    """casefold、去首尾空格、去开头的 `the `、`&` 视同 `and`、连续空白压成一个空格。"""
    s = name.casefold().replace("&", " and ")
    s = re.sub(r"\s+", " ", s).strip()
    if s.startswith("the "):
        s = s[4:].strip()
    return s


def is_si_token(token: str) -> bool:
    t = token.lower()
    return t in SI_MARKERS or bool(SI_TOKEN_RE.match(t))


def has_si_marker(stem: str) -> bool:
    """文件名（不含扩展名）里是否有 SI 标记词或 mmc/moesm 形态的 token。"""
    tokens = _NON_WORD_RE.split(unicodedata.normalize("NFKC", stem).casefold())
    return any(t and is_si_token(t) for t in tokens)


def normalize_filename(stem: str) -> str:
    """去 SI 标记词后再归一化。切词用 `[\\W_]+`（旧实现是 `[^a-z0-9]+`，会把中文文件名切光）。"""
    tokens = [t for t in _NON_WORD_RE.split(unicodedata.normalize("NFKC", stem).casefold()) if t]
    return normalize_title(" ".join(t for t in tokens if not is_si_token(t)))


def find_similar_titles(
    items: list[tuple[str, str]], threshold: float
) -> list[tuple[str, str, float]]:
    """返回相似度 ≥ threshold 的成对条目 (key_a, key_b, 相似度)，a 在输入中先于 b。

    按分数降序、再按键排序。用 `cdist` 分块（每块 500 行对全部）多线程比较，
    1 万条规模约 1 秒；分块是为了把内存压在几十 MB。
    """
    entries = [(key, normalize_title(title)) for key, title in items]
    idx = [i for i, (_, n) in enumerate(entries) if n]
    norms = [entries[i][1] for i in idx]
    if len(norms) < 2:
        return []
    out: list[tuple[int, int, float]] = []
    for start in range(0, len(norms), _CHUNK):
        block = process.cdist(
            norms[start : start + _CHUNK],
            norms,
            scorer=fuzz.ratio,
            score_cutoff=threshold * 100,
            dtype=np.float32,
            workers=-1,
        )
        rows, cols = np.nonzero(block)
        for r, c in zip(rows.tolist(), cols.tolist(), strict=True):
            if start + r < c:  # 只取上三角，每对一次
                out.append((idx[start + r], idx[c], float(block[r, c]) / 100))
    out.sort(key=lambda t: (-t[2], t[0], t[1]))
    return [(entries[a][0], entries[b][0], sc) for a, b, sc in out]
