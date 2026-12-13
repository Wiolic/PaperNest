"""题录文件解析：RIS / BibTeX（规格 10e 第 2 节，摘要清洗见第 3.3 节）。

纯函数，不触网、不读写库。坏条目记进 `errors` 后跳过，不影响其余条目。
"""

from __future__ import annotations

import bisect
import html
import re
import unicodedata
from collections.abc import Callable
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import is_valid_doi, normalize_doi, normalize_url
from papernest.prompts.ingest_extract import EntryTypeName

# 题录文件里可能出现网页类型，而 P01 的 EntryTypeName 不含 webpage
RefEntryType = EntryTypeName | Literal["webpage"]

MAX_BYTES = 5 * 1024 * 1024
MAX_RECORDS = 2000
_MIN_ABSTRACT_CHARS = 50


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RefRecord(_Model):
    index: int
    line: int
    source_type: str
    entry_type: RefEntryType
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    journal: str | None = None
    doi: str | None = None
    url: str | None = None
    accessed: date | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    abstract: str | None = None
    keywords: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class RefParseError(_Model):
    index: int
    line: int
    message: str


class RefParseResult(_Model):
    format: Literal["bibtex", "ris"]
    records: list[RefRecord] = Field(default_factory=list)
    errors: list[RefParseError] = Field(default_factory=list)
    # 文件级提示（如按 latin-1 兜底解码），规格 2.1 没有这个字段，见交付报告
    warnings: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- 类型映射（第 2.5 节）

_CROSSREF_TYPES: dict[str, EntryTypeName] = {
    "journal-article": "article",
    "posted-content": "preprint",
    "proceedings-article": "conference",
    "book-chapter": "chapter",
    "book": "book",
    "monograph": "book",
    "edited-book": "book",
    "dissertation": "thesis",
}
_OPENALEX_TYPES: dict[str, EntryTypeName] = {
    "article": "article",
    "review": "review",
    "preprint": "preprint",
    "book-chapter": "chapter",
    "book": "book",
    "dissertation": "thesis",
}
_RIS_TYPES: dict[str, RefEntryType] = {
    "JOUR": "article",
    "JFULL": "article",
    "EJOUR": "article",
    "MGZN": "article",
    "CPAPER": "conference",
    "CONF": "conference",
    "CHAP": "chapter",
    "BOOK": "book",
    "EBOOK": "book",
    "EDBOOK": "book",
    "THES": "thesis",
    "ELEC": "webpage",
    "WEB": "webpage",
    "BLOG": "webpage",
}
_BIB_TYPES: dict[str, RefEntryType] = {
    "article": "article",
    "inproceedings": "conference",
    "conference": "conference",
    "proceedings": "conference",
    "incollection": "chapter",
    "inbook": "chapter",
    "book": "book",
    "phdthesis": "thesis",
    "mastersthesis": "thesis",
    "thesis": "thesis",
    "online": "webpage",
    "electronic": "webpage",
    "www": "webpage",
}


def entry_type_from_crossref(work_type: str) -> EntryTypeName:
    """Crossref `type` → 本库条目类型；认不出的一律 other。"""
    return _CROSSREF_TYPES.get(work_type.strip().lower(), "other")


def entry_type_from_openalex(work_type: str) -> EntryTypeName:
    """OpenAlex `type` → 本库条目类型；认不出的一律 other。"""
    return _OPENALEX_TYPES.get(work_type.strip().lower(), "other")


_PREPRINT_TEXT_RE = re.compile(r"arxiv|biorxiv|chemrxiv|medrxiv", re.IGNORECASE)
_PREPRINT_DOI_PREFIXES = ("10.48550/", "10.1101/", "10.26434/")
_PREPRINT_HOST_RE = re.compile(
    r"^https?://(?:www\.)?(?:arxiv\.org|biorxiv\.org|chemrxiv\.org|medrxiv\.org)/"
)


def _has_preprint_cue(
    *, eprint: str | None, texts: list[str | None], doi: str | None, url: str | None
) -> bool:
    if eprint:
        return True
    if any(t and _PREPRINT_TEXT_RE.search(t) for t in texts):
        return True
    if doi and doi.startswith(_PREPRINT_DOI_PREFIXES):
        return True
    return bool(url and _PREPRINT_HOST_RE.match(url))


