"""导出物生成（规格 07 第 6 节，无 LLM）。

除"导出文件夹"外一律只写 `exports/`，可覆盖同名导出物，不改真源。
导出文件夹要写库外目录：仍然走 `Library.atomic_write`（它不限定库内路径），
先读入字节再写出，保证目标文件不会出现半截内容；只复制，从不移动源文件。
"""

from __future__ import annotations

import io
import logging
import re
import unicodedata
from collections.abc import Iterable, Sequence
from datetime import date
from pathlib import Path
from typing import NotRequired, TypedDict

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.index import PaperRow
from papernest.core.note_io import dump_note, read_note
from papernest.services.context import ServiceContext
from papernest.services.papers import PaperSelection, select_papers

_log = logging.getLogger(__name__)

_NAME_RE = re.compile(r"^[\w][\w\-. ]{0,79}$")
_TOKEN_RE = re.compile(r"https?://\S+|[A-Za-z0-9][A-Za-z0-9\-_.+/]*|.", re.DOTALL)
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_XLSX_MAX_WIDTH = 60


def exports_dir(ctx: ServiceContext) -> Path:
    return ctx.library.root / "exports"


def _out_path(ctx: ServiceContext, name: str | None, default: str, suffix: str) -> Path:
    stem = default if name is None else name
    if not _NAME_RE.fullmatch(stem) or stem.endswith(".") or ".." in stem:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"导出名不合法：{stem!r}（不能含路径分隔符）",
            {"name": name},
        )
    return exports_dir(ctx) / f"{stem}{suffix}"


def _rows_or_fail(ctx: ServiceContext, sel: PaperSelection) -> list[PaperRow]:
    rows = select_papers(ctx, sel)
    if sel.citekeys:
        found = {r.citekey for r in rows}
        for ck in sel.citekeys:
            if ck not in found:
                _log.warning("导出跳过：找不到或不符合其他条件的文献 %s", ck)
    if not rows:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "没有符合条件的文献可导出")
    return rows


# ---- BibTeX ----

_BIB_ESCAPES = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}


def bib_escape(s: str) -> str:
    return "".join(_BIB_ESCAPES.get(c, c) for c in s)


# 规格 10 第 0.1 节映射表：entry_type → (BibTeX 类型, 出处字段名)；未知值按 article 处理
_BIB_MAP = {
    "article": ("article", "journal"),
    "review": ("article", "journal"),
    "conference": ("inproceedings", "booktitle"),
    "preprint": ("misc", "howpublished"),
    "chapter": ("incollection", "booktitle"),
    "book": ("book", "publisher"),
    "thesis": ("phdthesis", "school"),
    "webpage": ("misc", "howpublished"),
    "other": ("misc", "howpublished"),
}
# entry_type → (RIS TY, 出处标签)
_RIS_MAP = {
    "article": ("JOUR", "JO"),
    "review": ("JOUR", "JO"),
    "conference": ("CPAPER", "T2"),
    "preprint": ("UNPB", "T2"),
    "chapter": ("CHAP", "T2"),
    "book": ("BOOK", "PB"),
    "thesis": ("THES", "PB"),
    "webpage": ("ELEC", "T2"),
    "other": ("GEN", "T2"),
}


# ---- 作者姓名拆分（RIS 用；Word 引用渲染复用） ----


class CslName(TypedDict):
    """CSL-JSON 姓名；`literal` 与 family/given 互斥。"""

    family: NotRequired[str]
    given: NotRequired[str]
    suffix: NotRequired[str]
    literal: NotRequired[str]


# 姓前的小写助词；"Ben Yehuda" 这类首字母大写的复姓无法判断，不处理。
_PARTICLES = frozenset(
    {"van", "von", "der", "den", "de", "del", "della", "di", "da", "du", "la", "le"}
    | {"dos", "das", "ten", "ter", "bin", "al"}
)
_NAME_SUFFIXES = frozenset({"jr.", "sr.", "ii", "iii", "iv"})
_ORG_RE = re.compile(
    r"\b(and|university|consortium|group|institute|laboratory|collaboration)\b", re.IGNORECASE
)


