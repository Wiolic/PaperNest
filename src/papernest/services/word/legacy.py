"""旧文档升级（规格 10 第 8 节）：旧系统的 `[n]` 文字标记 + `<名>.citemap.json` → 内容控件。

plan 只读文档；apply 在 Word 全进程锁内、一条撤销记录里逐个标记换成控件，旧参考文献小节换成
参考文献表控件，最后走与插入相同的刷新流程。不删 citemap 文件。

本模块还公开两个共用的纯函数（规格 6.2 节"参考文献标题段"与标题样式的判断），
自动建议（autocite）取正文时复用：`is_references_heading`、`is_heading_style`。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError, word_unavailable
from papernest.services.context import ServiceContext
from papernest.services.word import (
    _load_store,
    _refresh,
    _register_cite,
    _session,
)
from papernest.services.word._expired import plan_expired
from papernest.services.word.port import BIB_TAG, CITE_PREFIX, DocPort, ParagraphText
from papernest.services.word.refresh import PARA_HEAD_CHARS, RefreshResult
from papernest.services.word.render import Run

NATURE_NOTE = "旧 Nature 样式的上标数字无法可靠识别，请手动重插"
CITEMAP_HINT = "旧的 citemap 文件没有删除，确认升级无误后可自行删除"
PREVIEW_PARAS = 3
PREVIEW_CHARS = 200
MAX_RANGE_SPAN = 100  # [1-300] 这类写法大概率不是引用区间，当作不可识别
_PLACEHOLDER = [Run("[…]")]

# 规格 8 节的标记正则；re.ASCII 让 \d 只认 0-9（全角数字不是旧系统写出来的）
_MARKER = re.compile(
    r"\[(\d+(?:\s*[,，]\s*\d+|\s*[-–—]\s*\d+)*)\]",
    re.ASCII,
)
_RANGE_SEP = re.compile(r"\s*[-–—]\s*")
_LIST_SEP = re.compile(r"\s*[,，]\s*")

# 旧样式 → 新样式 id（规格 8 节）；nature 单独处理（返回空计划）
_STYLE_MAP = {
    "numbered": "american-chemical-society",
    "wiley": "american-chemical-society",
    "gbt7714": "china-national-standard-gb-t-7714-2015-numeric",
}

_REF_HEADINGS = frozenset({"references", "reference", "bibliography", "参考文献"})


# ---- 共用的纯函数（规格 6.2 节） ----


def _squash(text: str) -> str:
    return "".join(text.split()).casefold()


def is_references_heading(text: str, heading_cfg: str = "References") -> bool:
    """段落文字去空白后（不区分大小写）为 References / Reference / Bibliography / 参考文献，
    或等于 `[word] bibliography_heading`（heading_cfg）。按整段比较，不做正则与跨段匹配。"""
    t = _squash(text)
    if not t:
        return False
    return t in _REF_HEADINGS or t == _squash(heading_cfg)


def is_heading_style(style_name: str) -> bool:
    """段落样式是否标题：样式名以"标题"或 Heading 开头，或为 Title（不区分大小写）。"""
    n = style_name.strip().casefold()
    return n.startswith("标题") or n.startswith("heading") or n == "title"


def is_heading1_style(style_name: str) -> bool:
    """ "标题 1" / Heading 1（旧参考文献小节到它为止）。"""
    return "".join(style_name.split()).casefold() in {"标题1", "heading1"}


# ---- 数据类 ----


class LegacyMarker(BaseModel):
    para_index: int
    occurrence: int  # 该标记文字在段落里按出现顺序的序号（0 起），供 Find 定位
    marker: str  # 原文，如 "[1–3]"
    numbers: list[int]
    citekeys: list[str]


class SkippedMarker(BaseModel):
    para_index: int
    marker: str
    paragraph: str  # 所在段落开头 30 字
    numbers: list[int] = Field(default_factory=list)  # 有问题的编号（未知，或指向库里已无的文献）


class LegacyPlan(BaseModel):
    doc_key: str
    doc_name: str
    citemap_path: str
    legacy_style: str | None = None  # citemap 里的旧样式；扁平格式没有
    target_style: str
    markers: list[LegacyMarker] = Field(default_factory=list)  # 可转换
    unknown_markers: list[SkippedMarker] = Field(
        default_factory=list
    )  # 有编号不在 map 里：原样保留
    missing_markers: list[SkippedMarker] = Field(default_factory=list)  # 指向库里已无的文献：不转换
    missing: list[str] = Field(default_factory=list)  # map 里有、库里已无的 citekey
    references_heading: int | None = None  # 参考文献标题段的序号
    references_first: int | None = None  # 旧参考文献小节（标题段之后）的段落范围，闭区间
    references_last: int | None = None
    references_preview: list[str] = Field(default_factory=list)  # 前 3 段文字，供用户确认
    note: str | None = None  # 计划为空时的说明
    warnings: list[str] = Field(default_factory=list)
    fingerprint: str = ""  # 文档正文 + citemap 的摘要，apply 前核对

    @property
    def convertible(self) -> int:
        return len(self.markers)


class LegacyApplyResult(BaseModel):
    converted: int = 0  # 换成控件的标记数
    not_replaced: list[SkippedMarker] = Field(default_factory=list)  # 计划里有但 Find 没找到
    unknown_markers: list[SkippedMarker] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    references_replaced: bool = False
    style: str = ""
    citemap_path: str = ""
    hint: str = CITEMAP_HINT
    note: str | None = None
    warnings: list[str] = Field(default_factory=list)
    refresh: RefreshResult | None = None


# ---- citemap ----


class Citemap(BaseModel):
    style: str | None = None
    numbers: dict[int, str] = Field(default_factory=dict)  # 编号 → citekey
    citekeys: list[str] = Field(default_factory=list)  # map 里全部 citekey
    warnings: list[str] = Field(default_factory=list)


def parse_citemap(raw: Any) -> Citemap:
    """两种格式：`{"style": ..., "map": {citekey: n}}`（v2）与旧扁平 `{citekey: n}`。"""
    if not isinstance(raw, dict):
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "citemap 文件的内容不是 JSON 对象")
    style: str | None = None
    mapping: Any = raw
    if isinstance(raw.get("map"), dict):
        mapping = raw["map"]
        s = raw.get("style")
        style = s if isinstance(s, str) and s else None
    out = Citemap(style=style)
    for key, val in mapping.items():
        try:
            n = int(val)
        except (TypeError, ValueError):
            out.warnings.append(f"citemap 里 {key} 的编号不是整数，已忽略")
            continue
        if isinstance(val, bool) or n < 1:
            out.warnings.append(f"citemap 里 {key} 的编号不合法，已忽略")
            continue
        out.citekeys.append(str(key))
        if n in out.numbers:
            out.warnings.append(f"citemap 里编号 {n} 对应多篇文献，只取 {out.numbers[n]}")
            continue
        out.numbers[n] = str(key)
    return out


def _citemap_path(d: DocPort) -> Path:
    if d.info.path is None:
        raise word_unavailable("unsaved")  # 没有路径就没有"旁边"可找
    p = Path(d.info.path)
    return p.with_name(p.stem + ".citemap.json")


def _read_citemap(path: Path) -> tuple[Citemap, bytes]:
    if not path.is_file():
        raise PaperNestError(
            ErrorCode.NOT_FOUND,
            f"文档旁边没有旧系统的 citemap 文件：{path.name}",
            {"path": str(path)},
        )
    data = path.read_bytes()
    try:
        raw = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"citemap 文件不是合法的 JSON：{path.name}",
            {"path": str(path)},
        ) from e
    return parse_citemap(raw), data


# ---- 标记解析 ----


def parse_marker_numbers(inner: str) -> list[int] | None:
    """`1,2` / `1–3` / `2, 5` / `1,3-5` → 编号列表（区间展开、去重保序）；写法不可识别返回 None。"""
    nums: list[int] = []
    for piece in _LIST_SEP.split(inner.strip()):
        ends = _RANGE_SEP.split(piece)
        if len(ends) == 1:
            nums.append(int(ends[0]))
        elif len(ends) == 2:
            a, b = int(ends[0]), int(ends[1])
            if b < a or b - a >= MAX_RANGE_SPAN:
                return None
            nums.extend(range(a, b + 1))
        else:  # 1-2-3 之类
            return None
    return list(dict.fromkeys(nums))


def _head(text: str) -> str:
    return text[:PARA_HEAD_CHARS]


def _in_library(ctx: ServiceContext, key: str) -> bool:
    try:
        return ctx.library.note_path(key).is_file()
    except PaperNestError:
        return False


# ---- 计划 ----


def _references_section(
    paras: list[ParagraphText], heading: int
) -> tuple[int | None, int | None, list[str]]:
    """标题段之后到下一个"标题 1"或文末；去掉首尾空段。返回（首段，末段，前 3 段文字）。"""
    end = len(paras)
    for p in paras[heading + 1 :]:
        if is_heading1_style(p.style_name):
            end = p.index
            break
    inside = [p for p in paras[heading + 1 : end]]
    while inside and not inside[0].text.strip():
        inside.pop(0)
    while inside and not inside[-1].text.strip():
        inside.pop()
    if not inside:
        return None, None, []
    preview = [p.text[:PREVIEW_CHARS] for p in inside[:PREVIEW_PARAS]]
    return inside[0].index, inside[-1].index, preview


def _build_plan(ctx: ServiceContext, d: DocPort) -> LegacyPlan:
    cm_path = _citemap_path(d)
    cm, cm_bytes = _read_citemap(cm_path)
    paras = d.paragraphs()
    cfg = ctx.library.config.word

    legacy_style = cm.style
    target = _STYLE_MAP.get(legacy_style or "", cfg.default_style)
    plan = LegacyPlan(
        doc_key=d.info.key,
        doc_name=d.info.name,
        citemap_path=str(cm_path),
        legacy_style=legacy_style,
        target_style=target,
        warnings=list(cm.warnings),
    )
    digest = hashlib.sha256()
    digest.update(cm_bytes)
    for p in paras:
        digest.update(f"\x00{p.index}\x00{p.style_name}\x00{p.text}".encode())
    digest.update(f"\x00{target}".encode())
    plan.fingerprint = digest.hexdigest()

    if legacy_style == "nature":
        plan.note = NATURE_NOTE
        return plan

    # 正文范围：参考文献标题段之前（取第一个、不在表格里的标题段：宁少转不多转）
    heading = next(
        (
            p.index
            for p in paras
            if not p.in_table and is_references_heading(p.text, cfg.bibliography_heading)
        ),
        None,
    )
    body = paras if heading is None else paras[:heading]
    plan.references_heading = heading
    if heading is not None:
        has_bib = any(c.tag == BIB_TAG and c.story == "main" for c in d.controls())
        if has_bib:
            plan.warnings.append("文档里已有 PaperNest 参考文献表，旧参考文献小节没有处理")
        else:
            first, last, preview = _references_section(paras, heading)
            plan.references_first, plan.references_last = first, last
            plan.references_preview = preview
            if first is None:
                plan.warnings.append("参考文献标题段之后没有内容，将在文末另建参考文献表")

    missing = [k for k in cm.citekeys if not _in_library(ctx, k)]
    plan.missing = missing
    missing_set = set(missing)

    for para in body:
        seen: dict[str, int] = {}  # 同一标记文字在本段第几次出现（Find 按文字找，不认位置）
        for m in _MARKER.finditer(para.text):
            literal = m.group(0)
            occurrence = seen.get(literal, 0)
            seen[literal] = occurrence + 1
            nums = parse_marker_numbers(m.group(1))
            if nums is None:
                plan.unknown_markers.append(
                    SkippedMarker(para_index=para.index, marker=literal, paragraph=_head(para.text))
                )
                continue
            unknown = [n for n in nums if n not in cm.numbers]
            if unknown:  # 任一编号不认识：整处原样保留，不删用户文字
                plan.unknown_markers.append(
                    SkippedMarker(
                        para_index=para.index,
                        marker=literal,
                        paragraph=_head(para.text),
                        numbers=unknown,
                    )
                )
                continue
            keys = [cm.numbers[n] for n in nums]
            gone = [n for n in nums if cm.numbers[n] in missing_set]
            if gone:
                plan.missing_markers.append(
                    SkippedMarker(
                        para_index=para.index,
                        marker=literal,
                        paragraph=_head(para.text),
                        numbers=gone,
                    )
                )
                continue
            plan.markers.append(
                LegacyMarker(
                    para_index=para.index,
                    occurrence=occurrence,
                    marker=literal,
                    numbers=nums,
                    citekeys=keys,
                )
            )
    if not plan.markers:
        plan.note = "没有可以转换的 [n] 标记"
    return plan


def plan_upgrade_legacy(ctx: ServiceContext, doc: str | None = None) -> LegacyPlan:
    with _session(ctx, doc, write=False) as d:
        return _build_plan(ctx, d)


# ---- 执行 ----


def apply_upgrade_legacy(ctx: ServiceContext, plan: LegacyPlan) -> LegacyApplyResult:
    with _session(ctx, plan.doc_key, write=True) as d:
        if d.info.key != plan.doc_key:
            raise plan_expired("文档已不是预览时的那一份", doc=plan.doc_key)
        fresh = _build_plan(ctx, d)
        if fresh != plan:
            raise plan_expired("文档、citemap 或库在预览之后变了", doc=plan.doc_key)
        result = LegacyApplyResult(
            style=plan.target_style,
            citemap_path=plan.citemap_path,
            unknown_markers=plan.unknown_markers,
            missing=plan.missing,
            note=plan.note,
            warnings=list(plan.warnings),
        )
        if not plan.markers:  # 空计划（含旧 Nature 样式）：什么都不改
            return result

        store, warns = _load_store(d)
        with d.undo_record("PaperNest：升级旧文档"):
            # 同一段里同一标记文字的前几处换成控件后，后面的序号整体前移：用已换个数修正。
            # 同一标记文字要么全转要么全不转（取决于文字本身），所以这个修正是精确的。
            done: dict[tuple[int, str], int] = {}
            for mk in plan.markers:
                cite_id = _register_cite(ctx, store, mk.citekeys)
                key = (mk.para_index, mk.marker)
                ok = d.replace_marker_with_control(
                    mk.para_index,
                    mk.occurrence - done.get(key, 0),
                    mk.marker,
                    CITE_PREFIX + cite_id,
                    _PLACEHOLDER,
                )
                if ok:
                    done[key] = done.get(key, 0) + 1
                    result.converted += 1
                else:
                    store.cites.pop()  # 没换成控件就不留部件登记（state 登记只增不改，留着无害）
                    result.not_replaced.append(
                        SkippedMarker(
                            para_index=mk.para_index,
                            marker=mk.marker,
                            paragraph="",
                            numbers=mk.numbers,
                        )
                    )
            if plan.references_first is not None and plan.references_last is not None:
                d.replace_paragraphs_with_bibliography(plan.references_first, plan.references_last)
                result.references_replaced = True
            result.refresh = _refresh(ctx, d, store, plan.target_style, warns)
        return result
