"""设置页的数据整理（无 Qt，规格 10c 第 6 段约定）。"""

from __future__ import annotations

import json
from datetime import datetime

from papernest.core.models import LibraryConfig
from papernest.core.state import UsageSummaryRow
from papernest.interfaces.gui import settings_data as sd
from papernest.services.doctor import DoctorIssue
from papernest.services.settings import EDITABLE_SECTIONS


def _form() -> dict[str, sd.FieldSpec]:
    cfg = LibraryConfig().model_dump(mode="json")
    return {f.key: f for sec in sd.config_form(cfg) for f in sec.fields}


def test_config_form_sections_and_kinds() -> None:
    cfg = LibraryConfig().model_dump(mode="json")
    secs = sd.config_form(cfg)
    assert [s.name for s in secs] == list(EDITABLE_SECTIONS)
    assert secs[0].label == "LLM"
    f = _form()
    assert f["llm.model_extract"].kind == "str" and f["llm.model_extract"].label == "抽取档模型"
    assert f["llm.max_concurrency"].kind == "int"
    assert f["ingest.title_duplicate_threshold"].kind == "float"
    assert f["ingest.skip_non_journal"].kind == "bool"
    assert f["ingest.exclude_folder_names"].kind == "list"
    assert f["word.cite_position"].kind == "choice"
    assert f["word.cite_position"].choices == ("before_punct", "after_punct")
    assert f["note.sections"].kind == "readonly"
    # 没有中文名的键只显示键名
    assert all(spec.label for spec in f.values())


def test_every_field_has_chinese_label() -> None:
    missing = [k for k in _form() if k not in sd.FIELD_LABELS]
    assert not missing, missing


def test_wire_and_parse_roundtrip() -> None:
    assert sd.wire_value("bool", True) == "true"
    assert sd.wire_value("int", 30) == "30"
    assert sd.wire_value("str", "a b") == "a b"
    assert json.loads(sd.wire_value("list", ["a", "b"])) == ["a", "b"]
    assert sd.parse_input("int", " 12 ") == 12
    assert sd.parse_input("float", "0.5") == 0.5
    assert sd.parse_input("list", "a，b, ,c") == ["a", "b", "c"]
    assert sd.same_value("float", 1, 1.0)
    assert sd.value_text("choice", "after_punct") == "标点后"
    assert sd.value_text("bool", False) == "关"


def test_vocab_preview_table() -> None:
    text = "journals:\n- name: Joule\n  top: true\n- name: Science\n  abbr: Science\n"
    t = sd.vocab_preview(text)
    assert t.columns == ["分组", "name", "top", "abbr"]
    assert t.rows == [["journals", "Joule", "是", ""], ["journals", "Science", "", "Science"]]
    t2 = sd.vocab_preview("prefixes:\n- in situ\nmethods: []\n")
    assert t2.columns == ["分组", "值"] and t2.rows == [["prefixes", "in situ"]]


def test_error_line_and_short_error() -> None:
    assert sd.error_line({"line": 3}) == 3
    assert sd.error_line({"line": 0}) is None
    assert sd.error_line(None) is None
    msg = (
        "tags.yaml 不是合法的 YAML：while parsing a block mapping\n"
        '  in "<unicode string>", line 81, column 3:\n'
        "    - name: x\n      ^\nexpected <block end>, but found '-'\n"
    )
    assert sd.short_error(msg) == (
        "tags.yaml 不是合法的 YAML：while parsing a block mapping"
        " expected <block end>, but found '-'"
    )
    assert sd.short_error("单行") == "单行"


def test_group_issues() -> None:
    issues = [
        DoctorIssue(code="a", severity="info", message="提示一"),
        DoctorIssue(code="b", severity="error", message="坏了", citekeys=["k1", "k2", "k3", "k4"]),
        DoctorIssue(code="c", severity="warning", message="注意"),
    ]
    g = sd.group_issues(issues, show_all=False)
    assert [x.label for x in g] == ["错误", "警告"]
    assert [x.label for x in sd.group_issues(issues, show_all=True)] == ["错误", "警告", "提示"]
    assert sd.issue_text(issues[1]) == "坏了：k1、k2、k3 等 4 篇"
    dup = DoctorIssue(code="d", severity="warning", message="k1 与 k2 相似", citekeys=["k1", "k2"])
    assert sd.issue_text(dup) == "k1 与 k2 相似"


def test_usage_rows_and_since() -> None:
    rows = [
        UsageSummaryRow(
            tier="extract", model="m", calls=2, prompt_tokens=1500, completion_tokens=10
        ),
        UsageSummaryRow(
            tier="summarize", model="m", calls=1, prompt_tokens=500, completion_tokens=5
        ),
    ]
    out = sd.usage_rows(rows)
    assert out[0] == ["抽取档", "m", "2", "1,500", "10"]
    assert out[-1] == ["合计", "", "3", "2,000", "15"]
    assert sd.usage_rows([]) == []
    now = datetime(2026, 12, 11, 12, 0)
    assert sd.usage_since("7d", now) == datetime(2026, 12, 4, 12, 0)
    assert sd.usage_since("all", now) is None


def test_trash_helpers() -> None:
    assert sd.trash_time("2026-12-11T09:05:00") == "2026-12-11 09:05"
    assert sd.trash_time(None) == "—"
    assert (
        sd.trash_summary(["notes/a.md", "papers/a.pdf", "text/a.txt"]) == "a.md、a.pdf 等 3 个文件"
    )
    assert sd.operation_label("delete") == "删除"
    assert sd.operation_label("unknown-op") == "unknown-op"