def has_cjk(s: str) -> bool:
    for c in s:
        if unicodedata.name(c, "").startswith(("CJK", "HIRAGANA", "KATAKANA", "HANGUL")):
            return True
    return False


def split_person_name(full: str) -> CslName:
    """把"名 姓"全名串拆成 CSL 姓名（DATA_MODEL 3.2 只存显示串，没有结构化姓名）。

    为什么用启发式：EndNote 实测把 `AU  - Junhua Wang` 导成姓 "Junhua"，所以取末词为姓，
    向前并入小写助词；中文、单词、机构名无法可靠拆分，整串作 literal。已含逗号的按
    "姓, 名" 理解。
    """
    name = " ".join(full.split())
    head, sep, tail = name.rpartition(",")
    if sep and "," not in head and tail.strip().lower() in _NAME_SUFFIXES:
        # "John Smith, Jr." 的逗号只是隔开后缀，不是"姓, 名"
        name = f"{head.strip()} {tail.strip()}"
    if "," in name:
        family, _, rest = name.partition(",")
        parts = [p.strip() for p in rest.split(",")]
        out: CslName = {"family": family.strip(), "given": parts[0]}
        if len(parts) > 1 and parts[1]:
            out["suffix"] = parts[1]
        return out
    if has_cjk(name) or _ORG_RE.search(name):
        return {"literal": name}
    tokens = name.split()
    suffix = ""
    if len(tokens) >= 2 and tokens[-1].lower() in _NAME_SUFFIXES:
        suffix = tokens.pop()
    if len(tokens) < 2:
        return {"literal": name}
    start = len(tokens) - 1
    while start > 1 and tokens[start - 1] in _PARTICLES:
        start -= 1
    result: CslName = {"family": " ".join(tokens[start:]), "given": " ".join(tokens[:start])}
    if suffix:
        result["suffix"] = suffix
    return result


def ris_author(full: str) -> str:
    n = split_person_name(full)
    if "literal" in n:
        return n["literal"]
    out = f"{n.get('family', '')}, {n.get('given', '')}"
    return f"{out}, {n['suffix']}" if "suffix" in n else out


def _bib_author(name: str) -> str:
    esc = bib_escape(name.strip())
    # 含 and 的单个名字（机构名等）整体加花括号，避免被拆成两位作者
    return "{" + esc + "}" if re.search(r"\band\b", esc) else esc


def render_bib_entry(r: PaperRow, *, abstract: str | None = None) -> str:
    kind, venue_key = _BIB_MAP.get(r.entry_type, _BIB_MAP["article"])
    fields: list[tuple[str, str]] = [("title", "{" + bib_escape(r.title) + "}")]
    if r.authors:
        fields.append(("author", " and ".join(_bib_author(a) for a in r.authors if a.strip())))
    if r.journal:
        fields.append((venue_key, bib_escape(r.journal)))
    if r.year is not None:
        fields.append(("year", str(r.year)))
    if r.volume:
        fields.append(("volume", bib_escape(r.volume)))
    if r.issue:
        fields.append(("number", bib_escape(r.issue)))
    if r.pages:
        fields.append(("pages", bib_escape(r.pages)))
    # DOI 与网址都不转义：样式按原样输出这两个字段（url/doi 宏），转义反而写坏 `_`、`%`；
    # EndNote 回导也会把 `\_` 原样读进 DOI（10e 验收发现）
    if r.doi:
        fields.append(("doi", r.doi))
    if r.url:
        fields.append(("url", r.url))
    if r.accessed:
        fields.append(("urldate", r.accessed))
    if abstract:
        fields.append(("abstract", bib_escape(" ".join(abstract.split()))))
    body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields)
    return f"@{kind}{{{r.citekey},\n{body}\n}}\n"