# ---------------------------------------------------------------- 摘要清洗（第 3.3 节）

_BLOCK_END_RE = re.compile(
    r"</\s*(?:jats:)?(?:p|title|sec|abstract)\s*>|<\s*br\s*/?\s*>", re.IGNORECASE
)
_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>|<!--.*?-->", re.DOTALL)
_ABSTRACT_LEAD_RE = re.compile(r"^(?:abstract(?![A-Za-z])|摘\s*要)\s*[:：.\-–—]?\s*", re.IGNORECASE)


def clean_abstract(text: str) -> str | None:
    """JATS/HTML 摘要 → 纯文本（段落间空一行）；清洗后不足 50 字符视为没有。"""
    if not text:
        return None
    s = _BLOCK_END_RE.sub("\n\n", text)
    s = _TAG_RE.sub("", s)
    s = html.unescape(s)
    paragraphs = [" ".join(p.split()) for p in re.split(r"\n\s*\n", s.replace("\r", "\n"))]
    # 单个换行不是段落边界，上面按空行切；残留的单换行已被 split() 折叠
    out = "\n\n".join(p for p in paragraphs if p)
    out = _ABSTRACT_LEAD_RE.sub("", out, count=1).strip()
    # 去掉开头标题后可能紧跟段落空行
    if len(out) < _MIN_ABSTRACT_CHARS:
        return None
    return out


# ---------------------------------------------------------------- LaTeX 解码（第 2.4 节）

_ESCAPES = {"&": "\ue000", "%": "\ue001", "_": "\ue002", "$": "\ue003", "#": "\ue004"}
_ESCAPE_BACK = {
    "\ue000": "&",
    "\ue001": "%",
    "\ue002": "_",
    "\ue003": "$",
    "\ue004": "#",
    "\ue005": "{",
    "\ue006": "}",
}
_ESCAPE_RE = re.compile(r"\\([&%_$#{}])")
_COMBINING = {
    "'": "\u0301",
    "`": "\u0300",
    "^": "\u0302",
    '"': "\u0308",
    "~": "\u0303",
    "=": "\u0304",
    ".": "\u0307",
    "c": "\u0327",
    "v": "\u030c",
    "u": "\u0306",
    "H": "\u030b",
    "k": "\u0328",
}
_SYMBOL_ACCENT_RE = re.compile(
    r"\\(['`^\"~=.])\s*(?:\{\s*(?:\\i|([A-Za-z]))\s*\}|\\i(?![A-Za-z])|([A-Za-z]))"
)
_LETTER_ACCENT_RE = re.compile(r"\\([cvuHk])(?:\s*\{\s*([A-Za-z])\s*\}|\s+([A-Za-z]))")
_SPECIAL_LETTERS = {
    "ss": "ß",
    "aa": "å",
    "AA": "Å",
    "ae": "æ",
    "AE": "Æ",
    "oe": "œ",
    "OE": "Œ",
    "o": "ø",
    "O": "Ø",
    "l": "ł",
    "L": "Ł",
    "i": "ı",
}
_SPECIAL_RE = re.compile(r"\\(ss|aa|AA|ae|AE|oe|OE|o|O|l|L|i)(?![A-Za-z])(?:\{\}|\s+)?")
_WRAPPER_RE = re.compile(
    r"\\(?:textsubscript|textsuperscript|emph|textit|textbf|textrm|textsc|texttt|mathrm|mathit"
    r"|mathbf|text|url|href)\s*\{([^{}]*)\}"
)
_ANY_CMD_ARG_RE = re.compile(r"\\[A-Za-z]+\*?\s*\{([^{}]*)\}")
_BARE_CMD_RE = re.compile(r"\\[A-Za-z]+\*?\s*")
_MATH_RE = re.compile(r"\$([^$]*)\$")


def _accent(m: re.Match[str]) -> str:
    base = m.group(2) or m.group(3) or "i"  # `\i` 无点 i：用普通 i 加重音
    return unicodedata.normalize("NFC", base + _COMBINING[m.group(1)])


