"""综述 Markdown 子集 → docx（规格 07 第 3.4 节，LEGACY_MAP `md_to_docx`）。

纯函数，不碰库：`build_docx(markdown) -> DocxBuild`。python-docx 是可选依赖，
在函数内导入，缺失时报清楚的错误。

支持：`#`–`####`、段落、`**粗体**`、`[[citekey]]`（斜体 Consolas 9.5pt、颜色 445588）、
表格（`Light Grid Accent 1`，首行加粗）、`-`/`*` 列表、`---`、`>` 引用。
不支持（嵌套列表、有序列表、五级及以上标题、代码块、图片、脚注）：原样当段落输出并列警告。
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.wikilinks import finditer_outside_code

BODY_FONT = "微软雅黑"
BODY_SIZE_PT = 10.5
CITE_FONT = "Consolas"
CITE_SIZE_PT = 9.5
CITE_COLOR = "445588"
QUOTE_COLOR = "666666"
QUOTE_INDENT_PT = 18

_CITE_RE = re.compile(r"\[\[([^\[\]\n]+?)\]\]")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_HR_RE = re.compile(r"^\s{0,3}(?:-{3,}|\*{3,}|_{3,})\s*$")
_BULLET_RE = re.compile(r"^([-*])\s+(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")
_ORDERED_RE = re.compile(r"^\s*\d+[.)]\s+")
_FOOTNOTE_RE = re.compile(r"\[\^[^\]]+\]")
_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_CJK_RE = re.compile(r"[　-〿一-鿿＀-￯]")


class DocxBuild(BaseModel):
    """生成结果：docx 字节在 `data`，其余是读回校验时的统计。"""

    data: bytes
    paragraphs: int
    tables: int
    citekeys: list[str] = Field(default_factory=list)  # [[…]] 引用，去重、按出现顺序
    warnings: list[str] = Field(default_factory=list)


@dataclass
class _Block:
    kind: str  # heading / para / bullet / quote / hr / table
    text: str = ""
    level: int = 0
    rows: list[list[str]] = field(default_factory=list)


def _require_docx() -> Any:
    try:
        import docx
    except ImportError as e:
        raise PaperNestError(
            ErrorCode.NOT_SUPPORTED,
            "导出 docx 需要 python-docx：请运行 `uv sync --extra export`"
            "（或 `pip install python-docx`）。",
        ) from e
    return docx


# ---- 解析 ----


def _join_lines(lines: list[str]) -> str:
    """软换行合并：相邻字符有汉字时不加空格，否则加一个。"""
    out = ""
    for ln in lines:
        ln = ln.strip()
        if not out:
            out = ln
        elif _CJK_RE.search(out[-1]) or _CJK_RE.search(ln[:1]):
            out += ln
        else:
            out += " " + ln
    return out


def _split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _parse(markdown: str) -> tuple[list[_Block], list[str]]:
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[_Block] = []
    warnings: list[str] = []
    para: list[str] = []
    quote: list[str] = []

    def flush() -> None:
        if para:
            blocks.append(_Block("para", _join_lines(para)))
            para.clear()
        if quote:
            blocks.append(_Block("quote", _join_lines(quote)))
            quote.clear()

    def unsupported(no: int, what: str) -> None:
        warnings.append(f"第 {no} 行：不支持{what}，已原样作为段落输出")

    i = 0
    in_fence = False
    while i < len(lines):
        line = lines[i]
        no = i + 1
        stripped = line.strip()
        if in_fence:
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_fence = False
            else:
                blocks.append(_Block("para", line))
            i += 1
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            flush()
            in_fence = True
            unsupported(no, "代码块")
            blocks.append(_Block("para", line))
            i += 1
            continue
        if not stripped:
            flush()
            i += 1
            continue
        if _HR_RE.match(line):
            flush()
            blocks.append(_Block("hr"))
            i += 1
            continue
        m = _HEADING_RE.match(stripped)
        if m and not line.startswith((" " * 4, "\t")):
            flush()
            level = len(m.group(1))
            if level > 4:
                unsupported(no, f"{level} 级标题")
                blocks.append(_Block("para", stripped))
            else:
                blocks.append(_Block("heading", m.group(2), level))
            i += 1
            continue
        if stripped.startswith(">"):
            if para:
                flush()
            quote.append(stripped.lstrip(">").strip())
            i += 1
            continue
        if stripped.startswith("|") and i + 1 < len(lines) and _TABLE_SEP_RE.match(lines[i + 1]):
            flush()
            rows = [_split_row(stripped)]
            i += 2  # 跳过分隔行
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_split_row(lines[i]))
                i += 1
            width = max(len(r) for r in rows)
            rows = [r + [""] * (width - len(r)) for r in rows]
            blocks.append(_Block("table", rows=rows))
            continue
        bm = _BULLET_RE.match(line)  # 行首无缩进才算列表
        if bm:
            flush()
            blocks.append(_Block("bullet", bm.group(2).strip()))
            i += 1
            continue
        if re.match(r"^\s+[-*]\s+", line) and not para:
            flush()
            unsupported(no, "嵌套列表")
            blocks.append(_Block("para", stripped))
            i += 1
            continue
        if _ORDERED_RE.match(line) and not para:
            flush()
            unsupported(no, "有序列表")
            blocks.append(_Block("para", stripped))
            i += 1
            continue
        if _IMAGE_RE.search(stripped):
            unsupported(no, "图片")
        elif _FOOTNOTE_RE.search(stripped):
            unsupported(no, "脚注")
        if quote:
            flush()
        para.append(stripped)
        i += 1
    flush()
    return blocks, warnings


# ---- 生成 ----


def _set_fonts(style_or_run_font: Any, element_rpr: Any, name: str) -> None:
    from docx.oxml.ns import qn

    style_or_run_font.name = name
    rfonts = element_rpr.get_or_add_rFonts()
    for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
        if rfonts.get(qn(attr)) is not None:
            del rfonts.attrib[qn(attr)]
    rfonts.set(qn("w:eastAsia"), name)


def _setup_styles(doc: Any) -> None:
    from docx.shared import Pt

    normal = doc.styles["Normal"]
    normal.font.size = Pt(BODY_SIZE_PT)
    _set_fonts(normal.font, normal.element.get_or_add_rPr(), BODY_FONT)
    for lvl in range(1, 5):
        st = doc.styles[f"Heading {lvl}"]
        _set_fonts(st.font, st.element.get_or_add_rPr(), BODY_FONT)


def _add_runs(paragraph: Any, text: str, *, bold_all: bool = False, quote: bool = False) -> int:
    """按 `**粗体**` 与 `[[citekey]]` 切 run；返回 citekey run 数（粗体里的也算）。"""
    from docx.shared import Pt, RGBColor

    cites = 0

    def plain(t: str, bold: bool) -> None:
        if not t:
            return
        r = paragraph.add_run(t)
        r.bold = True if (bold or bold_all) else None
        if quote:
            r.italic = True
            r.font.color.rgb = RGBColor.from_string(QUOTE_COLOR)

    def emit(chunk: str, bold: bool) -> None:
        nonlocal cites
        pos = 0
        for m in finditer_outside_code(_CITE_RE, chunk):
            plain(chunk[pos : m.start()], bold)
            r = paragraph.add_run(f"[[{m.group(1).strip()}]]")
            r.italic = True
            r.font.name = CITE_FONT
            r.font.size = Pt(CITE_SIZE_PT)
            r.font.color.rgb = RGBColor.from_string(CITE_COLOR)
            if bold or bold_all:
                r.bold = True
            cites += 1
            pos = m.end()
        plain(chunk[pos:], bold)

    pos = 0
    for m in _BOLD_RE.finditer(text):
        emit(text[pos : m.start()], False)
        emit(m.group(1), True)
        pos = m.end()
    emit(text[pos:], False)
    return cites


def _hr(paragraph: Any) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    ppr = paragraph._p.get_or_add_pPr()
    bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    for k, v in (("w:val", "single"), ("w:sz", "6"), ("w:space", "1"), ("w:color", "999999")):
        bottom.set(qn(k), v)
    bdr.append(bottom)
    ppr.append(bdr)


def _extract_citekeys(markdown: str) -> list[str]:
    seen: list[str] = []
    for m in finditer_outside_code(_CITE_RE, markdown):
        ck = m.group(1).strip()
        if ck not in seen:
            seen.append(ck)
    return seen


def build_docx(markdown: str) -> DocxBuild:
    """生成 docx 并读回校验；校验不符报 `internal`（不返回半成品）。"""
    docx = _require_docx()
    from docx.shared import Pt

    blocks, warnings = _parse(markdown)
    doc = docx.Document()
    _setup_styles(doc)

    exp_paragraphs = 0
    exp_tables = 0
    exp_cites = 0
    for b in blocks:
        if b.kind == "heading":
            p = doc.add_heading(level=b.level)
            exp_cites += _add_runs(p, b.text)
            exp_paragraphs += 1
        elif b.kind == "para":
            p = doc.add_paragraph()
            exp_cites += _add_runs(p, b.text)
            exp_paragraphs += 1
        elif b.kind == "bullet":
            p = doc.add_paragraph(style="List Bullet")
            exp_cites += _add_runs(p, b.text)
            exp_paragraphs += 1
        elif b.kind == "quote":
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Pt(QUOTE_INDENT_PT)
            exp_cites += _add_runs(p, b.text, quote=True)
            exp_paragraphs += 1
        elif b.kind == "hr":
            p = doc.add_paragraph()
            _hr(p)
            exp_paragraphs += 1
        elif b.kind == "table":
            width = len(b.rows[0])
            t = doc.add_table(rows=len(b.rows), cols=width)
            t.style = "Light Grid Accent 1"
            for ri, row in enumerate(b.rows):
                for ci, cell_text in enumerate(row):
                    cell_p = t.cell(ri, ci).paragraphs[0]
                    exp_cites += _add_runs(cell_p, cell_text, bold_all=(ri == 0))
            exp_tables += 1

    buf = io.BytesIO()
    doc.save(buf)
    data = buf.getvalue()
    _verify(docx, data, exp_paragraphs, exp_tables, exp_cites)
    return DocxBuild(
        data=data,
        paragraphs=exp_paragraphs,
        tables=exp_tables,
        citekeys=_extract_citekeys(markdown),
        warnings=warnings,
    )


def _verify(docx: Any, data: bytes, paragraphs: int, tables: int, cites: int) -> None:
    """读回：段落数、表格数、citekey run 数且全为斜体。"""
    back = docx.Document(io.BytesIO(data))
    problems: list[str] = []
    if len(back.paragraphs) != paragraphs:
        problems.append(f"段落数应为 {paragraphs}，读回 {len(back.paragraphs)}")
    if len(back.tables) != tables:
        problems.append(f"表格数应为 {tables}，读回 {len(back.tables)}")
    cite_runs = []
    all_paragraphs = list(back.paragraphs)
    for t in back.tables:
        for row in t.rows:
            for cell in row.cells:
                all_paragraphs.extend(cell.paragraphs)
    for p in all_paragraphs:
        cite_runs.extend(r for r in p.runs if _CITE_RE.fullmatch(r.text))
    if len(cite_runs) != cites:
        problems.append(f"citekey run 应为 {cites} 个，读回 {len(cite_runs)}")
    not_italic = [r.text for r in cite_runs if not r.italic]
    if not_italic:
        problems.append(f"citekey run 不是斜体：{', '.join(not_italic[:5])}")
    if problems:
        raise PaperNestError(ErrorCode.INTERNAL, "生成的 docx 读回校验不符：" + "；".join(problems))
