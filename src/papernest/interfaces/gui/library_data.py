"""文献页的数据：在工作线程里读库，交给界面的是轻量的纯数据（规格 10c 第 5.2 节）。

这里不 import PySide6：读库、排序、日期格式都是纯函数，单元测试直接调。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from papernest.core.errors import PaperNestError
from papernest.core.index import PaperRow, SearchQuery
from papernest.core.note_io import RESEARCH_NOTE_HEADING, research_note_text
from papernest.interfaces.gui.text import flatten_scripts
from papernest.services import papers
from papernest.services.context import ServiceContext

# ---- 筛选 ----

_DOI = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)?(10\.\d{4,9}/\S+)$", re.I)
_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")


def doi_in(text: str) -> str | None:
    """搜索框里粘贴的是 DOI（或 doi.org 链接）时返回 DOI，否则 None。"""
    m = _DOI.match(text.strip())
    return m.group(1).rstrip(".,;") if m else None


def has_cjk(text: str) -> bool:
    return bool(_CJK.search(text))


@dataclass(frozen=True)
class ListFilter:
    text: str = ""
    tag: str | None = None
    min_rating: int | None = None
    has_note: bool = False
    top_only: bool = False
    has_pdf: bool = False
    basis_only: bool = False  # 仅题录：note_basis 为 abstract 或 metadata（规格 10e 第 8 节）
    year_from: int | None = None
    year_to: int | None = None

    def query(self, limit: int) -> SearchQuery:
        return SearchQuery(
            text=self.text.strip() or None,
            tags_any=[self.tag] if self.tag else [],
            top_journals_only=self.top_only,
            year_from=self.year_from,
            year_to=self.year_to,
            has_pdf=True if self.has_pdf else None,
            note_basis=["abstract", "metadata"] if self.basis_only else None,
            has_research_note=True if self.has_note else None,
            min_rating=self.min_rating,
            sort="added_desc",
            limit=max(limit, 1),
        )


# ---- 列表行 ----


@dataclass(frozen=True)
class RowData:
    citekey: str
    title: str  # 已平排上下标
    tags: tuple[str, ...]
    journal: str  # 缩写优先
    year: int | None
    rating: int  # 0 = 未打星
    added: str  # ISO 时间
    note: str  # 研究笔记第一段（已平排），无则空
    has_pdf: bool
    note_basis: str | None = None  # abstract | metadata；None = 全文笔记


@dataclass
class ListResult:
    rows: list[RowData]
    total: int
    library_total: int
    note_times: dict[str, str] = field(default_factory=dict)
    doi_hit: str | None = None  # 粘贴 DOI 命中的那篇


# 研究笔记摘要的缓存：citekey -> (mtime_ns, size, 摘要)。千篇库每次筛选不必重读文件
_snippets: dict[str, tuple[int, int, str]] = {}
_RN_SECTION = re.compile(
    rf"^##[ \t]+{re.escape(RESEARCH_NOTE_HEADING)}[ \t]*\n(.*?)(?=^##[ \t]|\Z)", re.M | re.S
)


def note_snippet(text: str, limit: int = 160) -> str:
    """研究笔记的一行摘要：去掉 Markdown 记号，合成一行。"""
    lines: list[str] = []
    fenced = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("```"):
            fenced = not fenced
            continue
        if fenced or not s:
            continue
        s = re.sub(r"^(#+|[-*+]|\d+[.)])\s+", "", s)
        s = re.sub(r"\[\[([^\]|]+)(?:\|([^\]]*))?\]\]", lambda m: m.group(2) or m.group(1), s)
        s = re.sub(r"[*_`]+", "", s)
        lines.append(s)
        if sum(len(x) for x in lines) > limit:
            break
    return flatten_scripts(" ".join(lines))[:limit]


def _snippet_for(path: Path, citekey: str) -> str:
    try:
        st = path.stat()
    except OSError:
        return ""
    hit = _snippets.get(citekey)
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return hit[2]
    try:
        text = path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
    except (OSError, UnicodeDecodeError):
        return ""
    m = _RN_SECTION.search(text)
    snip = note_snippet(m.group(1)) if m else ""
    _snippets[citekey] = (st.st_mtime_ns, st.st_size, snip)
    return snip


SHORT_NAME = 14


def journal_short(ctx: ServiceContext, name: str | None) -> str:
    """列表里的期刊：ISO 缩写优先；短名原样；长名退到词表缩写（citekey 中段）。"""
    if not name:
        return ""
    entry = ctx.vocab.journal(name)
    if entry is None:
        return name
    if entry.iso_abbr:
        return entry.iso_abbr
    return entry.name if len(entry.name) <= SHORT_NAME else entry.abbr


def _row(ctx: ServiceContext, r: PaperRow) -> RowData:
    note = _snippet_for(ctx.library.note_path(r.citekey), r.citekey) if r.has_research_note else ""
    return RowData(
        citekey=r.citekey,
        title=flatten_scripts(r.title),
        tags=tuple(r.tags),
        journal=journal_short(ctx, r.journal),
        year=r.year,
        rating=r.rating or 0,
        added=r.added,
        note=note,
        has_pdf=r.has_pdf,
        note_basis=r.note_basis,
    )


def load_rows(ctx: ServiceContext, flt: ListFilter) -> ListResult:
    """按筛选取全部命中行（排序在界面内存里做）。粘贴 DOI 时直接定位那篇。"""
    ctx.reload_vocab_if_changed()
    ctx.index.sync()
    doi = doi_in(flt.text)
    note_times = ctx.state.research_meta()
    if doi:
        hits = ctx.index.find_by_doi(doi)
        rows = [r for ck in hits if (r := ctx.index.get(ck)) is not None]
        library_total = ctx.index.search(SearchQuery(limit=1)).library_total
        return ListResult(
            rows=[_row(ctx, r) for r in rows],
            total=len(rows),
            library_total=library_total,
            note_times=note_times,
            doi_hit=rows[0].citekey if rows else None,
        )
    library_total = ctx.index.search(SearchQuery(limit=1)).library_total
    res = papers.list_papers(ctx, flt.query(library_total))
    return ListResult(
        rows=[_row(ctx, r) for r in res.items],
        total=res.total,
        library_total=res.library_total,
        note_times=note_times,
    )


# ---- 排序（内存里，含"研究笔记最近修改"联表）----

SORT_KEYS = ("title", "journal", "year", "rating", "added", "note")
# 第一次点某列时的方向：数字与时间从大到小，文字从 A 到 Z
DEFAULT_DESC = {"title": False, "journal": False, "year": True, "rating": True, "added": True}
DEFAULT_DESC["note"] = True


def sort_rows(
    rows: list[RowData], key: str, desc: bool, note_times: dict[str, str] | None = None
) -> list[RowData]:
    """稳定排序；空值（无年份、未打星、无研究笔记）不论正反都排在最后。"""
    times = note_times or {}

    def value(r: RowData) -> object:
        if key == "title":
            return r.title.casefold()
        if key == "journal":
            return r.journal.casefold()
        if key == "year":
            return r.year
        if key == "rating":
            return r.rating or None
        if key == "note":
            return times.get(r.citekey)
        return r.added

    base = sorted(rows, key=lambda r: r.added, reverse=True)  # 同值时新入库在前
    present = [r for r in base if value(r) not in (None, "")]
    missing = [r for r in base if value(r) in (None, "")]
    present.sort(key=value, reverse=desc)  # type: ignore[arg-type]
    return present + missing


# ---- 日期 ----


def added_label(iso: str, today: date | None = None) -> str:
    """入库列：今天、昨天、本年 MM-DD、更早 YY-MM-DD。"""
    try:
        d = datetime.fromisoformat(iso).date()
    except ValueError:
        return iso[:10]
    t = today or date.today()
    delta = (t - d).days
    if delta == 0:
        return "今天"
    if delta == 1:
        return "昨天"
    if d.year == t.year:
        return d.strftime("%m-%d")
    return d.strftime("%y-%m-%d")


def note_date_label(iso: str | None, today: date | None = None) -> str:
    """研究笔记块右上角的修改日期："12 月 8 日"，跨年加年份。"""
    if not iso:
        return ""
    try:
        d = datetime.fromisoformat(iso).date()
    except ValueError:
        return ""
    t = today or date.today()
    if d == t:
        return "今天"
    if d.year == t.year:
        return f"{d.month} 月 {d.day} 日"
    return f"{d.year} 年 {d.month} 月 {d.day} 日"


# ---- 标签 ----


@dataclass(frozen=True)
class TagInfo:
    name: str
    count: int
    color: str | None  # state 里存的色点色
    unreviewed: bool = False


def load_tags(ctx: ServiceContext) -> list[TagInfo]:
    """侧栏标签：在用的按篇数降序，词表里有但没人用的排在最后。"""
    ctx.reload_vocab_if_changed()
    ctx.index.sync()
    counts = {str(f.value): f.count for f in papers.facets(ctx, SearchQuery()).tags}
    colors = ctx.state.tag_colors()
    unreviewed = {t.name for t in ctx.vocab.tags if t.unreviewed}
    names = set(counts) | {t.name for t in ctx.vocab.tags}
    out = [TagInfo(n, counts.get(n, 0), colors.get(n), n in unreviewed) for n in names]
    out.sort(key=lambda t: (-t.count, t.name.casefold()))
    return out


# ---- 详情 ----

# 结论块用的小节；研究笔记单独成块；其余按笔记顺序
KEY_SECTION = "summary"


@dataclass(frozen=True)
class DetailSection:
    heading: str
    content: str  # Markdown 原文（显示前再转换）


@dataclass
class DetailData:
    citekey: str
    title: str
    tags: list[str]
    meta: str  # 期刊 年份, 卷(期), 页 · 作者 · citekey
    rating: int
    key: str  # 结论块文字（已平排）
    research_note: str
    research_date: str  # 已格式化
    facts: list[tuple[str, str]]  # 类型、方法、表征、体系
    sections: list[DetailSection]
    has_main: bool
    si_count: int
    is_cjk_title: bool
    main_kind: str = ""  # pdf | html | other | ""（没有主文件）
    si_names: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)  # 笔记 related 里仍在库中的 citekey
    note_basis: str | None = None  # abstract | metadata；None = 全文笔记
    has_doi: bool = False
    entry_type: str = "article"


TYPE_LABELS = {
    "experimental": "实验",
    "computational": "计算",
    "combined": "计算+实验",
    "review": "综述",
    "perspective": "观点",
    "other": "其他",
}


def _authors(authors: list[str]) -> str:
    if len(authors) <= 4:
        return ", ".join(authors)
    return ", ".join(authors[:4]) + f" 等 {len(authors)} 人"


def detail_meta(
    journal: str | None,
    year: int | None,
    volume: str | None,
    issue: str | None,
    pages: str | None,
    authors: list[str],
    citekey: str,
) -> str:
    head = " ".join(x for x in (journal or "", str(year) if year else "") if x)
    vol = ""
    if volume:
        vol = volume + (f"({issue})" if issue else "")
    elif issue:
        vol = f"({issue})"
    if pages:
        vol = f"{vol}, {pages}" if vol else pages
    first = ", ".join(x for x in (head, vol) if x)
    parts = [x for x in (first, _authors(authors), citekey) if x]
    return " · ".join(parts)


def load_detail(ctx: ServiceContext, citekey: str) -> DetailData:
    d = papers.show_paper(ctx, citekey)
    p = d.paper
    entry = ctx.vocab.journal(p.journal)
    journal = (entry.iso_abbr or entry.name) if entry else p.journal
    rn = research_note_text(d)
    key = ""
    rest: list[DetailSection] = []
    for s in d.sections:
        if s.id == KEY_SECTION:
            key = s.content
            continue
        if s.id is None and s.heading == RESEARCH_NOTE_HEADING:
            continue
        if not s.heading or not s.content.strip():
            continue
        rest.append(DetailSection(s.heading, flatten_scripts(s.content)))
    type_label = TYPE_LABELS.get(p.type.value, p.type.value) if p.type else ""
    chars = list(p.characterization) + list(p.characterization_unmapped)
    facts = [
        ("类型", type_label or "—"),
        ("方法", flatten_scripts(p.methods) or "—"),
        ("表征", "；".join(chars) or "—"),
        ("体系", flatten_scripts(p.system) or "—"),
    ]
    title = flatten_scripts(p.title)
    return DetailData(
        citekey=p.citekey,
        title=title,
        tags=list(p.tags),
        meta=flatten_scripts(
            detail_meta(
                journal or p.journal, p.year, p.volume, p.issue, p.pages, p.authors, p.citekey
            )
        ),
        rating=p.rating or 0,
        key=flatten_scripts(" ".join(line.strip() for line in key.splitlines() if line.strip())),
        research_note=flatten_scripts(rn),
        research_date=note_date_label(ctx.state.research_meta().get(citekey)),
        facts=facts,
        sections=rest,
        has_main=d.main_file is not None,
        si_count=len(d.si_files),
        is_cjk_title=has_cjk(title),
        main_kind=_main_kind(d.main_file),
        si_names=[Path(str(f)).name for f in d.si_files],
        related=[ck for ck in p.related if _in_library(ctx, ck)],
        note_basis=p.note_basis,
        has_doi=bool(p.doi),
        entry_type=str(getattr(p.entry_type, "value", p.entry_type)),
    )


def _in_library(ctx: ServiceContext, citekey: str) -> bool:
    try:
        return ctx.library.note_path(citekey).is_file()
    except PaperNestError:
        return False


def _main_kind(main: object) -> str:
    if main is None:
        return ""
    suffix = Path(str(main)).suffix.lower()
    return {".pdf": "pdf", ".html": "html", ".htm": "html"}.get(suffix, "other")


# ---- 只有题录的条目（规格 10e 第 8 节） ----

BASIS_BANNER = {"abstract": "仅据摘要，未读全文", "metadata": "只有题录，还没有笔记"}


def find_rewrite_review(ctx: ServiceContext, citekey: str) -> str | None:
    """这篇条目开着的 `fulltext_rewrite` 审核的 id；没有返回 None。"""
    for it in ctx.state.review_list("open", kind="fulltext_rewrite"):
        if it.payload.get("citekey") == citekey:
            return it.id
    return None
