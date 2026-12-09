"""CSL 渲染（规格 10 第 3 节）：citeproc-py → Runs。纯函数，不碰 COM。"""

from __future__ import annotations

import logging
import re
import warnings
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from papernest.core.errors import ErrorCode, PaperNestError

log = logging.getLogger(__name__)

BUILTIN_DIR = Path(__file__).resolve().parents[2] / "word_styles"
_CSL_NS = "{http://purl.org/net/xbiblio/csl}"

# id → 显示名（规格 3.1 表）；类别从 CSL 的 citation-format 读，不在这里写死
BUILTIN_NAMES: dict[str, str] = {
    "american-chemical-society": "ACS",
    "nature": "Nature",
    "angewandte-chemie": "Angewandte / Wiley-VCH",
    "elsevier-with-titles": "Elsevier（带标题）",
    "ieee": "IEEE",
    "china-national-standard-gb-t-7714-2015-numeric": "GB/T 7714—2015 顺序编码",
    "china-national-standard-gb-t-7714-2015-author-date": "GB/T 7714—2015 著者-出版年",
    "apa": "APA 7",
}


@dataclass(frozen=True)
class Run:
    text: str
    italic: bool = False
    bold: bool = False
    superscript: bool = False
    subscript: bool = False
    small_caps: bool = False

    def _fmt(self) -> tuple[bool, bool, bool, bool, bool]:
        return (self.italic, self.bold, self.superscript, self.subscript, self.small_caps)


Runs = list[Run]


@dataclass(frozen=True)
class Rendered:
    citations: list[Runs]
    bibliography: list[Runs]
    style_kind: str  # numeric | author-date | other


@dataclass(frozen=True)
class StyleInfo:
    id: str
    name: str
    kind: str
    builtin: bool
    available: bool
    error: str | None = None


# ---- HTML → Runs ----


class _RunParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.runs: Runs = []
        self._stack: list[str | None] = []  # 每个开标签对应的格式名；未知标签为 None
        self.unknown: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        fmt: str | None = None
        if tag in ("i", "em"):
            fmt = "italic"
        elif tag in ("b", "strong"):
            fmt = "bold"
        elif tag == "sup":
            fmt = "superscript"
        elif tag == "sub":
            fmt = "subscript"
        elif tag == "span":
            style = dict(attrs).get("style") or ""
            if "small-caps" in style.replace(" ", ""):
                fmt = "small_caps"
        if fmt is None:
            self.unknown.add(tag)
        self._stack.append(fmt)

    def handle_endtag(self, tag: str) -> None:
        if self._stack:
            self._stack.pop()

    def handle_data(self, data: str) -> None:
        if not data:
            return
        active = {f for f in self._stack if f}
        self.runs.append(Run(data, **{f: True for f in active}))


def _merge(runs: Runs) -> Runs:
    out: Runs = []
    for r in runs:
        if not r.text:
            continue
        if out and out[-1]._fmt() == r._fmt():
            out[-1] = replace(out[-1], text=out[-1].text + r.text)
        else:
            out.append(r)
    return out


def html_to_runs(html: str) -> Runs:
    """解析 citeproc-py html formatter 的有限标签集；其余标签只丢标记、保文字并写警告。"""
    p = _RunParser()
    p.feed(str(html))
    p.close()
    if p.unknown:
        log.warning("CSL 输出含未识别的标签 %s，已按纯文本处理", sorted(p.unknown))
    return _merge(p.runs)


_LABEL_RE = re.compile(r"^[(\[]?(\d+)[)\].]?")


def separate_label(runs: Runs, number: int) -> Runs:
    """局部处理 1（规格 3.4）：编号标签与正文之间补一个空格。

    citeproc-py 不实现 CSL 的 second-field-align，标签（"[1]"、"1."、"(1)"）与正文直接连在一起
    （"[1]A. Berg"）。只在样式声明了 second-field-align 且开头恰是本条编号时才补，与具体样式无关。
    """
    if not runs:
        return runs
    m = _LABEL_RE.match(runs[0].text)
    if not m or int(m.group(1)) != number:
        return runs
    first = runs[0]
    head, tail = first.text[: m.end()], first.text[m.end() :]
    if tail.startswith(" "):
        return runs
    return [replace(first, text=head + " " + tail), *runs[1:]] if tail else _gap_after(runs)


def _gap_after(runs: Runs) -> Runs:
    """标签单独占满第一个 run（如 "[1]" 后接斜体正文）：把空格补在标签末尾。"""
    first = runs[0]
    return [replace(first, text=first.text + " "), *runs[1:]]


_DOUBLE_DOT_RE = re.compile(r"(?<![.\s])\.\.(?!\.)")
_QUOTE_PUNCT_RE = re.compile("”([.,])")


