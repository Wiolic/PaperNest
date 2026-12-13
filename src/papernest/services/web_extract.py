"""网页正文抽取、元数据与分流（规格 10b 第 3 节）。纯函数，不触网。"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any, Literal
from urllib.parse import urljoin, urlsplit

from pydantic import BaseModel, ConfigDict

from papernest.adapters.base import FetchedPage
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import is_valid_doi, normalize_doi

__all__ = [
    "Route",
    "RouteKind",
    "WebExtract",
    "classify_fetched",
    "ensure_available",
    "extract_web",
]

RouteKind = Literal["pdf", "paper_landing", "too_short", "webpage"]

TOO_SHORT_REASON = "正文过短，可能需要登录或页面靠脚本渲染；可在浏览器里另存为 PDF 后入库"
_SEPARATORS = (" - ", " | ", " – ", " — ", " · ", " :: ", "｜", "_")
_YEAR_RE = re.compile(r"(?<!\d)(1[5-9]\d\d|20\d\d)(?!\d)")
_META_CHARSET_RE = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_\-:.]+)""", re.I)
_LD_DATE_RE = re.compile(r'"(datePublished|dateModified)"\s*:\s*"([^"]+)"')
# 中文页面常把 gb2312/gbk 写成声明，实际含 gb18030 的字；gb18030 是它们的超集
_CHARSET_ALIASES = {"gb2312": "gb18030", "gbk": "gb18030", "x-gbk": "gb18030"}


class WebExtract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str | None = None
    authors: list[str] = []
    site_name: str | None = None
    year: int | None = None
    text: str = ""
    doi_hint: str | None = None
    pdf_hint: str | None = None
    warnings: list[str] = []


