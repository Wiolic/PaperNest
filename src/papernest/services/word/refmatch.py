"""拆参考文献条目文字、对库打分与判定（规格 10f 第 4 节），纯函数：无 LLM、不触网。"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from papernest.core.textsim import title_similarity

SURE_SCORE = 0.92
SURE_GAP = 0.05
CANDIDATE_SCORE = 0.75
MAX_CANDIDATES = 3
MIN_TITLE_LEN = 20  # 非中文标题候选的最短长度
MIN_TITLE_LEN_CJK = 6

_PREFIX_RE = re.compile(r"^\s*[\(\[]?\d{1,3}[\)\]\.]?\s+")
_DOI_RE = re.compile(r"10\.\d{4,9}/\S+")
_URL_RE = re.compile(r"https?://\S+")
_TRAIL_PUNCT = ".,;:!?\"'’”>]）。，；"
_CJK_RE = re.compile(r"[一-鿿]")
_TYPE_MARK_RE = re.compile(r"\[[A-Z]{1,3}(?:/[A-Z]{1,3})?\]")
_INITIAL_RE = re.compile(r"^(?:[A-Z]\.?|[A-Z]{2,3}|[A-Z]\.[A-Z]\.?)$")
_ACCESSED_RE = re.compile(
    r"[(\[（]?\s*(?:accessed|retrieved|cited|visited|访问|引用日期)[^)\]）]*[)\]）]?", re.IGNORECASE
)
_SURNAME_INITIALS_RE = re.compile(r"^([A-Z][A-Za-z'’\-]+)\s+[A-Z]{1,3}(?=[\s,;.])")
_AND_RE = re.compile(r"\s+(?:and|&|et al\.?)\s+.*$")
_AUTHOR_SEP_RE = re.compile(r"[,;，；、]")


# ---- 拆条目文字 ----


@dataclass(frozen=True)
class RefGuess:
    text: str  # 去掉编号前缀后的条目文字
    doi: str | None = None
    url: str | None = None
    year: int | None = None
    first_author: str | None = None
    titles: tuple[str, ...] = ()  # 标题候选，按出现顺序


def strip_number_prefix(text: str) -> str:
    return _PREFIX_RE.sub("", text.strip(), count=1).strip()


def _strip_trailing(s: str) -> str:
    """去尾标点；右括号只在不配对时去（DOI 里常有 `(00)`）。"""
    while s:
        c = s[-1]
        if c in _TRAIL_PUNCT or c == ")" and s.count(")") > s.count("("):
            s = s[:-1]
        else:
            break
    return s


def normalize_doi(doi: str) -> str:
    d = doi.strip().lower()
    for pre in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "doi:"):
        if d.startswith(pre):
            d = d[len(pre) :]
    return _strip_trailing(d)


def _find_doi(text: str) -> str | None:
    m = _DOI_RE.search(text)
    return _strip_trailing(m.group(0)) if m else None


def _find_url(text: str) -> str | None:
    m = _URL_RE.search(text)
    if not m:
        return None
    url = _strip_trailing(m.group(0))
    return None if "doi.org/" in url else url


def _find_year(text: str) -> int | None:
    top = date.today().year + 1
    found = [
        int(m.group(0))
        for m in re.finditer(r"(?<![\d–\-])(?:19|20)\d\d(?![\d]|[–\-]\d)", text, re.ASCII)
        if 1900 <= int(m.group(0)) <= top
    ]
    return found[-1] if found else None


def _first_author(text: str) -> str | None:
    head = text
    if _CJK_RE.match(head.lstrip()):
        seg = _AUTHOR_SEP_RE.split(head.lstrip(), maxsplit=1)[0]
        seg = re.split(r"[.．\s]", seg.strip(), maxsplit=1)[0]
        return seg[:3] or None
    m = _SURNAME_INITIALS_RE.match(head.lstrip())
    if m:  # "Wang L"、"Berg A." 姓在前
        return m.group(1)
    seg = _AUTHOR_SEP_RE.split(head, maxsplit=1)[0]
    seg = _AND_RE.sub("", seg)  # RSC："A. Dubois and R. Patel, 标题, ..."
    # 没有逗号的条目（机构、单作者）：在第一个"非首字母缩写后的句点"处截断
    for m in re.finditer(r"\.\s", seg):
        prev = seg[: m.start()].split()
        if prev and not _INITIAL_RE.match(prev[-1] + "."):
            seg = seg[: m.start()]
            break
    words = [w for w in seg.replace("&", " ").split() if w]
    if not words:
        return None
    if len(words) >= 2 and _INITIAL_RE.match(words[-1]) and not _INITIAL_RE.match(words[0]):
        return words[0].strip(".")  # "Wang L"、"Berg A." 姓在前
    return words[-1].strip(".")


def _split_sentences(text: str) -> list[str]:
    """按句点切段：句点后接空白或直接接大写字母；句点前是单个首字母缩写则不切。"""
    parts: list[str] = []
    start = 0
    for m in re.finditer(r"[.．](?=\s*[A-Z0-9“\"(]|\s*[一-鿿])", text):
        word = re.search(r"(\S+)$", text[start : m.start()])
        if word and re.fullmatch(r"[A-Z]|[A-Z]\.[A-Z]", word.group(1)):
            continue
        parts.append(text[start : m.start()].strip())
        start = m.end()
    parts.append(text[start:].strip())
    return [p for p in parts if p]


def _titles(text: str) -> tuple[str, ...]:
    cjk = bool(_CJK_RE.search(text))
    min_len = MIN_TITLE_LEN_CJK if cjk else MIN_TITLE_LEN
    mark = _TYPE_MARK_RE.search(text)
    if mark:
        # GB/T 7714：标题紧贴文献类型标志 `[J]`，在它前面最近的句点之后
        before = text[: mark.start()]
        cut = max(before.rfind("."), before.rfind("．"))
        title = before[cut + 1 :].strip()
        if len(title) >= min_len:
            return (title,)
    out = [p for p in _split_sentences(text) if len(p) >= min_len][:2]
    # RSC、Angewandte 一类用逗号分隔：把逗号段也列为候选（引号去掉）
    for piece in re.split(r",\s+", text):
        piece = piece.strip(' .“”"‘’')
        if len(piece) >= min_len and piece not in out:
            out.append(piece)
    return tuple(out[:5])


def parse_reference_text(text: str) -> RefGuess:
    body = strip_number_prefix(text).replace("\x0b", " ")
    body = re.sub(r"\s+", " ", body).strip()
    doi = _find_doi(body)
    url = _find_url(body)
    rest = body
    for token in (_URL_RE.search(rest), _DOI_RE.search(rest)):
        if token:
            rest = rest.replace(token.group(0), " ")
    rest = _ACCESSED_RE.sub(" ", rest)  # 访问日期不是出版年
    rest = re.sub(r"\s+", " ", rest).strip()
    return RefGuess(
        text=body,
        doi=doi,
        url=url,
        year=_find_year(rest),
        first_author=_first_author(rest),
        titles=_titles(rest),
    )


# ---- 打分与判定 ----


@dataclass(frozen=True)
class LibItem:
    citekey: str
    title: str
    authors: Sequence[str] = ()
    year: int | None = None
    doi: str | None = None


def lib_item(paper: object) -> LibItem:
    """从 `Paper`（或同形对象）取判定需要的字段。"""
    g = lambda k: getattr(paper, k)  # noqa: E731
    return LibItem(g("citekey"), g("title") or "", tuple(g("authors") or ()), g("year"), g("doi"))


Verdict = Literal["sure", "candidates", "unknown"]


@dataclass(frozen=True)
class Candidate:
    citekey: str
    score: float


@dataclass(frozen=True)
class RefMatch:
    n: int
    verdict: Verdict
    by: Literal["doi", "title"] | None = None
    citekey: str | None = None  # 仅 sure 时有
    candidates: tuple[Candidate, ...] = ()
    duplicate: bool = False  # 与另一条对到同一篇，两条都降为候选
    guess: RefGuess = field(default_factory=lambda: RefGuess(""))


def _author_hit(first: str | None, authors: Sequence[str]) -> bool:
    if not first:
        return False
    f = first.casefold()
    return any(f in a.casefold() for a in authors)


def score_item(guess: RefGuess, item: LibItem) -> float:
    if not guess.titles or not item.title:
        return 0.0
    s = max(title_similarity(t, item.title) for t in guess.titles)
    if guess.year is not None and item.year is not None:
        s += 0.05 if guess.year == item.year else -0.1
    if _author_hit(guess.first_author, item.authors):
        s += 0.05
    return max(0.0, min(1.0, s))


def match_reference(n: int, text: str, library: Iterable[LibItem]) -> RefMatch:
    items = list(library)
    guess = parse_reference_text(text)
    if guess.doi:
        want = normalize_doi(guess.doi)
        for it in items:
            if it.doi and normalize_doi(it.doi) == want:
                return RefMatch(
                    n, "sure", "doi", it.citekey, (Candidate(it.citekey, 1.0),), guess=guess
                )
    ranked = sorted(
        (Candidate(it.citekey, score_item(guess, it)) for it in items),
        key=lambda c: (-c.score, c.citekey),
    )
    if not ranked or ranked[0].score < CANDIDATE_SCORE:
        return RefMatch(n, "unknown", guess=guess)
    top = ranked[0]
    second = ranked[1].score if len(ranked) > 1 else 0.0
    if top.score >= SURE_SCORE and top.score - second >= SURE_GAP:
        return RefMatch(n, "sure", "title", top.citekey, tuple(ranked[:1]), guess=guess)
    near = tuple(c for c in ranked[:MAX_CANDIDATES] if c.score >= CANDIDATE_SCORE)
    return RefMatch(n, "candidates", candidates=near, guess=guess)


def match_all(entries: Iterable[tuple[int, str]], library: Iterable[LibItem]) -> list[RefMatch]:
    """逐条判定；两条对到同一篇则两条都降为候选并标"可能重复"。"""
    items = list(library)
    results = [match_reference(n, t, items) for n, t in entries]
    by_key: dict[str, list[int]] = {}
    for i, r in enumerate(results):
        if r.verdict == "sure" and r.citekey:
            by_key.setdefault(r.citekey, []).append(i)
    for idxs in by_key.values():
        if len(idxs) < 2:
            continue
        for i in idxs:
            r = results[i]
            results[i] = RefMatch(r.n, "candidates", None, None, r.candidates, True, r.guess)
    return results
