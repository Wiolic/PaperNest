"""接管痕迹部件的读写（规格 10f 第 6 节），纯函数；`store.py` 的姊妹。

命名空间与在用部件（`urn:papernest:word:v1`）分开，免得纯文本副本被当成"在管文档"去刷新。
只含 citekey、DOI 与公开的书目快照，不含库路径、用户名、机器名。
"""

from __future__ import annotations

import json
import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from papernest.services.word.store import ItemSnapshot

log = logging.getLogger(__name__)

NAMESPACE = "urn:papernest:word:trace:v1"
VERSION = "1"
BOOKMARK_PREFIX = "PN_"
BIB_BOOKMARK = "PN_bib"


@dataclass(frozen=True)
class TraceCite:
    id: str
    keys: tuple[str, ...]
    text: str = ""  # 转换时的显示文字


@dataclass(frozen=True)
class TraceRef:
    n: int
    key: str


@dataclass
class Trace:
    style: str | None = None
    created: str = ""  # ISO 时间，部件里唯一的"环境"信息
    cites: list[TraceCite] = field(default_factory=list)
    refs: list[TraceRef] = field(default_factory=list)
    items: dict[str, ItemSnapshot] = field(default_factory=dict)


def cite_bookmark(cite_id: str) -> str:
    """每处引用的书签名：`PN_` + 12 位 cite_id（15 字符，字母开头，Word 上限 40）。"""
    return BOOKMARK_PREFIX + cite_id


def cite_id_from_bookmark(name: str) -> str | None:
    if name == BIB_BOOKMARK or not name.startswith(BOOKMARK_PREFIX):
        return None
    cid = name[len(BOOKMARK_PREFIX) :]
    return cid or None


def _q(tag: str) -> str:
    return f"{{{NAMESPACE}}}{tag}"


def parse(xml: str | None) -> Trace | None:
    """没有痕迹（缺失、空串、坏 XML、别的根元素）返回 None；未知元素与属性忽略。"""
    if not xml or not xml.strip():
        return None
    try:
        root = ET.fromstring(xml.strip())
    except ET.ParseError:
        log.warning("接管痕迹部件不是合法 XML，按没有处理")
        return None
    if root.tag != _q("papernest-trace"):
        return None
    tr = Trace(style=root.get("style") or None, created=root.get("created") or "")
    for el in root:
        if el.tag == _q("cite"):
            cid = el.get("id")
            if cid:
                keys = tuple(k for k in (el.get("keys") or "").split(";") if k)
                tr.cites.append(TraceCite(cid, keys, el.get("text") or ""))
        elif el.tag == _q("ref"):
            key = el.get("key")
            try:
                n = int(el.get("n") or "")
            except ValueError:
                continue
            if key:
                tr.refs.append(TraceRef(n, key))
        elif el.tag == _q("item"):
            key = el.get("key")
            if not key:
                continue
            try:
                csl = json.loads(el.text or "")
            except json.JSONDecodeError:
                log.warning("痕迹 item %s 的 CSL-JSON 快照损坏，已忽略", key)
                continue
            if isinstance(csl, dict):
                tr.items[key] = ItemSnapshot(el.get("doi") or None, csl)
    return tr


def serialize(trace: Trace) -> str:
    """确定性输出：同一 Trace 字节相同。"""
    ET.register_namespace("", NAMESPACE)
    root = ET.Element(_q("papernest-trace"))
    root.set("version", VERSION)
    if trace.style:
        root.set("style", trace.style)
    if trace.created:
        root.set("created", trace.created)
    for c in trace.cites:
        ET.SubElement(root, _q("cite"), {"id": c.id, "keys": ";".join(c.keys), "text": c.text})
    for r in trace.refs:
        ET.SubElement(root, _q("ref"), {"n": str(r.n), "key": r.key})
    for key, snap in trace.items.items():
        el = ET.SubElement(root, _q("item"), {"key": key, "doi": snap.doi or ""})
        el.text = json.dumps(snap.csl, ensure_ascii=False, sort_keys=True)
    return ET.tostring(root, encoding="unicode")


def pick_part(xmls: list[str]) -> str | None:
    """多个痕迹部件取第一个有效的。供端口层调用。"""
    for x in xmls:
        if parse(x) is not None:
            return x
    return None


def key_by_number(trace: Trace) -> dict[int, str]:
    """`ref` 行：原参考文献编号 → citekey（编号重复取先出现的）。"""
    out: dict[int, str] = {}
    for r in trace.refs:
        out.setdefault(r.n, r.key)
    return out
