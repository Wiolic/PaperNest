"""CSL 渲染（规格 10 第 3 节）：citeproc-py → Runs。纯函数，不碰 COM。"""

from __future__ import annotations

import copy
import io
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
from papernest.services.word import citeproc_patch

log = logging.getLogger(__name__)

BUILTIN_DIR = Path(__file__).resolve().parents[2] / "word_styles"
_CSL_NS = "{http://purl.org/net/xbiblio/csl}"

# id → 显示名（规格 3.1 表）；类别从 CSL 的 citation-format 读，不在这里写死
BUILTIN_NAMES: dict[str, str] = {
    "american-chemical-society": "ACS",
    "nature": "Nature",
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
    return collapse_punct(_merge(p.runs))


_DOUBLE_PUNCT_RE = re.compile(r"([?!])\.|(?<!\.)\.\.(?!\.)")


def collapse_punct(runs: Runs) -> Runs:
    """CSL 规定的标点合并 citeproc-py 没做：标题以 ?/! 结尾时后面又补句点
    （阶段 10b 验收：APA 印出 "Production?."）。合并 "?." "!." 与单独的 ".."（不动省略号 "..."），
    跨 run 边界也处理（斜体标题的 "?" 与后面正体的 "."）。"""
    out: Runs = []
    for r in runs:
        text = _DOUBLE_PUNCT_RE.sub(lambda m: m.group(1) or ".", r.text)
        if out and text.startswith(".") and not text.startswith(".."):
            prev = out[-1].text
            if prev.endswith(("?", "!")) or (prev.endswith(".") and not prev.endswith("..")):
                text = text[1:]
        if text:
            out.append(replace(r, text=text))
    return out


_LABEL_RE = re.compile(r"^[(\[]?(\d+)[)\].]?")


def collapse_numbers(runs: Runs, delimiter: str) -> Runs:
    """CSL `collapse="citation-number"`：连续 3 个及以上的编号合并成区间（2,3,4,5 → 2–5）。

    citeproc-py 读了这个属性但不实现（10g ★ 验收发现）。只在编号类样式、样式声明了该属性时调用；
    只改"数字 + 分隔符 + 数字…"这样的片段，括号与上标等格式不动。
    """
    if not delimiter:
        return runs
    pat = re.compile(r"\d+(?:" + re.escape(delimiter) + r"\d+)+")

    def sub(m: re.Match[str]) -> str:
        nums = [int(x) for x in m.group(0).split(delimiter)]
        out: list[str] = []
        i = 0
        while i < len(nums):
            j = i
            while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
                j += 1
            if j - i >= 2:
                out.append(f"{nums[i]}\u2013{nums[j]}")
            else:
                out.extend(str(n) for n in nums[i : j + 1])
            i = j + 1
        return delimiter.join(out)

    return [replace(r, text=pat.sub(sub, r.text)) if pat.search(r.text) else r for r in runs]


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
    """局部处理 2、3、4（规格 3.4）：均与样式无关，是 citeproc-py 缺失的通用排版规则。

    2. 去掉相邻两个句点（"et al." 后样式再加 "."，或缩写以 "." 结尾后又接 "."）。只处理恰好
       两个点；省略号（". . ."、三个点）不动。两点可跨 run（斜体 *et al.* 后接 "."）。
    3. CSL 区域选项 punctuation-in-quote 为真（en-US 默认）时，句点与逗号移到右引号内：
       `”,` 改成 `,”`。citeproc-py 读了该选项但不实现。
    4. 去掉条目末尾多余的空白（样式 layout 的后缀空格，如 IEEE 的 `. `）。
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
    out = _merge(out)
    if out:
        out[-1] = replace(out[-1], text=out[-1].text.rstrip())
        if not out[-1].text:
            out.pop()
    return out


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


# ---- 多语言 layout（规格 3.3a） ----
#
# CSL-M 允许 citation/bibliography 下并列多个 <layout>，带 locale 属性的只用于对应语言的条目
# （GB/T 7714 靠它让西文条目写 "et al."、中文写"等"）。citeproc-py 只认第一个 layout，
# 所以按 layout 拆成若干变体样式，各自渲染后按条目语言挑结果。与样式 id 无关。


@dataclass(frozen=True)
class _Variant:
    locale: str | None  # layout 的 locale 属性原文；None 为默认变体
    data: bytes | None  # 改写后的样式 XML；None 表示用原文件


def _lang_tags(locale: str | None) -> set[str]:
    """`en`、`en-US`、"en de" → 主语言子标签集合。"""
    return {t.split("-")[0].lower() for t in (locale or "").replace("_", "-").split() if t}


def _multi_sections(root: ET.Element) -> list[ET.Element]:
    out = []
    for tag in ("citation", "bibliography"):
        sec = root.find(f"{_CSL_NS}{tag}")
        if sec is None:
            continue
        layouts = sec.findall(f"{_CSL_NS}layout")
        if len(layouts) > 1 and any(lay.get("locale") for lay in layouts):
            out.append(sec)
    return out


def _layout_variants(path: Path) -> list[_Variant]:
    """默认变体在前；没有多语言 layout 时只返回默认变体（原文件，不改写）。"""
    ET.register_namespace("", _CSL_NS[1:-1])
    root = ET.parse(path).getroot()
    sections = _multi_sections(root)
    if not sections:
        return [_Variant(None, None)]
    locales: list[str] = []
    for sec in sections:
        for lay in sec.findall(f"{_CSL_NS}layout"):
            loc = lay.get("locale")
            if loc and loc not in locales:
                locales.append(loc)
    variants = []
    for loc in [None, *locales]:
        tree = copy.deepcopy(root)
        for sec in _multi_sections(tree):
            layouts = sec.findall(f"{_CSL_NS}layout")
            plain = [lay for lay in layouts if not lay.get("locale")]
            keep = [lay for lay in layouts if loc is not None and lay.get("locale") == loc]
            keep = (keep or plain or layouts)[:1]
            for lay in layouts:
                if lay not in keep:
                    sec.remove(lay)
            keep[0].attrib.pop("locale", None)
        variants.append(_Variant(loc, ET.tostring(tree, encoding="utf-8", xml_declaration=True)))
    return variants


def _load_variant(path: Path, variant: _Variant) -> Any:
    from citeproc import CitationStylesStyle

    if variant.data is None:
        return _load_style(path)
    locale = variant.locale.split()[0] if variant.locale else None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return CitationStylesStyle(io.BytesIO(variant.data), locale=locale, validate=False)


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


def _item_language(item: Mapping[str, Any]) -> str | None:
    lang = item.get("language")
    return str(lang) if lang else None


def _variant_of(variants: Sequence[_Variant], lang: str | None) -> int:
    """条目语言匹配某个带 locale 的变体就取它（`en` 匹配 `en`、`en-US` 等），否则默认变体（0）。"""
    if lang is None:
        return 0
    tag = lang.replace("_", "-").split("-")[0].lower()
    for i, v in enumerate(variants):
        if i and tag in _lang_tags(v.locale):
            return i
    return 0


def _pick_variant(variants: Sequence[_Variant], langs: Sequence[str | None]) -> int:
    """全部条目落在同一个变体时取它，否则取默认变体（下标 0）。"""
    picked = {_variant_of(variants, lang) for lang in langs}
    return picked.pop() if len(picked) == 1 else 0


@dataclass(frozen=True)
class _VariantOut:
    citations: list[str]
    bib: dict[str, str]  # citekey → 文献表条目 HTML
    order: list[str]
    piq: bool


def _render_variant(
    path: Path,
    variant: _Variant,
    items: Mapping[str, Mapping[str, Any]],
    cites: Sequence[Sequence[str]],
) -> _VariantOut:
    from citeproc import Citation, CitationItem, CitationStylesBibliography, formatter
    from citeproc.source.json import CiteProcJSON

    csl_style = _load_variant(path, variant)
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
    # CiteProcJSON 把条目键转成小写；还原成调用方给的写法
    original = {k.lower(): k for k in items}
    keys = [str(original.get(k, k)) for k in bib.keys]
    if len(keys) != len(entries):  # 理论上一一对应；对不上就无法按 key 对齐
        raise _style_error("文献表条目数与条目键数不一致，无法按条目对齐变体")
    piq = str(csl_style.root.get_locale_option("punctuation-in-quote")).lower() == "true"
    return _VariantOut(rendered, dict(zip(keys, entries, strict=True)), keys, piq)


def render(
    style: str,
    items: Mapping[str, Mapping[str, Any]],
    cites: Sequence[Sequence[str]],
    *,
    csl_dir: Path | None = None,
) -> Rendered:
    """按文档顺序逐处 register 再逐处 cite；编号类的编号即首次出现顺序。

    样式有多语言 layout 时按条目 `language` 在各变体的输出里挑（见上方"多语言 layout"）；
    编号与排序以默认变体为准。
    """
    citeproc_patch.apply()
    paths = style_paths(csl_dir)
    if style not in paths:
        raise _style_error(f"样式不存在：{style}", available=sorted(paths))
    path, _ = paths[style]
    try:
        variants = _layout_variants(path)
        default_style = _load_variant(path, variants[0])
    except Exception as e:  # noqa: BLE001
        raise _style_error(f"样式文件无法加载：{style}（{e}）", style=style) from e
    kind = _probe(path)[1]
    second_align = bool(
        kind == "numeric" and default_style.root.bibliography.get("second-field-align")
    )
    cit = default_style.root.citation
    collapse_delim = (
        str(cit.layout.get("delimiter") or "")
        if kind == "numeric" and cit.get("collapse") == "citation-number"
        else ""
    )

    outs = [_render_variant(path, v, items, cites) for v in variants]
    default = outs[0]

    def citation_runs(idx: int) -> Runs:
        langs = [_item_language(items[k]) for k in cites[idx] if k in items]
        out = outs[_pick_variant(variants, langs)]
        runs = fix_punctuation(html_to_runs(out.citations[idx]), punctuation_in_quote=out.piq)
        return collapse_numbers(runs, collapse_delim) if collapse_delim else runs

    bib_runs: list[Runs] = []
    for n, key in enumerate(default.order, 1):
        out = outs[_variant_of(variants, _item_language(items[key]))]
        runs = fix_punctuation(
            html_to_runs(out.bib.get(key, default.bib[key])), punctuation_in_quote=out.piq
        )
        bib_runs.append(separate_label(runs, n) if second_align else runs)
    return Rendered(
        citations=[citation_runs(i) for i in range(len(cites))],
        bibliography=bib_runs,
        style_kind=kind,
    )
