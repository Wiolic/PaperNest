"""在某句句末插一处引用（含并入句末已有引用）。

自动建议（规格 10 第 6.4 节）与选中文字引文献（规格 10g 第 4.4 节）共用；
调用方负责持锁、撤销记录与最后的刷新。
"""

from __future__ import annotations

from papernest.services.context import ServiceContext
from papernest.services.word.locate import sentence_end_punct
from papernest.services.word.port import (
    CITE_PREFIX,
    OBJECT_MARK,
    ControlRef,
    DocPort,
    ParagraphText,
)
from papernest.services.word.refresh import LibraryView, cite_id_of, new_cite_id
from papernest.services.word.render import Run
from papernest.services.word.store import CiteEntry, DocStore

_PLACEHOLDER = [Run("[…]")]

__all__ = ["adjacent_control", "insert_at_sentence_end"]


def adjacent_control(para: ParagraphText, anchor: str, punct: str) -> str | None:
    """句末已紧贴的控件 handle：在标点之前（锚点末字符是占位）或标点之后。"""
    text = para.text
    at = text.find(anchor)
    if at < 0:
        return None
    end = at + len(anchor)
    pos = end - 1 if anchor.endswith(OBJECT_MARK) else None
    if pos is None and end + len(punct) < len(text) and text[end + len(punct)] == OBJECT_MARK:
        pos = end + len(punct)
    if pos is None:
        return None
    n = text[:pos].count(OBJECT_MARK)
    return para.controls[n] if n < len(para.controls) else None


def insert_at_sentence_end(
    ctx: ServiceContext,
    d: DocPort,
    store: DocStore,
    view: LibraryView,
    controls: dict[str, ControlRef],
    para: ParagraphText,
    anchor: str,
    keys: list[str],
    before_punct: bool,
    warnings: list[str],
    label: str,
) -> str | None:
    """在 `para` 里以 `anchor` 结尾的句子末尾插入引用；句末已有引用则并入。

    成功返回新引用的 cite_id（store 与 state 已同步登记）；端口找不到锚点返回 None。
    `label` 只用在警告文字前缀（自动建议传建议号）。
    """
    punct = sentence_end_punct(para.text, anchor)
    adj = adjacent_control(para, anchor, punct)
    ctl = controls.get(adj) if adj else None
    new_id = new_cite_id()
    tag = CITE_PREFIX + new_id
    if ctl is not None and (old_id := cite_id_of(ctl.tag)) is not None:
        entry = next((c for c in store.cites if c.id == old_id), None)
        old_keys = list(entry.keys) if entry else view.word_cite(old_id)
        if old_keys:  # 合并进句末已有的引用（规格 5.2 的合并）
            merged = list(dict.fromkeys([*old_keys, *keys]))
            ctx.state.add_word_cite(new_id, merged)
            store.cites = [c for c in store.cites if c.id != old_id]
            store.cites.append(CiteEntry(new_id, tuple(merged)))
            d.replace_control(ctl.handle, tag, _PLACEHOLDER)
            return new_id
        warnings.append(f"{label}：句末已有无法识别的引用，没有合并，已在句末另插一处")
    full = anchor if before_punct else anchor + punct
    handle = d.insert_control_after_anchor(para.index, full, before_punct, tag, _PLACEHOLDER)
    if handle is None:
        return None
    ctx.state.add_word_cite(new_id, keys)
    store.cites.append(CiteEntry(new_id, tuple(keys)))
    return new_id
