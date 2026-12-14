"""services/word/trace（规格 10f 第 6 节）。"""

from __future__ import annotations

from papernest.services.word.store import ItemSnapshot
from papernest.services.word.trace import (
    BIB_BOOKMARK,
    NAMESPACE,
    Trace,
    TraceCite,
    TraceRef,
    cite_bookmark,
    cite_id_from_bookmark,
    key_by_number,
    parse,
    pick_part,
    serialize,
)


def _sample() -> Trace:
    return Trace(
        style="american-chemical-society",
        created="2026-12-14T10:00:00",
        cites=[
            TraceCite("3fa9c01b7d2e", ("K1", "K2"), "2,3"),
            TraceCite("0123456789ab", ("K3",), "4"),
        ],
        refs=[TraceRef(1, "K1"), TraceRef(2, "K2")],
        items={"K1": ItemSnapshot("10.1021/jacs.4c00001", {"id": "x", "title": "带 <&> 的标题"})},
    )


def test_roundtrip_deterministic() -> None:
    tr = _sample()
    xml = serialize(tr)
    assert NAMESPACE in xml
    assert parse(xml) == tr
    assert serialize(parse(xml)) == xml  # type: ignore[arg-type]


def test_missing_or_foreign_is_none() -> None:
    for bad in (None, "", "  ", "<x", '<papernest xmlns="urn:papernest:word:v1"/>'):
        assert parse(bad) is None


def test_unknown_elements_ignored() -> None:
    xml = (
        f'<papernest-trace xmlns="{NAMESPACE}" version="1" future="1">'
        '<cite id="aaaaaaaaaaaa" keys="K1;K2" text="1" color="red"/>'
        '<mystery><cite id="inner" keys="X"/></mystery>'
        '<ref n="x" key="K1"/><ref n="2" key="K2"/>'
        '<item key="K1" doi="">not json</item>'
        "</papernest-trace>"
    )
    tr = parse(xml)
    assert tr is not None
    assert [c.id for c in tr.cites] == ["aaaaaaaaaaaa"]
    assert tr.refs == [TraceRef(2, "K2")] and tr.items == {}


def test_no_environment_info() -> None:
    xml = serialize(_sample())
    for word in ("C:\\", "Users", "/home"):
        assert word not in xml


def test_bookmarks() -> None:
    name = cite_bookmark("3fa9c01b7d2e")
    assert name == "PN_3fa9c01b7d2e" and len(name) == 15
    assert cite_id_from_bookmark(name) == "3fa9c01b7d2e"
    assert cite_id_from_bookmark(BIB_BOOKMARK) is None
    assert cite_id_from_bookmark("other") is None


def test_pick_part_and_key_by_number() -> None:
    good = serialize(_sample())
    assert pick_part(["<bad", good]) == good
    assert pick_part([]) is None
    tr = Trace(refs=[TraceRef(1, "A"), TraceRef(1, "B")])
    assert key_by_number(tr) == {1: "A"}