def export_bib(ctx: ServiceContext, sel: PaperSelection, name: str | None = None) -> Path:
    """标题写成 `{{...}}` 以保大小写；作者来自 Paper.authors（"名 姓"全名）。"""
    rows = _rows_or_fail(ctx, sel)
    path = _out_path(ctx, name, "library", ".bib")
    ctx.library.atomic_write(path, "\n".join(render_bib_entry(r) for r in rows))
    return path


# ---- RIS ----


def render_ris_entry(r: PaperRow, *, abstract: str | None = None, citekey_note: bool = True) -> str:
    """`abstract` 只给查新候选导出用（PaperRow 不存摘要）；候选没有 citekey 时不写 N1。"""
    ris_type, venue_tag = _RIS_MAP.get(r.entry_type, _RIS_MAP["article"])
    lines = [f"TY  - {ris_type}"]
    lines += [f"AU  - {ris_author(a)}" for a in r.authors if a.strip()]
    lines.append(f"TI  - {r.title}")
    if r.journal:
        lines.append(f"{venue_tag}  - {r.journal}")
    if r.volume:
        lines.append(f"VL  - {r.volume}")
    if r.issue:
        lines.append(f"IS  - {r.issue}")
    if r.pages:
        parts = re.split(r"\s*[-–—]+\s*", r.pages.strip(), maxsplit=1)
        lines.append(f"SP  - {parts[0]}")
        if len(parts) == 2 and parts[1]:
            lines.append(f"EP  - {parts[1]}")
    if r.year is not None:
        lines.append(f"PY  - {r.year}")
    if r.doi:
        lines.append(f"DO  - {r.doi}")
        lines.append(f"UR  - https://doi.org/{r.doi}")
    if r.url:
        lines.append(f"UR  - {r.url}")
    if r.accessed:
        lines.append(f"Y2  - {r.accessed.replace('-', '/')}")
    if abstract:
        lines.append(f"AB  - {' '.join(abstract.split())}")
    if citekey_note:
        lines.append(f"N1  - citekey: {r.citekey}")
    lines.append("ER  - ")
    return "\n".join(lines) + "\n"


def export_ris(ctx: ServiceContext, sel: PaperSelection, name: str | None = None) -> Path:
    rows = _rows_or_fail(ctx, sel)
    path = _out_path(ctx, name, "library", ".ris")
    ctx.library.atomic_write(path, "\n".join(render_ris_entry(r) for r in rows))
    return path


# ---- 导出文件夹 ----


class FolderItem(BaseModel):
    citekey: str
    kind: str  # "main" | "readable"
    source: Path | None = None  # readable 由笔记即时生成，无源文件
    target: Path


class ExportFolderPlan(BaseModel):
    dest: Path
    items: list[FolderItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    no_pdf: int = 0  # 没有主文件的篇数（只有题录的条目照常出可读笔记，只计数、不报缺文件）


def _check_dest(ctx: ServiceContext, dest: Path) -> Path:
    root = ctx.library.root.resolve()
    d = Path(dest).resolve()
    if d.is_file():
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"目标不是文件夹：{dest}", {"dest": str(dest)}
        )
    inside = d == root or root in d.parents
    if inside:
        ex = exports_dir(ctx).resolve()
        if not (d == ex or ex in d.parents):
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                "目标文件夹必须在库外，或位于库的 exports/ 之下",
                {"dest": str(dest)},
            )
    return d


def plan_export_folder(ctx: ServiceContext, sel: PaperSelection, dest: Path) -> ExportFolderPlan:
    """把选中文献的主文件与可读笔记复制到 dest（只预览，不写）。"""
    if sel.is_empty():
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, "导出文件夹必须给出至少一个筛选条件（防止误导出全库）"
        )
    d = _check_dest(ctx, dest)
    plan = ExportFolderPlan(dest=d)
    for r in select_papers(ctx, sel):
        main = ctx.library.main_file(r.citekey)
        if main is None:
            plan.no_pdf += 1
            if r.note_basis is None:  # 题录条目本来就没有 PDF，不算缺文件
                plan.warnings.append(f"{r.citekey}：缺少主文件，已跳过")
        else:
            plan.items.append(
                FolderItem(citekey=r.citekey, kind="main", source=main, target=d / main.name)
            )
        if ctx.library.note_path(r.citekey).is_file():
            plan.items.append(
                FolderItem(citekey=r.citekey, kind="readable", target=d / f"{r.citekey}.md")
            )
        else:
            plan.warnings.append(f"{r.citekey}：缺少笔记，已跳过可读笔记")
    if plan.no_pdf:
        plan.warnings.append(f"{plan.no_pdf} 篇没有 PDF")
    return plan