def _latex_decode(s: str, warnings: list[str], *, title: bool = False) -> str:
    s = _ESCAPE_RE.sub(
        lambda m: _ESCAPES.get(m.group(1)) or ("\ue005" if m.group(1) == "{" else "\ue006"), s
    )
    s = _SYMBOL_ACCENT_RE.sub(_accent, s)
    s = _LETTER_ACCENT_RE.sub(_accent, s)
    s = _SPECIAL_RE.sub(lambda m: _SPECIAL_LETTERS[m.group(1)], s)
    prev = None
    while prev != s:  # 嵌套包装命令由内向外剥
        prev = s
        s = _WRAPPER_RE.sub(r"\1", s)
    s = _MATH_RE.sub(lambda m: re.sub(r"[_^{}]", "", m.group(1)), s)
    prev = None
    while prev != s:
        prev = s
        s = _ANY_CMD_ARG_RE.sub(r"\1", s)
    s = s.replace("{", "").replace("}", "")
    if _BARE_CMD_RE.search(s):
        msg = "含无法识别的 LaTeX 命令，已删去"
        if msg not in warnings:
            warnings.append(msg)
        s = _BARE_CMD_RE.sub("", s)
    s = s.replace("~", " ").replace("``", "\u201c").replace("''", "\u201d")
    if title:
        s = s.replace("---", "—").replace("--", "–")
    for k, v in _ESCAPE_BACK.items():
        s = s.replace(k, v)
    return " ".join(s.split())


def _plain_decode(s: str) -> str:
    """网址与 DOI 不做 LaTeX 解码，只还原转义并去花括号。"""
    s = re.sub(r"\\([&%_$#{}])", r"\1", s)
    s = re.sub(r"\\url\s*\{([^{}]*)\}", r"\1", s)
    return s.replace("{", "").replace("}", "").strip()


# ---------------------------------------------------------------- 作者与通用清洗