def fix_punctuation(runs: Runs, *, punctuation_in_quote: bool) -> Runs:
    """局部处理 2、3（规格 3.4）：均与样式无关，是 citeproc-py 缺失的通用排版规则。

    2. 去掉相邻两个句点（"et al." 后样式再加 "."，或缩写以 "." 结尾后又接 "."）。只处理恰好
       两个点；省略号（". . ."、三个点）不动。两点可跨 run（斜体 *et al.* 后接 "."）。
    3. CSL 区域选项 punctuation-in-quote 为真（en-US 默认）时，句点与逗号移到右引号内：
       `”,` 改成 `,”`。citeproc-py 读了该选项但不实现。
    """
    out: Runs = []
    for r in runs:
        t = r.text
        if out and t.startswith(".") and not t.startswith(".."):
            prev = out[-1].text
            if prev.endswith(".") and not prev.endswith(".."):
                t = t[1:]
        out.append(replace(r, text=t))
    out = [replace(r, text=_DOUBLE_DOT_RE.sub(".", r.text)) for r in out]
    if punctuation_in_quote:
        out = [replace(r, text=_QUOTE_PUNCT_RE.sub(r"\1”", r.text)) for r in out]
    return _merge(out)


def runs_text(runs: Sequence[Run]) -> str:
    return "".join(r.text for r in runs)


# ---- 样式列表 ----


def _style_error(message: str, **details: Any) -> PaperNestError:
    return PaperNestError(ErrorCode.INVALID_ARGUMENT, message, details)


def _probe(path: Path) -> tuple[str, str]:
    """只读 XML 头部：（标题, 类别）。坏 XML 抛 ET.ParseError。"""
    root = ET.parse(path).getroot()
    if root.tag != f"{_CSL_NS}style":
        raise ValueError("根元素不是 CSL <style>")
    info = root.find(f"{_CSL_NS}info")
    title = ""
    kind = "other"
    if info is not None:
        t = info.find(f"{_CSL_NS}title")
        title = (t.text or "").strip() if t is not None else ""
        for cat in info.findall(f"{_CSL_NS}category"):
            fmt = cat.get("citation-format")
            if fmt == "numeric":
                kind = "numeric"
            elif fmt == "author-date":
                kind = "author-date"
    return title, kind


def _load_style(path: Path) -> Any:
    from citeproc import CitationStylesStyle

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return CitationStylesStyle(str(path), validate=False)


def _csl_files(directory: Path | None) -> dict[str, Path]:
    if directory is None or not directory.is_dir():
        return {}
    return {p.stem: p for p in sorted(directory.glob("*.csl"))}


def style_paths(csl_dir: Path | None = None) -> dict[str, tuple[Path, bool]]:
    """id → (文件, 是否内置)；用户目录同名优先。"""
    out = {k: (v, True) for k, v in _csl_files(BUILTIN_DIR).items()}
    for k, v in _csl_files(csl_dir).items():
        out[k] = (v, False)
    return out


def list_styles(csl_dir: Path | None = None) -> list[StyleInfo]:
    """内置在前（按显示表顺序），用户自定义在后；坏文件标不可用并带原因，不抛。"""
    paths = style_paths(csl_dir)
    infos: list[StyleInfo] = []
    order = [k for k in BUILTIN_NAMES if k in paths] + [k for k in paths if k not in BUILTIN_NAMES]
    for sid in order:
        path, builtin = paths[sid]
        try:
            title, kind = _probe(path)
            if not builtin:
                _load_style(path)  # 用户文件多做一次真加载，提前暴露错误
            name = BUILTIN_NAMES.get(sid, title or sid) if builtin else (title or sid)
            infos.append(StyleInfo(sid, name, kind, builtin, True))
        except Exception as e:  # noqa: BLE001 - 任何加载失败都只标不可用
            infos.append(StyleInfo(sid, sid, "other", builtin, False, f"{type(e).__name__}: {e}"))
    return infos


# ---- 渲染 ----


def render(
    style: str,
    items: Mapping[str, Mapping[str, Any]],
    cites: Sequence[Sequence[str]],
    *,
    csl_dir: Path | None = None,
) -> Rendered:
    """按文档顺序逐处 register 再逐处 cite；编号类的编号即首次出现顺序。"""
    from citeproc import Citation, CitationItem, CitationStylesBibliography, formatter
    from citeproc.source.json import CiteProcJSON

    paths = style_paths(csl_dir)
    if style not in paths:
        raise _style_error(f"样式不存在：{style}", available=sorted(paths))
    path, _ = paths[style]
    try:
        csl_style = _load_style(path)
    except Exception as e:  # noqa: BLE001
        raise _style_error(f"样式文件无法加载：{style}（{e}）", style=style) from e
    kind = _probe(path)[1]

    source = CiteProcJSON([dict(v) for v in items.values()])
    bib = CitationStylesBibliography(csl_style, source, formatter.html)

    def missing(item: Any) -> None:
        log.warning("引用的条目不在数据里：%s", item.key)

    citations = [Citation([CitationItem(k) for k in keys]) for keys in cites]
    for c in citations:
        bib.register(c, missing)
    rendered: list[str] = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for c in citations:
            rendered.append(str(bib.cite(c, lambda item, msg=None: log.warning("%s", msg))))
        bib.sort()
        entries = [str(e) for e in bib.bibliography()]
    piq = str(csl_style.root.get_locale_option("punctuation-in-quote")).lower() == "true"
    bib_runs = [fix_punctuation(html_to_runs(s), punctuation_in_quote=piq) for s in entries]
    if kind == "numeric" and csl_style.root.bibliography.get("second-field-align"):
        bib_runs = [separate_label(r, i) for i, r in enumerate(bib_runs, 1)]
    return Rendered(
        citations=[fix_punctuation(html_to_runs(s), punctuation_in_quote=piq) for s in rendered],
        bibliography=bib_runs,
        style_kind=kind,
    )