def apply_export_folder(ctx: ServiceContext, plan: ExportFolderPlan) -> list[Path]:
    written: list[Path] = []
    for it in plan.items:
        if it.kind == "main":
            if it.source is None or not it.source.is_file():
                plan.warnings.append(f"{it.citekey}：主文件已不存在，已跳过")
                continue
            ctx.library.atomic_write(it.target, it.source.read_bytes())
        else:
            ctx.library.atomic_write(it.target, _readable_text(ctx, it.citekey))
        written.append(it.target)
    return written


# ---- 可读笔记 ----


def wrap_line(line: str, width: int) -> list[str]:
    """按字符数折行；英文/数字 token 不拆，超宽 token 独占一行，续行去行首空格。"""
    if len(line) <= width:
        return [line]
    out: list[str] = []
    cur = ""
    for tok in _TOKEN_RE.findall(line):
        if cur and len(cur) + len(tok) > width:
            out.append(cur.rstrip())
            cur = ""
            if tok.isspace():
                continue
        if not cur and out and tok.isspace():
            continue
        cur += tok
    if cur.strip():
        out.append(cur.rstrip())
    return out or [line]


def make_readable(text: str, width: int) -> str:
    """frontmatter（按结构化解析的边界，首个单独成行的 `---` 为止）、标题、空行与代码围栏不折。"""
    lines = text.split("\n")
    end = 0
    if lines and lines[0].rstrip() == "---":
        for i in range(1, len(lines)):
            if lines[i].rstrip() == "---":
                end = i + 1
                break
    out = lines[:end]
    fence: str | None = None
    for line in lines[end:]:
        m = _FENCE_RE.match(line)
        if fence is None and m:
            fence = m.group(1)[0]
            out.append(line)
        elif fence is not None:
            if m and m.group(1)[0] == fence:
                fence = None
            out.append(line)
        elif not line.strip() or line.startswith("#"):
            out.append(line)
        else:
            out.extend(wrap_line(line, width))
    return "\n".join(out)


_BASIS_BANNER = {"abstract": "> 仅据摘要，未读全文", "metadata": "> 只有题录，还没有笔记"}


def _readable_text(ctx: ServiceContext, citekey: str) -> str:
    note = read_note(ctx.library.note_path(citekey), ctx.library.config.note.sections)
    text = dump_note(note)
    banner = _BASIS_BANNER.get(note.paper.note_basis or "")
    if banner:
        # 横幅放在 frontmatter 之后、第一个小节之前（正文本身没有一级标题）
        lines = text.split("\n")
        for i in range(1, len(lines)):
            if lines[i].rstrip() == "---":
                lines[i + 1 : i + 1] = ["", banner]
                break
        text = "\n".join(lines)
    return make_readable(text, ctx.library.config.note.readable_wrap)


def export_readable(ctx: ServiceContext, sel: PaperSelection) -> list[Path]:
    out: list[Path] = []
    for r in select_papers(ctx, sel):
        path = exports_dir(ctx) / "readable" / f"{r.citekey}.md"
        ctx.library.atomic_write(path, _readable_text(ctx, r.citekey))
        out.append(path)
    return out


# ---- INDEX 与 KEYWORDS ----


def _cell(s: str) -> str:
    return " ".join(s.replace("|", r"\|").split())


def _si_mark(ctx: ServiceContext, citekey: str) -> str:
    marks: set[str] = set()
    for p in ctx.library.si_files(citekey):
        ext = p.suffix.lower()
        if ext == ".pdf":
            marks.add("PDF")
        elif ext in (".doc", ".docx"):
            marks.add("Word")
    return "+".join(sorted(marks))


