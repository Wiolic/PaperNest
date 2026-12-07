"""vocab/discovery.yaml 的模型、读写与 classify（规格 08 第 2.1、4.5 节）。全为虚构数据。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from papernest.core.errors import PaperNestError
from papernest.core.vocab import (
    DEFAULT_CATEGORIES,
    CategoryRule,
    DiscoveryConfig,
    DiscoveryField,
    Vocab,
    classify,
    load_discovery,
    parse_discovery,
    save_discovery,
)

RULES = list(DEFAULT_CATEGORIES)


def _field(**over: Any) -> dict[str, Any]:
    d: dict[str, Any] = {"name": "虚构领域", "queries": ["fictional query"], "journals": "top"}
    d.update(over)
    return d


def _bad(data: Any) -> str:
    with pytest.raises(PaperNestError) as e:
        parse_discovery(data)
    return e.value.code


def test_classify_category_no_substring_false_positive() -> None:
    for t in (
        "Iron oxide",
        "Irradiation",
        "Irregular pores",
        "Ruddlesden-Popper",
        "Rubber",
    ):
        assert classify(t, None, RULES, "title") not in ("Ir-based", "Ru-based", "Ir-Ru-mixed"), t
    for t in ("IrO2 catalyst", "Ir/C anode", "iridium oxide"):
        assert classify(t, None, RULES, "title") == "Ir-based", t
    assert classify("RuO2 for OER", None, RULES, "title") == "Ru-based"
    assert classify("Ir-Ru alloy", None, RULES, "title") == "Ir-Ru-mixed"
    assert classify("Ir and ruthenium oxide", None, RULES, "title") == "Ir-Ru-mixed"
    assert classify("Platinum nanoparticles", None, RULES, "title") == "Unclear"


def test_classify_fused_alloy_formulas() -> None:
    assert classify("RuIrOx nanoparticles", None, RULES, "title") == "Ir-Ru-mixed"
    assert classify("IrRuOx for OER", None, RULES, "title") == "Ir-Ru-mixed"
    assert classify("Ru0.5Ir0.5O2 solid solution", None, RULES, "title") == "Ir-Ru-mixed"
    assert classify("NiIrOx catalyst", None, RULES, "title") == "Ir-based"
    assert classify("CoRuOx catalyst", None, RULES, "title") == "Ru-based"
    # 拆不成元素序列的词仍不中
    for t in ("Iron", "Irradiation", "Irregular", "Ruddlesden", "Rubber"):
        assert classify(t, None, RULES, "title") not in ("Ir-based", "Ru-based", "Ir-Ru-mixed"), t


def test_classify_on_title_abstract() -> None:
    assert classify("A catalyst", "uses IrO2", RULES, "title") == "Unclear"
    assert classify("A catalyst", "uses IrO2", RULES, "title_abstract") == "Ir-based"
    assert classify("A catalyst", None, RULES, "title_abstract") == "Unclear"


def test_defaults_and_both_pattern_forms() -> None:
    cfg = parse_discovery({"fields": [_field()]})
    f = cfg.fields[0]
    assert [c.name for c in f.categories] == ["Ir-Ru-mixed", "Ir-based", "Ru-based", "Non-PGM"]
    assert (f.backfill_years, f.search_scope, f.classify_on) == (5, "title_abstract", "title")
    assert f.work_types == ["article", "review"] and f.authors == [] and f.description == ""
    assert cfg.source_overrides == {}
    r1 = CategoryRule(name="A", pattern="x")
    r2 = CategoryRule(name="A", patterns=["x"])
    assert r1.all_patterns == r2.all_patterns == ["x"]
    assert classify("x y", None, [CategoryRule(name="B", patterns=["x", "z"]), r1], "title") == "A"


def test_empty_config() -> None:
    assert parse_discovery(None).fields == []
    assert parse_discovery({}).fields == []


@pytest.mark.parametrize(
    "rule",
    [
        {"name": "A", "pattern": "x", "patterns": ["x"]},  # 都给
        {"name": "A"},  # 都不给
        {"name": "A", "pattern": "(unclosed"},  # 非法正则
        {"name": "A", "pattern": "a" * 301},  # 太长
        {"name": "Unclear", "pattern": "x"},
        {"name": "A", "patterns": []},
        {"name": "A", "pattern": "x", "bogus": 1},
    ],
)
def test_bad_category_rules(rule: dict[str, Any]) -> None:
    assert _bad({"fields": [_field(categories=[rule])]}) == "config_invalid"


def test_regex_length_boundary() -> None:
    CategoryRule(name="A", pattern="a" * 300)


def test_duplicate_field_name_and_strip() -> None:
    assert _bad({"fields": [_field(), _field(name=" 虚构领域 ")]}) == "config_invalid"
    cfg = parse_discovery({"fields": [_field(name="  X "), _field(name="x")]})
    assert [f.name for f in cfg.fields] == ["X", "x"]  # 大小写敏感


@pytest.mark.parametrize(
    "over",
    [
        {"queries": []},
        {"queries": [""]},
        {"queries": ["a" * 201]},
        {"journals": "all"},
        {"search_scope": "fulltext"},
        {"classify_on": "abstract"},
        {"name": "  "},
        {"bogus": 1},
    ],
)
def test_bad_fields(over: dict[str, Any]) -> None:
    assert _bad({"fields": [_field(**over)]}) == "config_invalid"
    assert _bad([1]) == "config_invalid"
    assert _bad({"fields": [], "bogus": 1}) == "config_invalid"


def test_queries_comma_replaced() -> None:
    f = parse_discovery({"fields": [_field(queries=["a,b ,  c", "x\u00a0 y"])]}).fields[0]
    assert f.queries == ["a b c", "x y"]


def test_journals_list_and_overrides() -> None:
    cfg = parse_discovery(
        {
            "fields": [_field(journals=["Fictional J", "FJ"])],
            "source_overrides": {"Fictional J": "S1"},
        }
    )
    assert cfg.fields[0].journals == ["Fictional J", "FJ"]
    assert cfg.source_overrides == {"Fictional J": "S1"}


def test_roundtrip_deterministic(tmp_path: Path) -> None:
    cfg = DiscoveryConfig(
        fields=[
            DiscoveryField.model_validate(
                _field(description="中文描述", journals=["甲刊"], classify_on="title_abstract")
            )
        ],
        source_overrides={"甲刊": "S9"},
    )
    save_discovery(tmp_path, cfg)
    first = (tmp_path / "discovery.yaml").read_bytes()
    assert b"\r" not in first and "中文描述".encode() in first
    loaded = load_discovery(tmp_path)
    assert loaded == cfg
    save_discovery(tmp_path, loaded)
    assert (tmp_path / "discovery.yaml").read_bytes() == first
    # 简写与全写各自保持
    d = parse_discovery({"fields": [_field(categories=[{"name": "A", "pattern": "x"}])]})
    save_discovery(tmp_path, d)
    assert "pattern: x" in (tmp_path / "discovery.yaml").read_text(encoding="utf-8")
    assert load_discovery(tmp_path) == d


def test_load_missing_and_invalid(tmp_path: Path) -> None:
    assert load_discovery(tmp_path).fields == []
    (tmp_path / "discovery.yaml").write_text("fields: [unclosed", encoding="utf-8")
    with pytest.raises(PaperNestError) as e:
        load_discovery(tmp_path)
    assert e.value.code == "config_invalid"


def test_vocab_save_does_not_touch_discovery(small_lib_path: Path) -> None:
    vdir = small_lib_path / "vocab"
    f = vdir / "discovery.yaml"
    f.write_text("fields: []\n# 手写注释\n", encoding="utf-8")
    before = (f.read_bytes(), f.stat().st_mtime_ns)
    Vocab.load(vdir).save()
    assert (f.read_bytes(), f.stat().st_mtime_ns) == before


def test_fixture_library_discovery_loads(small_lib_path: Path) -> None:
    cfg = load_discovery(small_lib_path / "vocab")
    assert cfg.fields[0].name == "虚构催化剂" and cfg.fields[0].journals == "top"
    assert len(cfg.fields[0].queries) == 2
