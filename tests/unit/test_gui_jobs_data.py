"""任务对话框结果区的纯函数（不需要 PySide6）：导入题录分组、通用"键：值"渲染、条目键的说法。"""

from __future__ import annotations

import json

from papernest.interfaces.gui.jobs_data import (
    error_group,
    item_label,
    plain_lines,
    plain_text,
    raw_json,
    result_groups,
)

META_RESULT = {
    "created": [
        {
            "key": "file:1",
            "citekey": "2024-Fict-A",
            "title": "Fictional A",
            "note_basis": "metadata",
        },
        {
            "key": "file:2",
            "citekey": "2024-Fict-B",
            "title": "Fictional B",
            "note_basis": "abstract",
            "warnings": ["摘要过短"],
        },
    ],
    "duplicates": [
        {"key": "file:3", "title": "Dup", "match": "2020-Old-C", "layer": "doi"},
        {"key": "file:4", "title": None, "layer": "batch", "detail": "同一批里已有相同的条目"},
    ],
    "reviews": [{"key": "doi:10.9999/x.1", "item_id": "r1", "reason": "doi_mismatch"}],
    "failed": [{"key": "doi:10.9999/x.2", "reason": "查询失败：超时"}],
    "invalid": [{"key": "file:9", "reason": "没有标题也没有 DOI"}],
    "llm_calls": 1,
    "warnings": [],
}


def test_meta_groups() -> None:
    groups = result_groups("ingest_meta", META_RESULT)
    assert [(g.title, g.count) for g in groups] == [
        ("新建", 2),
        ("重复", 2),
        ("待审核", 1),
        ("失败", 1),
        ("无效", 1),
        ("其他", None),
    ]
    created = groups[0].lines
    assert created[0].text == "Fictional A" and created[0].citekey == "2024-Fict-A"
    assert created[0].sub == "2024-Fict-A · 只有题录"
    assert created[2].text == "提示：摘要过短" and created[2].indent == 1
    dup = groups[1].lines
    assert dup[0].citekey == "2020-Old-C" and dup[0].sub == "已在库 2020-Old-C · DOI 相同"
    assert dup[1].text == "文件第 4 条" and dup[1].citekey is None
    assert groups[2].lines[0].text == "10.9999/x.1"
    assert groups[2].lines[0].sub == "DOI 与查到的记录对不上"
    assert groups[4].lines[0].text == "文件第 9 条"
    assert groups[5].lines[-1].text == "调用 LLM 1 次"


def test_meta_groups_cap() -> None:
    created = [
        {"key": f"file:{i}", "citekey": f"c{i}", "title": f"T{i}", "note_basis": "metadata"}
        for i in range(60)
    ]
    groups = result_groups("ingest_meta", {"created": created})
    assert groups[0].count == 60
    assert len(groups[0].lines) == 51 and groups[0].lines[-1].text == "……另 10 条"


def test_generic_lines_have_no_json_syntax() -> None:
    result = {
        "ingested": [{"citekey": "2024-Fict-A", "source": "a.pdf", "si": []}],
        "duplicates": [],
        "llm_calls": 2,
        "custom": {"ok": True, "names": ["x", "y"], "nothing": None},
    }
    groups = result_groups("ingest", result)
    assert len(groups) == 1
    texts = [("  " * ln.indent) + ln.text for ln in groups[0].lines]
    assert texts == [
        "入库（1 项）",
        "  · 2024-Fict-A",
        "    来源：a.pdf",
        "    SI：无",
        "重复：无",
        "LLM 调用次数：2",
        "custom：",
        "  ok：是",
        "  names：x、y",
        "  nothing：—",
    ]
    for t in texts:
        assert not any(ch in t for ch in '{}[]"')


def test_unparsable_meta_falls_back_to_plain() -> None:
    groups = result_groups("ingest_meta", {"created": "oops"})
    assert groups[0].title == "结果" and groups[0].lines[0].text == "新建：oops"


def test_item_label() -> None:
    assert item_label("file:12") == "文件第 12 条"
    assert item_label("doi:10.1/x") == "10.1/x"
    assert item_label("hit:run1:k9") == "查新候选 k9"
    assert item_label("weird") == "weird"


def test_error_and_raw() -> None:
    g = error_group({"code": "EXTERNAL_SERVICE", "message": "Crossref 超时", "details": {}})
    assert g.tone == "danger"
    assert [ln.text for ln in g.lines] == ["Crossref 超时", "错误码：EXTERNAL_SERVICE"]
    raw = raw_json({"a": 1}, None)
    assert json.loads(raw) == {"result": {"a": 1}}
    assert plain_text({}) == "（无）"
    assert plain_text({"paths": ["a", "b"]}) == "paths：a、b"
    assert plain_lines([1, 2])[0].text == "· 1"