def export_index(ctx: ServiceContext) -> Path:
    rows = select_papers(ctx, PaperSelection())
    lines = [
        "# 文献索引",
        "",
        f"共 {len(rows)} 篇",
        "",
        "| citekey | 年份 | 标题 | 标签 | 状态 | SI |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        year = "" if r.year is None else str(r.year)
        tags = ", ".join(r.tags)
        lines.append(
            f"| {_cell(r.citekey)} | {year} | {_cell(r.title)} | {_cell(tags)} | "
            f"{r.status} | {_si_mark(ctx, r.citekey)} |"
        )
    path = exports_dir(ctx) / "INDEX.md"
    ctx.library.atomic_write(path, "\n".join(lines) + "\n")
    return path


def _count_terms(rows: list[PaperRow], pick: str) -> list[tuple[str, list[str]]]:
    by_term: dict[str, set[str]] = {}
    for r in rows:
        for t in getattr(r, pick):
            by_term.setdefault(t, set()).add(r.citekey)
    # 次数降序，同次数按字典序；citekey 列表也排序，输出稳定
    return sorted(((t, sorted(c)) for t, c in by_term.items()), key=lambda x: (-len(x[1]), x[0]))


def export_keywords(ctx: ServiceContext) -> Path:
    rows = select_papers(ctx, PaperSelection())
    sections = [
        ("受控标签", _count_terms(rows, "tags")),
        ("自由关键词", _count_terms(rows, "keywords")),
        ("表征方法", _count_terms(rows, "characterization")),
    ]
    head = "；".join(f"{title} {len(items)} 个" for title, items in sections)
    lines = ["# 关键词索引", "", f"更新日期：{date.today().isoformat()}　{head}", ""]
    for title, items in sections:
        lines += [f"## {title}", ""]
        if not items:
            lines.append("（暂无）")
        for term, cks in items:
            lines.append(f"- **{term}** ({len(cks)}) — {', '.join(cks)}")
        lines.append("")
    path = exports_dir(ctx) / "KEYWORDS.md"
    ctx.library.atomic_write(path, "\n".join(lines))
    return path


# ---- xlsx ----

_XLSX_HEADERS = [
    "citekey", "标题", "作者", "期刊", "年份", "DOI", "类型", "体系",
    "tags", "keywords", "status", "rating",
]  # fmt: skip


def _display_width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def write_xlsx_table(
    ctx: ServiceContext,
    path: Path,
    sheet: str,
    headers: Sequence[str],
    rows: Iterable[Sequence[str | int]],
    widths: Sequence[int] | None = None,
) -> None:
    """单表 xlsx 的公共写法：首行表头并冻结，`widths` 缺省按内容自适应；经 atomic_write 落盘。"""
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = sheet
    table: list[list[str | int]] = [list(headers), *(list(r) for r in rows)]
    for row in table:
        ws.append(row)
    ws.freeze_panes = "A2"
    for i in range(len(headers)):
        width = (
            widths[i]
            if widths is not None
            else min(max(_display_width(str(row[i])) for row in table) + 2, _XLSX_MAX_WIDTH)
        )
        ws.column_dimensions[get_column_letter(i + 1)].width = width
    buf = io.BytesIO()
    wb.save(buf)
    ctx.library.atomic_write(path, buf.getvalue())


def export_xlsx(ctx: ServiceContext, sel: PaperSelection, name: str | None = None) -> Path:
    rows = _rows_or_fail(ctx, sel)
    path = _out_path(ctx, name, "library", ".xlsx")
    table: list[list[str | int]] = [
        [
            r.citekey,
            r.title,
            "; ".join(r.authors),
            r.journal or "",
            r.year if r.year is not None else "",
            r.doi or "",
            r.type or "",
            r.system,
            "; ".join(r.tags),
            "; ".join(r.keywords),
            r.status,
            r.rating if r.rating is not None else "",
        ]
        for r in rows
    ]
    write_xlsx_table(ctx, path, "文献", _XLSX_HEADERS, table)
    return path
