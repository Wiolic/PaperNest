"""文档数据部件（规格 10 第 2.3 节）：纯函数，不碰 COM。"""

from __future__ import annotations

import json
import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

NAMESPACE = "urn:papernest:word:v1"
VERSION = "1"


@dataclass(frozen=True)
class CiteEntry:
    id: str
    keys: tuple[str, ...]


@dataclass(frozen=True)
class ItemSnapshot:
    doi: str | None
    csl: dict[str, Any]


ADOPTED_FROM = ("superscript", "bracket", "trace")


@dataclass(frozen=True)
class Adopted:
    """接管来源（规格 10f 第 5 节）：at 为 ISO 时间，from_ 为 superscript|bracket|trace。"""

    at: str
    from_: str


@dataclass
class DocStore:
    style: str | None = None
    adopted: Adopted | None = None
    cites: list[CiteEntry] = field(default_factory=list)
    items: dict[str, ItemSnapshot] = field(default_factory=dict)


def _q(tag: str) -> str:
    return f"{{{NAMESPACE}}}{tag}"


def parse(xml: str | None) -> DocStore:
    """部件缺失、空串、坏 XML 都视为空；未知元素与属性忽略。"""
    if not xml or not xml.strip():
        return DocStore()
    try:
        root = ET.fromstring(xml.strip())
    except ET.ParseError:
        log.warning("文档数据部件不是合法 XML，按空处理")
        return DocStore()
    if root.tag != _q("papernest"):
        return DocStore()
    store = DocStore(style=root.get("style") or None)
    for el in root:
        if el.tag == _q("cite"):
            cid = el.get("id")
            if not cid:
                continue
            keys = tuple(k for k in (el.get("keys") or "").split(";") if k)
            store.cites.append(CiteEntry(cid, keys))
        elif el.tag == _q("adopted"):
            src = el.get("from")
            if store.adopted is None and src in ADOPTED_FROM:
                store.adopted = Adopted(el.get("at") or "", src)
        elif el.tag == _q("item"):
            key = el.get("key")
            if not key:
                continue
            try:
                csl = json.loads(el.text or "")
            except json.JSONDecodeError:
                log.warning("item %s 的 CSL-JSON 快照损坏，已忽略", key)
                continue
            if isinstance(csl, dict):
                store.items[key] = ItemSnapshot(el.get("doi") or None, csl)
    return store


def serialize(store: DocStore) -> str:
    """确定性输出：属性与子元素顺序固定，同一 DocStore 字节相同。"""
    ET.register_namespace("", NAMESPACE)
    root = ET.Element(_q("papernest"))
    root.set("version", VERSION)
    if store.style:
        root.set("style", store.style)
    for c in store.cites:
        ET.SubElement(root, _q("cite"), {"id": c.id, "keys": ";".join(c.keys)})
    if store.adopted is not None:
        ET.SubElement(root, _q("adopted"), {"at": store.adopted.at, "from": store.adopted.from_})
    for key, snap in store.items.items():
        el = ET.SubElement(root, _q("item"), {"key": key, "doi": snap.doi or ""})
        el.text = json.dumps(snap.csl, ensure_ascii=False, sort_keys=True)
    return ET.tostring(root, encoding="unicode")


def pick_part(xmls: list[str]) -> tuple[str | None, list[str]]:
    """多个部件取第一个；返回（所选 XML，警告）。供端口层调用。"""
    if not xmls:
        return None, []
    warnings = []
    if len(xmls) > 1:
        warnings.append(f"文档里有 {len(xmls)} 个 PaperNest 数据部件，只读取第一个")
    return xmls[0], warnings
