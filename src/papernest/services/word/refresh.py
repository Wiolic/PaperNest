"""刷新的纯算法（规格 10 第 5.3 节 + 2.5 节）：控件列表 + 数据部件 + 库 → 要写回的内容。

不碰端口：由 `services.word` 把返回的 `RefreshPlan` 交给 DocPort 执行。
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from papernest.services.word.port import (
    BIB_TAG,
    CITE_PREFIX,
    OBJECT_MARK,
    ControlRef,
    ParagraphText,
)
from papernest.services.word.render import Runs, render, runs_text
from papernest.services.word.store import CiteEntry, DocStore, ItemSnapshot, serialize

OTHER_STORY_WARNING = "脚注/文本框里的引用未处理"
PARA_HEAD_CHARS = 30


class UnknownCite(BaseModel):
    cite_id: str
    text: str  # 控件当前显示文字
    paragraph: str  # 所在段落开头 30 字


class RefreshResult(BaseModel):
    style: str
    citations: int = 0  # 参与渲染的引用处数
    references: int = 0  # 参考文献表条数
    changed: int = 0  # 实际改写的控件数（引用控件 + 参考文献表）
    unknown: list[UnknownCite] = Field(default_factory=list)
    repaired: list[tuple[str, str]] = Field(default_factory=list)  # (旧 citekey, 新 citekey)
    from_snapshot: list[str] = Field(default_factory=list)  # 库里已无，按文档快照渲染
    missing: list[str] = Field(default_factory=list)  # 连快照都没有，用占位条目
    warnings: list[str] = Field(default_factory=list)
    document: str = ""  # 增：文档名，CLI/MCP 不传 doc 时用来写明是哪份


@dataclass(frozen=True)
class LibItem:
    csl: dict[str, Any]
    doi: str | None


@dataclass(frozen=True)
class LibraryView:
    """库查询，由服务层装配；测试里用字典替身。"""

    get_item: Callable[[str], LibItem | None]  # citekey → CSL-JSON 与 doi
    find_by_doi: Callable[[str], list[str]]  # doi → citekey 列表
    word_cite: Callable[[str], list[str] | None]  # cite_id → citekeys（state 登记）


@dataclass
class RefreshPlan:
    result: RefreshResult
    run_updates: list[tuple[str, Runs]] = field(default_factory=list)
    tag_updates: list[tuple[str, str]] = field(default_factory=list)
    new_word_cites: list[tuple[str, list[str]]] = field(default_factory=list)
    bib_entries: list[Runs] = field(default_factory=list)
    bib_handle: str | None = None
    bib_changed: bool = False
    create_bib: bool = False
    store: DocStore = field(default_factory=DocStore)
    store_xml: str = ""


def new_cite_id() -> str:
    return secrets.token_hex(6)


def cite_id_of(tag: str) -> str | None:
    return tag[len(CITE_PREFIX) :] if tag.startswith(CITE_PREFIX) else None


def _dedupe(keys: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(keys))


def _paragraph_head(
    ctl: ControlRef, paragraphs: Sequence[ParagraphText], by_handle: dict[str, ControlRef]
) -> str:
    if not 0 <= ctl.para_index < len(paragraphs):
        return ""
    p = paragraphs[ctl.para_index]
    texts = iter(by_handle[h].text if h in by_handle else "" for h in p.controls)
    out = "".join(next(texts, "") if ch == OBJECT_MARK else ch for ch in p.text)
    return out[:PARA_HEAD_CHARS]


def _char_before(ctl: ControlRef, paragraphs: Sequence[ParagraphText]) -> str:
    """控件前紧邻的一个字符（段首为 ""；前面也是控件则为 OBJECT_MARK）。"""
    if not 0 <= ctl.para_index < len(paragraphs):
        return ""
    p = paragraphs[ctl.para_index]
    try:
        nth = p.controls.index(ctl.handle)
    except ValueError:
        return ""
    seen = -1
    for i, ch in enumerate(p.text):
        if ch == OBJECT_MARK:
            seen += 1
            if seen == nth:
                return p.text[i - 1] if i > 0 else ""
    return ""


_NO_SPACE_AFTER = set(" \t 　([{“‘\"'—–-/")


def with_leading_space(runs: Runs, before: str) -> Runs:
    """正文里的非上标引用（APA 的 "(Tilton, 2025)"、IEEE 的 "[1]"）与前一个词之间要有空格；
    上标引用紧贴。插入与自动建议都把控件放在词后/句末标点前，所以由刷新按前一字符补空格
    （阶段 10b 验收：切到 APA 后出现 "limited(Tilton, 2025)"）。
    空格写在控件里，换回上标样式时随之消失。"""
    if not runs or runs[0].superscript or not before or before in _NO_SPACE_AFTER:
        return runs
    if ord(before) >= 0x2E80 and before != OBJECT_MARK:
        return runs  # 中日韩文字与全角标点后不加空格（中文排版习惯）
    if runs[0].text.startswith((" ", " ")):
        return runs
    return [replace(runs[0], text=" " + runs[0].text), *runs[1:]]


def _same_runs(current: ControlRef, new: Runs) -> bool:
    # 端口没给逐 run 格式时只能比文字
    if not current.runs:
        return current.text == runs_text(new)
    return list(current.runs) == list(new)


def _placeholder(key: str) -> dict[str, Any]:
    return {"id": key, "type": "article-journal", "title": key}


@dataclass
class _Resolved:
    keys: list[str]
    cite_id: str
    repaired_now: bool = False


def compute_refresh(
    controls: Sequence[ControlRef],
    paragraphs: Sequence[ParagraphText],
    store: DocStore,
    lib: LibraryView,
    *,
    style: str,
    csl_dir: Path | None = None,
    make_cite_id: Callable[[], str] = new_cite_id,
) -> RefreshPlan:
    warnings: list[str] = []
    by_handle = {c.handle: c for c in controls}
    cites = [c for c in controls if cite_id_of(c.tag) is not None]
    main = [c for c in cites if c.story == "main"]
    other = [c for c in cites if c.story != "main"]
    bibs = [c for c in controls if c.tag == BIB_TAG and c.story == "main"]
    if other:
        warnings.append(OTHER_STORY_WARNING)
    if len(bibs) > 1:
        warnings.append(f"文档里有 {len(bibs)} 个参考文献表，只更新第一个，其余未处理")

    store_cites = {c.id: c for c in store.cites}
    result = RefreshResult(style=style)
    snapshots = dict(store.items)

    # 每个 cite_id 只解析一次：同一旧 id 的多个控件共享解析结果
    resolved: dict[str, _Resolved | None] = {}
    items: dict[str, dict[str, Any]] = {}  # 本次要渲染的条目
    item_doi: dict[str, str | None] = {}
    from_lib: set[str] = set()
    placeholder_keys: set[str] = set()
    plan = RefreshPlan(result=result)

    def resolve_key(key: str) -> str:
        """返回要使用的 citekey（DOI 修复时是新 key）；并登记条目。"""
        if key in items:
            return key
        found = lib.get_item(key)
        if found is not None:
            items[key] = {**found.csl, "id": key}
            item_doi[key] = found.doi
            from_lib.add(key)
            return key
        snap = snapshots.get(key)
        if snap is not None and snap.doi:
            hits = lib.find_by_doi(snap.doi)
            if len(hits) == 1 and hits[0] != key:
                new_key = hits[0]
                again = lib.get_item(new_key)
                if again is not None:
                    result.repaired.append((key, new_key))
                    if new_key not in items:
                        items[new_key] = {**again.csl, "id": new_key}
                        item_doi[new_key] = again.doi
                        from_lib.add(new_key)
                    return new_key
        if snap is not None:
            items[key] = {**snap.csl, "id": key}
            item_doi[key] = snap.doi
            if key not in result.from_snapshot:
                result.from_snapshot.append(key)
            return key
        items[key] = _placeholder(key)
        item_doi[key] = None
        placeholder_keys.add(key)
        if key not in result.missing:
            result.missing.append(key)
        return key

    def resolve_cite(cid: str) -> _Resolved | None:
        if cid in resolved:
            return resolved[cid]
        entry = store_cites.get(cid)
        keys: list[str] | None = list(entry.keys) if entry else None
        if keys is None:
            keys = lib.word_cite(cid)
        if not keys:
            resolved[cid] = None
            return None
        mapped = _dedupe([resolve_key(k) for k in keys])
        repaired = mapped != _dedupe(keys)
        out_id = cid
        if repaired:
            out_id = make_cite_id()
            plan.new_word_cites.append((out_id, mapped))
        resolved[cid] = _Resolved(mapped, out_id, repaired)
        return resolved[cid]

    placed: list[tuple[ControlRef, _Resolved]] = []
    for c in main:
        cid = cite_id_of(c.tag)
        assert cid is not None
        r = resolve_cite(cid)
        if r is None:
            result.unknown.append(
                UnknownCite(
                    cite_id=cid, text=c.text, paragraph=_paragraph_head(c, paragraphs, by_handle)
                )
            )
            continue
        placed.append((c, r))

    # ---- 渲染 ----
    bib_runs: list[Runs] = []
    cite_runs: list[Runs] = []
    if placed:
        rendered = render(
            style, items, [r.keys for _, r in placed], csl_dir=csl_dir
        )  # 编号由渲染器整体算出，逐控件写回
        cite_runs = rendered.citations
        bib_runs = rendered.bibliography
    result.citations = len(placed)
    result.references = len(bib_runs)

    # ---- 控件写回 ----
    changed = 0
    for (c, r), raw_runs in zip(placed, cite_runs, strict=True):
        runs = with_leading_space(raw_runs, _char_before(c, paragraphs))
        touched = False
        if r.repaired_now:
            plan.tag_updates.append((c.handle, CITE_PREFIX + r.cite_id))
            touched = True
        if not _same_runs(c, runs):
            plan.run_updates.append((c.handle, runs))
            touched = True
        changed += touched

    if bibs:
        plan.bib_handle = bibs[0].handle
        plan.bib_changed = bibs[0].text != "\n".join(runs_text(e) for e in bib_runs)
    elif placed:
        plan.create_bib = True
        plan.bib_changed = True
    plan.bib_entries = bib_runs
    changed += plan.bib_changed
    result.changed = changed

    # ---- 数据部件 ----
    new_store = DocStore(style=style)
    for _, r in placed:
        if all(e.id != r.cite_id for e in new_store.cites):
            new_store.cites.append(CiteEntry(r.cite_id, tuple(r.keys)))
        for k in r.keys:
            if k not in new_store.items and k not in placeholder_keys:
                new_store.items[k] = ItemSnapshot(item_doi[k], items[k])
    # 脚注里的引用不处理：保留它们在旧部件里的登记，免得丢身份
    for c in other:
        cid = cite_id_of(c.tag)
        entry = store_cites.get(cid) if cid else None
        if entry is None or any(e.id == entry.id for e in new_store.cites):
            continue
        new_store.cites.append(entry)
        for k in entry.keys:
            if k not in new_store.items and k in snapshots:
                new_store.items[k] = snapshots[k]
    plan.store = new_store
    plan.store_xml = serialize(new_store)

    result.warnings = warnings
    return plan