def _split_depth0(s: str, sep: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    cur: list[str] = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            cur.append(s[i : i + 2])
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        if depth == 0 and s.startswith(sep, i):
            parts.append("".join(cur))
            cur = []
            i += len(sep)
            continue
        cur.append(ch)
        i += 1
    parts.append("".join(cur))
    return parts


def _fully_braced(s: str) -> bool:
    if not (s.startswith("{") and s.endswith("}")):
        return False
    depth = 0
    for i, ch in enumerate(s):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i == len(s) - 1
    return False


_SUFFIX_RE = re.compile(r"^(?:jr|sr|ii|iii|iv)\.?$", re.IGNORECASE)


def _format_name(raw: str, decode: Callable[[str], str]) -> str | None:
    s = raw.strip()
    if not s:
        return None
    if _fully_braced(s):  # 机构名原样
        return decode(s[1:-1]) or None
    parts = [p.strip() for p in _split_depth0(s, ",") if p.strip()]
    if not parts:
        return None
    if len(parts) == 1:
        return decode(parts[0]) or None
    last = decode(parts[0])
    if len(parts) == 2:
        return f"{decode(parts[1])} {last}".strip()
    if _SUFFIX_RE.match(parts[-1]) and not _SUFFIX_RE.match(parts[1]):
        # EndNote 的 RIS 习惯 "Last, First, Jr."
        return f"{decode(' '.join(parts[1:-1]))} {last} {decode(parts[-1])}".strip()
    jr = decode(parts[1])
    first = decode(" ".join(parts[2:]))
    return f"{first} {last} {jr}".strip()


def _names(raws: list[str], decode: Callable[[str], str], warnings: list[str]) -> list[str]:
    out: list[str] = []
    for raw in raws:
        name = _format_name(raw, decode)
        if not name:
            continue
        if name.lower() == "others":
            warnings.append("作者列表以 others 结尾，已省略")
            continue
        out.append(name)
    return out


def _clean_title(s: str | None) -> str | None:
    if not s:
        return None
    t = " ".join(s.split())
    if t.endswith(".") and not t.endswith("..."):
        t = t[:-1].rstrip()
    return t or None


_YEAR_RE = re.compile(r"(?<!\d)(\d{4})(?!\d)")


def _year_from(texts: list[str | None], warnings: list[str]) -> int | None:
    seen_text = False
    for t in texts:
        if not t:
            continue
        seen_text = True
        m = _YEAR_RE.search(t)
        if m:
            y = int(m.group(1))
            if 1800 <= y <= 2100:
                return y
            warnings.append(f"年份 {y} 超出 1800–2100，已忽略")
            return None
    if seen_text:
        warnings.append("年份无法识别，已忽略")
    return None


_DATE_RE = re.compile(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")


def _parse_date(s: str | None) -> date | None:
    if not s:
        return None
    m = _DATE_RE.search(s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _clean_pages(s: str | None) -> str | None:
    if not s:
        return None
    t = re.sub(r"\s*[-–—‒−]+\s*", "-", " ".join(s.split()))
    return t or None


_DOI_HOST_RE = re.compile(r"^https?://(?:dx\.)?doi\.org/", re.IGNORECASE)


def _doi_and_url(
    doi_raw: str | None, url_raws: list[str], warnings: list[str]
) -> tuple[str | None, str | None]:
    doi = normalize_doi(doi_raw) if doi_raw else None
    if doi is not None and not is_valid_doi(doi):
        warnings.append(f"DOI 不合法，已忽略：{doi_raw}")
        doi = None
    url: str | None = None
    for raw in url_raws:
        nu = normalize_url(raw)
        if nu is None:
            continue
        if _DOI_HOST_RE.match(nu):
            cand = normalize_doi(nu)
            if doi is None and is_valid_doi(cand):
                doi = cand
            continue
        if url is None:
            url = nu
    return doi, url


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for it in items:
        key = it.lower()
        if it and key not in seen:
            seen.add(key)
            out.append(it)
    return out


# ---------------------------------------------------------------- BibTeX（第 2.2 节）


class _BibError(Exception):
    pass


_MONTHS = frozenset(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
)
_ENTRY_START_RE = re.compile(r"@\s*([A-Za-z]+)\s*([{(])")
_LINE_START_ENTRY_RE = re.compile(r"(?m)^[ \t]*@[A-Za-z]+\s*[{(]")
_KEY_RE = re.compile(r"\s*([^,\s{}=]*)\s*")
_FIELD_NAME_RE = re.compile(r"[A-Za-z0-9_\-:.]+")
_BARE_RE = re.compile(r"[^\s,#{}\")=]+")
_BRACE_TOKEN_RE = re.compile(r"[{}\\]")
_QUOTE_TOKEN_RE = re.compile(r'[{}"\\]')
_WS_RE = re.compile(r"\s*")


def _skip_ws(text: str, i: int) -> int:
    m = _WS_RE.match(text, i)
    return m.end() if m else i


def _scan_braced(text: str, i: int) -> tuple[str, int]:
    """text[i] 为 `{`；返回（花括号内原文, 闭合之后的位置）。"""
    depth = 0
    j = i
    while True:
        m = _BRACE_TOKEN_RE.search(text, j)
        if not m:
            raise _BibError("花括号不配对")
        ch = m.group()
        j = m.end()
        if ch == "\\":
            j += 1  # 跳过被转义的字符
        elif ch == "{":
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                return text[i + 1 : m.start()], j


def _scan_quoted(text: str, i: int) -> tuple[str, int]:
    depth = 0
    j = i + 1
    while True:
        m = _QUOTE_TOKEN_RE.search(text, j)
        if not m:
            raise _BibError("引号不配对")
        ch = m.group()
        j = m.end()
        if ch == "\\":
            j += 1
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif depth == 0:
            return text[i + 1 : m.start()], j


def _parse_value(text: str, i: int, macros: dict[str, str]) -> tuple[str, int]:
    parts: list[str] = []
    n = len(text)
    while True:
        i = _skip_ws(text, i)
        if i >= n:
            raise _BibError("条目没有结束")
        ch = text[i]
        if ch == "{":
            val, i = _scan_braced(text, i)
            parts.append(val)
        elif ch == '"':
            val, i = _scan_quoted(text, i)
            parts.append(val)
        else:
            m = _BARE_RE.match(text, i)
            if not m:
                raise _BibError("字段值无法识别")
            tok = m.group()
            low = tok.lower()
            if tok.isdigit():
                parts.append(tok)
            elif low in macros:
                parts.append(macros[low])
            elif low in _MONTHS:
                parts.append(low)
            else:
                parts.append(tok)
            i = m.end()
        i = _skip_ws(text, i)
        if i < n and text[i] == "#":
            i += 1
            continue
        return " ".join("".join(parts).split()), i


def _parse_fields(
    text: str, i: int, close: str, macros: dict[str, str], *, has_key: bool
) -> tuple[str, dict[str, str], int]:
    n = len(text)
    key = ""
    if has_key:
        m = _KEY_RE.match(text, i)
        assert m is not None
        key = m.group(1)
        i = m.end()
        if i >= n:
            raise _BibError("条目没有结束")
        if text[i] == ",":
            i += 1
        elif text[i] != close:
            raise _BibError("引用键后缺少逗号")
    fields: dict[str, str] = {}
    while True:
        while i < n and (text[i].isspace() or text[i] == ","):
            i += 1
        if i >= n:
            raise _BibError("条目没有结束")
        if text[i] == close:
            return key, fields, i + 1
        m = _FIELD_NAME_RE.match(text, i)
        if not m:
            raise _BibError("字段名无法识别（可能缺少逗号或结尾括号）")
        name = m.group().lower()
        i = _skip_ws(text, m.end())
        if i >= n or text[i] != "=":
            raise _BibError(f"字段 {name} 后缺少 =")
        value, i = _parse_value(text, i + 1, macros)
        fields.setdefault(name, value)
        if i < n and text[i] == ",":
            i += 1
        elif i < n and text[i] == close:
            continue
        else:
            raise _BibError(f"字段 {name} 后缺少逗号")


def _skip_group(text: str, open_idx: int) -> int:
    """跳过 @comment/@preamble 的 `{…}` 或 `(…)`；返回其后的位置。"""
    if text[open_idx] == "{":
        return _scan_braced(text, open_idx)[1]
    depth = 0
    for j in range(open_idx, len(text)):
        if text[j] == "(":
            depth += 1
        elif text[j] == ")":
            depth -= 1
            if depth == 0:
                return j + 1
    raise _BibError("括号不配对")


_BIB_VENUE_KEYS = (
    "journal",
    "journaltitle",
    "booktitle",
    "publisher",
    "school",
    "institution",
    "howpublished",
    "organization",
)


def _bib_record(index: int, line: int, kind: str, f: dict[str, str]) -> RefRecord:
    warnings: list[str] = []

    def dec(s: str) -> str:
        return _latex_decode(s, warnings)

    def get(name: str) -> str | None:
        v = f.get(name)
        return dec(v) or None if v is not None else None

    title_raw = f.get("title")
    title = _clean_title(_latex_decode(title_raw, warnings, title=True)) if title_raw else None
    authors = (
        _names(_split_depth0(f.get("author", ""), " and "), dec, warnings)
        if f.get("author")
        else []
    )
    year = _year_from([f.get("year"), f.get("date")], warnings)
    journal: str | None = None
    for k in _BIB_VENUE_KEYS:
        journal = get(k)
        if journal and k == "howpublished" and journal.lower().startswith("http"):
            journal = None  # howpublished 里只是个网址，不是出处
        if journal:
            break
    doi_raw = _plain_decode(f["doi"]) if f.get("doi") else None
    url_raws = [_plain_decode(f["url"])] if f.get("url") else []
    doi, url = _doi_and_url(doi_raw, url_raws, warnings)
    eprint = _plain_decode(f["eprint"]) if f.get("eprint") else None
    prefix = (f.get("archiveprefix") or f.get("eprinttype") or "").lower()
    if eprint and prefix == "arxiv" and doi is None and url is None:
        url = normalize_url(f"https://arxiv.org/abs/{eprint}")
    entry_type = _bib_entry_type(kind, eprint, [journal, get("howpublished")], doi, url, f)
    kws = _dedupe(
        [k.strip() for k in re.split(r"[,;]", dec(f["keywords"])) if k.strip()]
        if f.get("keywords")
        else []
    )
    abstract = clean_abstract(dec(f["abstract"])) if f.get("abstract") else None
    return RefRecord(
        index=index,
        line=line,
        source_type=kind,
        entry_type=entry_type,
        title=title,
        authors=authors,
        year=year,
        journal=journal,
        doi=doi,
        url=url,
        accessed=_parse_date(f.get("urldate")),
        volume=get("volume"),
        issue=get("number") or get("issue"),
        pages=_clean_pages(get("pages")),
        abstract=abstract,
        keywords=kws,
        warnings=warnings,
    )


def _bib_entry_type(
    kind: str,
    eprint: str | None,
    texts: list[str | None],
    doi: str | None,
    url: str | None,
    f: dict[str, str],
) -> RefEntryType:
    if kind in _BIB_TYPES:
        return _BIB_TYPES[kind]
    if kind in ("misc", "unpublished"):
        # 预印本线索先于“带 url 的 misc 是网页”，否则 arXiv 的 misc 会被判成网页
        if _has_preprint_cue(eprint=eprint, texts=texts, doi=doi, url=url):
            return "preprint"
        if kind == "misc" and (f.get("url") or "") and not doi and not eprint:
            return "webpage"
    return "other"


def _parse_bibtex(text: str) -> tuple[list[RefRecord], list[RefParseError]]:
    starts = [0] + [m.end() for m in re.finditer("\n", text)]

    def line_of(pos: int) -> int:
        return bisect.bisect_right(starts, pos)

    records: list[RefRecord] = []
    errors: list[RefParseError] = []
    macros: dict[str, str] = {}
    index = 0
    pos = 0
    while True:
        m = _ENTRY_START_RE.search(text, pos)
        if not m:
            break
        kind = m.group(1).lower()
        open_idx = m.end() - 1
        close = "}" if m.group(2) == "{" else ")"
        start = m.start()
        try:
            if kind in ("comment", "preamble"):
                pos = _skip_group(text, open_idx)
                continue
            if kind == "string":
                _, fields, pos = _parse_fields(text, m.end(), close, macros, has_key=False)
                for k, v in fields.items():
                    macros[k] = v
                continue
            index += 1
            if index > MAX_RECORDS:
                raise PaperNestError(
                    ErrorCode.INVALID_ARGUMENT, f"题录文件条目过多（上限 {MAX_RECORDS} 条）"
                )
            _, fields, pos = _parse_fields(text, m.end(), close, macros, has_key=True)
            records.append(_bib_record(index, line_of(start), kind, fields))
        except _BibError as e:
            if kind not in ("comment", "preamble", "string"):
                errors.append(RefParseError(index=index, line=line_of(start), message=str(e)))
            nxt = _LINE_START_ENTRY_RE.search(text, start + 1)
            pos = nxt.start() if nxt else len(text)
    return records, errors


# ---------------------------------------------------------------- RIS（第 2.3 节）

_RIS_LINE_RE = re.compile(r"^([A-Z][A-Z0-9])\s{1,2}-(?:\s+(.*))?$")


def _first(fields: list[tuple[str, str]], *tags: str) -> str | None:
    for tag in tags:
        for t, v in fields:
            if t == tag and v:
                return v
    return None


def _all(fields: list[tuple[str, str]], *tags: str) -> list[str]:
    return [v for t, v in fields if t in tags and v]


def _ris_record(index: int, line: int, fields: list[tuple[str, str]]) -> RefRecord:
    warnings: list[str] = []
    ty = (_first(fields, "TY") or "").upper()

    def plain(s: str) -> str:
        return " ".join(s.split())

    title = _clean_title(_first(fields, "TI", "T1"))
    authors = _names(_all(fields, "AU", "A1"), plain, warnings)
    authors = _dedupe(authors) if len(set(authors)) != len(authors) else authors
    year = _year_from([_first(fields, "PY"), _first(fields, "Y1"), _first(fields, "DA")], warnings)
    order = ["T2", "JO", "JF", "JA", "BT", "PB"]
    if ty in ("BOOK", "THES"):
        order = ["PB", "T2", "JO", "JF", "JA", "BT"]
    journal = _first(fields, *order)
    journal = plain(journal) if journal else None
    doi_raw = _first(fields, "DO")
    doi, url = _doi_and_url(doi_raw, _all(fields, "UR"), warnings)
    sp, ep = _first(fields, "SP"), _first(fields, "EP")
    pages = _clean_pages(f"{sp}-{ep}") if sp and ep else _clean_pages(sp or ep)
    abstract_raw = _first(fields, "AB", "N2")
    keywords = _dedupe([plain(k) for k in _all(fields, "KW")])
    if ty == "UNPB":
        cue = _has_preprint_cue(eprint=None, texts=[journal], doi=doi, url=url)
        entry_type: RefEntryType = "preprint" if cue else "other"
    else:
        entry_type = _RIS_TYPES.get(ty, "other")
    return RefRecord(
        index=index,
        line=line,
        source_type=ty,
        entry_type=entry_type,
        title=title,
        authors=authors,
        year=year,
        journal=journal,
        doi=doi,
        url=url,
        accessed=_parse_date(_first(fields, "Y2")),
        volume=_first(fields, "VL"),
        issue=_first(fields, "IS"),
        pages=pages,
        abstract=clean_abstract(abstract_raw) if abstract_raw else None,
        keywords=keywords,
        warnings=warnings,
    )


def _parse_ris(text: str) -> tuple[list[RefRecord], list[RefParseError]]:
    records: list[RefRecord] = []
    errors: list[RefParseError] = []
    cur: list[tuple[str, str]] | None = None
    cur_line = 0
    index = 0

    def finish() -> None:
        nonlocal cur
        if cur is None:
            return
        index_now = index
        if not any(t == "TY" for t, _ in cur):
            errors.append(
                RefParseError(index=index_now, line=cur_line, message="条目缺少 TY 类型行")
            )
        else:
            records.append(_ris_record(index_now, cur_line, cur))
        cur = None

    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip()
        if not line.strip():
            continue
        m = _RIS_LINE_RE.match(line)
        if m:
            tag, value = m.group(1), (m.group(2) or "").strip()
            if tag == "TY":
                finish()  # 上一条缺 ER：按已读到的收下
                index += 1
                if index > MAX_RECORDS:
                    raise PaperNestError(
                        ErrorCode.INVALID_ARGUMENT, f"题录文件条目过多（上限 {MAX_RECORDS} 条）"
                    )
                cur = [("TY", value)]
                cur_line = lineno
            elif tag == "ER":
                finish()
            elif cur is not None:
                cur.append((tag, value))
        elif cur is not None and len(cur) > 0:
            # 续行接到上一个字段后面
            t, v = cur[-1]
            cur[-1] = (t, f"{v} {line.strip()}".strip())
    finish()
    return records, errors


# ---------------------------------------------------------------- 入口


def _decode(data: bytes) -> tuple[str, list[str]]:
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(enc), []
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1"), ["编码无法识别，已按 latin-1 读取，非英文字符可能乱码"]


def _detect_format(text: str) -> Literal["bibtex", "ris"] | None:
    for line in text.lstrip("\ufeff").splitlines():
        s = line.strip()
        if not s or s.startswith("%"):
            continue
        if s.startswith("@"):
            return "bibtex"
        if _RIS_LINE_RE.match(s):
            return "ris"
        return None
    return None


def parse_refs(data: bytes, filename: str = "") -> RefParseResult:
    """解析 RIS 或 BibTeX 题录文件。格式按内容判定；坏条目进 `errors`。"""
    label = f"文件 {filename}" if filename else "题录文件"
    if len(data) > MAX_BYTES:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"{label}超过 {MAX_BYTES // (1024 * 1024)} MB 上限"
        )
    text, warnings = _decode(data)
    fmt = _detect_format(text)
    if fmt is None:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, f"认不出{label}是 RIS 还是 BibTeX")
    if fmt == "bibtex":
        records, errors = _parse_bibtex(text)
    else:
        records, errors = _parse_ris(text)
    return RefParseResult(format=fmt, records=records, errors=errors, warnings=warnings)
