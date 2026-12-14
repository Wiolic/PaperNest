"""services/word/store（规格 10 第 2.3 节）。"""

from __future__ import annotations

from papernest.services.word.store import (
    NAMESPACE,
    CiteEntry,
    DocStore,
    ItemSnapshot,
    parse,
    pick_part,
    serialize,
)


def _sample() -> DocStore:
    return DocStore(
        style="american-chemical-society",
        cites=[
            CiteEntry("3fa9c01b7d2e", ("2024-JACS-Foo-Bar", "2023-Science-Baz")),
            CiteEntry("0123456789ab", ("2022-Nature-Qux",)),
        ],
        items={
            "2024-JACS-Foo-Bar": ItemSnapshot(
                "10.1021/jacs.4c00001", {"id": "x", "title": "带 <&> 的标题"}
            ),
            "2022-Nature-Qux": ItemSnapshot(None, {"id": "y", "type": "article-journal"}),
        },
    )


def test_roundtrip_and_deterministic() -> None:
    store = _sample()
    xml = serialize(store)
    assert NAMESPACE in xml
    back = parse(xml)
    assert back == store
    assert serialize(back) == xml


def test_empty_parts_are_empty_store() -> None:
    for blank in (None, "", "   \n"):
        assert parse(blank) == DocStore()


def test_broken_or_foreign_xml_is_empty() -> None:
    assert parse("<papernest") == DocStore()
    assert parse('<other xmlns="urn:x"/>') == DocStore()


def test_unknown_elements_and_attributes_ignored_and_dropped() -> None:
    xml = (
        f'<papernest xmlns="{NAMESPACE}" version="1" style="nature" future="1">'
        '<cite id="aaaaaaaaaaaa" keys="K1;K2" color="red"/>'
        '<mystery><cite id="inner" keys="X"/></mystery>'
        '<item key="K1" doi="10.1/x" extra="1">{"id": "K1"}</item>'
        "</papernest>"
    )
    store = parse(xml)
    assert store.style == "nature"
    assert store.cites == [CiteEntry("aaaaaaaaaaaa", ("K1", "K2"))]
    assert list(store.items) == ["K1"]
    out = serialize(store)
    assert "future" not in out and "color" not in out and "mystery" not in out


def test_bad_snapshot_json_skipped() -> None:
    xml = f'<papernest xmlns="{NAMESPACE}"><item key="K" doi="">not json</item></papernest>'
    assert parse(xml).items == {}


def test_empty_doi_is_none() -> None:
    xml = serialize(DocStore(items={"K": ItemSnapshot(None, {"id": "K"})}))
    assert parse(xml).items["K"].doi is None


def test_pick_part() -> None:
    assert pick_part([]) == (None, [])
    assert pick_part(["<a/>"]) == ("<a/>", [])
    chosen, warnings = pick_part(["<a/>", "<b/>"])
    assert chosen == "<a/>"
    assert len(warnings) == 1 and "2" in warnings[0]


def test_adopted_roundtrip_and_ignore_bad_source() -> None:
    from papernest.services.word.store import Adopted

    store = DocStore(style="nature", adopted=Adopted("2026-12-14T10:00:00", "superscript"))
    xml = serialize(store)
    assert parse(xml) == store
    assert serialize(parse(xml)) == xml
    assert parse(xml.replace('from="superscript"', 'from="bogus"')).adopted is None
    assert serialize(DocStore(style="nature")).count("adopted") == 0