class Route(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: RouteKind
    reason: str | None = None  # 仅 too_short 有（中文）
    doi_hint: str | None = None
    pdf_hint: str | None = None


# ---- 解码 ----


def _try_decode(body: bytes, charset: str | None) -> str | None:
    if not charset:
        return None
    name = _CHARSET_ALIASES.get(charset.lower(), charset)
    try:
        return body.decode(name)
    except (LookupError, UnicodeDecodeError):
        return None


def decode_html(body: bytes, header_charset: str | None) -> str:
    """HTTP 头 → `<meta charset>`/http-equiv → trafilatura 自动判断。"""
    text = _try_decode(body, header_charset)
    if text is not None:
        return text
    m = _META_CHARSET_RE.search(body[:8192])
    if m:
        text = _try_decode(body, m.group(1).decode("ascii", "ignore"))
        if text is not None:
            return text
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        pass
    from trafilatura.utils import decode_file

    return decode_file(body)


# ---- meta 扫描 ----


class _MetaScan(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, list[str]] = {}
        self.title: str | None = None
        self.ld_dates: dict[str, str] = {}
        self._in_title = False
        self._title_buf: list[str] = []
        self._in_ld = False
        self._ld_buf: list[str] = []

    def _add(self, key: str, value: str) -> None:
        v = value.strip()
        if v:
            self.meta.setdefault(key.strip().lower(), []).append(v)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            key = a.get("name") or a.get("property") or a.get("itemprop")
            if key and "content" in a:
                self._add(key, a["content"])
        elif tag == "title" and self.title is None:
            self._in_title = True
        elif tag == "script" and a.get("type", "").lower() == "application/ld+json":
            self._in_ld = True
            self._ld_buf = []

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_buf.append(data)
        elif self._in_ld:
            self._ld_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self._in_title:
            self._in_title = False
            self.title = "".join(self._title_buf).strip() or None
        elif tag == "script" and self._in_ld:
            self._in_ld = False
            blob = "".join(self._ld_buf)
            for k, v in _LD_DATE_RE.findall(blob):
                self.ld_dates.setdefault(k, v)

    def first(self, *keys: str) -> str | None:
        for k in keys:
            vals = self.meta.get(k.lower())
            if vals:
                return vals[0]
        return None


def _scan(html: str) -> _MetaScan:
    s = _MetaScan()
    try:
        s.feed(html)
        s.close()
    except Exception:  # noqa: BLE001  # 畸形 HTML 取已扫到的部分即可
        pass
    return s


# ---- trafilatura ----


def _import_trafilatura() -> Any:
    try:
        import trafilatura
    except ImportError as e:
        raise PaperNestError(
            ErrorCode.NOT_SUPPORTED,
            "网页抽取需要安装 web 依赖组：uv sync --extra web（或 pip install trafilatura）",
        ) from e
    return trafilatura


def ensure_available() -> None:
    """trafilatura 没装就抛 NOT_SUPPORTED（计划开始前先查，免得抓了半天才发现）。"""
    _import_trafilatura()


def _tf_fields(tf: Any, html: str, url: str) -> dict[str, str | None]:
    try:
        doc = tf.bare_extraction(
            html, url=url, with_metadata=True, include_comments=False, favor_recall=True
        )
    except Exception:  # noqa: BLE001  # 抽取库对畸形页面可能抛任意异常，按"没抽到"处理
        doc = None
    if doc is None:
        return {}
    get = doc.get if isinstance(doc, dict) else lambda k: getattr(doc, k, None)
    return {k: get(k) for k in ("title", "author", "sitename", "date", "text")}


# ---- 元数据 ----


def _year_of(value: str | None) -> int | None:
    if not value:
        return None
    m = _YEAR_RE.search(value)
    return int(m.group(1)) if m else None


def _host(url: str) -> str | None:
    h = urlsplit(url).hostname
    if not h:
        return None
    return h[4:] if h.startswith("www.") else h


def strip_site_suffix(title: str, site_name: str | None) -> str:
    """只在尾缀与站点名一致时才去掉（避免误伤标题里本来就有的分隔符）。"""
    if not site_name:
        return title
    site = site_name.strip().casefold()
    for sep in _SEPARATORS:
        idx = title.rfind(sep)
        if idx > 0 and title[idx + len(sep) :].strip().casefold() == site:
            return title[:idx].strip()
    return title


def _split_authors(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [p.strip() for p in raw.split(";") if p.strip()]


def _verbatim_authors(names: list[str], html: str) -> list[str]:
    """trafilatura 的作者是启发式猜的，会把正文代码规范化成"人名"
    （验收：Python 文档的 set_authorizer(authorizer_callback)
    → "Set Authorizer Authorizer Callback"）。
    只保留在网页原文里能逐字找到的名字。"""
    low = html.casefold()
    return [n for n in names if n.casefold() in low]


def _doi_hint(scan: _MetaScan) -> str | None:
    for key in ("citation_doi", "dc.identifier", "dc.identifier.doi", "prism.doi"):
        for v in scan.meta.get(key, []):
            doi = normalize_doi(v)
            if doi and is_valid_doi(doi):
                return doi
    return None


def extract_web(page: FetchedPage) -> WebExtract:
    host = _host(page.final_url)
    if page.content_type == "application/pdf":
        return WebExtract(site_name=host)  # PDF 走普通入库，不在这里读
    tf = _import_trafilatura()
    html = decode_html(page.body, page.charset)
    scan = _scan(html)
    tfd = _tf_fields(tf, html, page.final_url)
    warnings: list[str] = []

    site_name = (
        scan.first("og:site_name", "citation_publisher", "dc.publisher")
        or (tfd.get("sitename") or "").strip()
        or host
    )

    # 每个来源都去站点名尾缀（不一致时不动）：og:title 也常带"| 站点名"（如 NIST）
    title = (
        strip_site_suffix(scan.first("citation_title", "og:title") or "", site_name)
        or strip_site_suffix((tfd.get("title") or "").strip(), site_name)
        or (strip_site_suffix(scan.title, site_name) if scan.title else None)
    ) or None
    if not title:
        warnings.append("未找到标题")

    authors = (
        scan.meta.get("citation_author")
        or ([scan.first("author")] if scan.first("author") else None)
        or _verbatim_authors(_split_authors(tfd.get("author")), html)
    )

    year = (
        _year_of(
            scan.first(
                "citation_publication_date",
                "citation_date",
                "article:published_time",
                "dc.date",
                "dc.date.issued",
                "datepublished",
            )
            or scan.ld_dates.get("datePublished")
        )
        or _year_of(
            scan.first("article:modified_time", "datemodified", "og:updated_time")
            or scan.ld_dates.get("dateModified")
        )
        or _year_of(tfd.get("date"))
    )

    pdf_raw = scan.first("citation_pdf_url")
    return WebExtract(
        title=title,
        authors=[a for a in authors if a],
        site_name=site_name or None,
        year=year,
        text=(tfd.get("text") or "").strip(),
        doi_hint=_doi_hint(scan),
        pdf_hint=urljoin(page.final_url, pdf_raw) if pdf_raw else None,
        warnings=warnings,
    )


def classify_fetched(page: FetchedPage, extract: WebExtract, *, min_text_chars: int) -> Route:
    """按规格 3.2 的顺序：pdf → paper_landing → too_short → webpage。"""
    if page.content_type == "application/pdf":
        return Route(kind="pdf")
    if extract.doi_hint or extract.pdf_hint:
        return Route(kind="paper_landing", doi_hint=extract.doi_hint, pdf_hint=extract.pdf_hint)
    if len(extract.text) < min_text_chars:
        return Route(kind="too_short", reason=TOO_SHORT_REASON)
    return Route(kind="webpage")
