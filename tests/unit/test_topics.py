"""主题综述（规格 07 第 3 节）。样例来自 library_small 的临时副本；LLM 用替身，不触网。"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from docx import Document
from docx.oxml.ns import qn
from pydantic import ValidationError

from papernest.adapters.llm import OpenAICompatLLM
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import LlmCfg, Section
from papernest.core.note_io import dump_note, read_note
from papernest.prompts import topic_draft as P
from papernest.services import topics_docx
from papernest.services.context import ServiceContext
from papernest.services.jobs import NullJob, get_kind
from papernest.services.papers import PaperSelection
from papernest.services.topics import (
    DraftParams,
    apply_save_topic,
    build_digest,
    check_topic,
    export_topic_docx,
    list_topics,
    plan_save_topic,
    read_topic,
    run_draft_topic,
    topic_slug,
)
from tests.helpers.fake_llm import FakeOpenAITransport

RUTH = "2021-JACS-Ruthenium-Acid-Stability"  # 电催化
NICKEL = "2023-JACS-Nickel-Catalyst-Selective"  # 电催化、单原子，体系 Ni-N-C
HYB = "2022-Nature-Hybrid-Membrane-Design"  # 膜
HYB2 = "2022-Nature-Hybrid-Membrane-Design-2"  # 与 HYB 标题几乎相同
QD = "2024-ACSNano-Quantum-Dot-Array"


class RecLLM:
    def __init__(self, reply: dict[str, Any]) -> None:
        self.reply = reply
        self.calls: list[tuple[str, str, str]] = []

    def complete_json(self, tier: Any, system: str, user: str, schema: Any, **kw: Any) -> Any:
        self.calls.append((tier, system, user))
        return schema.model_validate(self.reply)

    def complete_text(self, *a: Any, **k: Any) -> str:
        raise AssertionError


def set_sections(ctx: ServiceContext, ck: str, **content: str) -> None:
    lib = ctx.library
    note = read_note(lib.note_path(ck), lib.config.note.sections)
    sections = [s for s in note.sections if s.id not in content]
    for sid, text in content.items():
        heading = next(c.heading for c in lib.config.note.sections if c.id == sid)
        sections.append(Section(id=sid, heading=heading, content=text))
    lib.atomic_write(lib.note_path(ck), dump_note(note.model_copy(update={"sections": sections})))
    ctx.index.sync()


def open_ctx(lib: Path, llm: Any = None) -> ServiceContext:
    ctx = ServiceContext.open(lib)
    ctx.llm = llm
    return ctx


def good_draft(*keys: str) -> dict[str, Any]:
    a, b = keys[0], keys[-1]
    return {
        "groups": [
            {
                "heading": "催化剂设计",
                "summary": "小结一",
                "points": [{"text": "要点一", "citekeys": [a, b]}],
            }
        ],
        "trends": {"summary": "趋势小结", "points": [{"text": "趋势要点", "citekeys": [a]}]},
        "gaps": ["资料不足：缺长期稳定性"],
    }


# ---- slug ----


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("碱性 OER 催化剂", "碱性-OER-催化剂"),
        ("a/b\\c:d*e?f", "abcdef"),
        ('  ..my "topic"..  ', "my-topic"),
        ("../../etc/passwd", "etcpasswd"),
        ("中文名字", "中文名字"),
    ],
)
def test_topic_slug_sanitizes(name: str, slug: str) -> None:
    assert topic_slug(name) == slug


@pytest.mark.parametrize("name", ["", "   ", "...", '<>:"/\\|?*', "con", "NUL", "com1", "Lpt9.txt"])
def test_topic_slug_rejects(name: str) -> None:
    with pytest.raises(PaperNestError) as ei:
        topic_slug(name)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_topic_slug_rejects_too_long() -> None:
    with pytest.raises(PaperNestError) as ei:
        topic_slug("长" * 81)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_new_topic_save_plan_counts_all_lines_as_added(small_lib_path: Path) -> None:
    ctx = open_ctx(small_lib_path)
    plan = plan_save_topic(ctx, "全新综述", "# 标题\n\n正文一行\n")
    assert not plan.exists
    assert (plan.added_lines, plan.removed_lines) == (3, 0)
    assert any(ln == "+# 标题" for ln in plan.diff)
    assert not any("覆盖" in w for w in plan.warnings)


def test_upload_filename_sanitized_and_no_overwrite(small_lib_path: Path) -> None:
    """主题名含路径分隔符时不得写到 topics/ 之外；已存在的综述不得被静默覆盖。"""
    ctx = open_ctx(small_lib_path)
    plan = plan_save_topic(ctx, "../../evil", "# x\n")
    assert plan.path == "topics/evil.md"
    path = apply_save_topic(ctx, plan)
    assert path.parent == small_lib_path / "topics"
    assert not (small_lib_path.parent / "evil.md").exists()
    # 同名再存：plan 里明确标出是覆盖，且带 diff 摘要，不是悄悄覆盖
    again = plan_save_topic(ctx, "../../evil", "# y\n")
    assert again.exists
    assert (again.added_lines, again.removed_lines) == (1, 1)
    assert any("覆盖" in w for w in again.warnings)
    assert path.read_text(encoding="utf-8") == "# x\n"  # plan 不写


# ---- digest ----


def test_digest_requires_condition(small_lib_path: Path) -> None:
    ctx = open_ctx(small_lib_path)
    for sel in (
        PaperSelection(),
        PaperSelection(years=(2020, 2024)),
        PaperSelection(top_journals=True),
    ):
        with pytest.raises(PaperNestError) as ei:
            build_digest(ctx, sel)
        assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    # citekeys 单独给算（真实对比用 --citekey 列表）
    assert [p.citekey for p in build_digest(ctx, PaperSelection(citekeys=[RUTH])).papers] == [RUTH]


def test_digest_fields_empty_sections_and_order(small_lib_path: Path) -> None:
    ctx = open_ctx(small_lib_path)
    set_sections(ctx, RUTH, method_points="RDE 测试，0.5 M H2SO4", key_results="<!-- 待补 -->")
    set_sections(ctx, NICKEL, method_points="", key_results="过电位 320 mV")
    d = build_digest(ctx, PaperSelection(tags=["电催化"]))
    cks = [p.citekey for p in d.papers]
    assert RUTH in cks and NICKEL in cks
    years = [p.year for p in d.papers if p.year is not None]
    assert years == sorted(years)  # (year, citekey) 排序
    by = {p.citekey: p for p in d.papers}
    assert by[RUTH].method_points == "RDE 测试，0.5 M H2SO4"
    assert by[RUTH].key_results == ""  # 以 <!-- 开头视为空
    assert by[NICKEL].method_points == "" and by[NICKEL].key_results == "过电位 320 mV"
    assert by[NICKEL].system == "Ni-N-C"
    assert by[RUTH].journal and by[RUTH].year == 2021 and by[RUTH].title


def test_digest_tags_case_insensitive_and_regex(small_lib_path: Path) -> None:
    ctx = open_ctx(small_lib_path)
    assert {p.citekey for p in build_digest(ctx, PaperSelection(tags=["单原子"])).papers} == {
        NICKEL
    }
    d = build_digest(ctx, PaperSelection(title_regex="^quantum"))
    assert [p.citekey for p in d.papers] == [QD]
    with pytest.raises(PaperNestError) as ei:
        build_digest(ctx, PaperSelection(title_regex="("))
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_digest_flags_near_duplicate_titles(small_lib_path: Path) -> None:
    ctx = open_ctx(small_lib_path)
    d = build_digest(ctx, PaperSelection(tags=["膜"]))
    assert {p.citekey for p in d.papers} == {HYB, HYB2}
    assert len(d.duplicates) == 1
    assert {d.duplicates[0].a, d.duplicates[0].b} == {HYB, HYB2}
    assert d.duplicates[0].similarity >= 0.90
    # 不相似的不报
    assert build_digest(ctx, PaperSelection(tags=["电催化"])).duplicates == []


# ---- P08 ----


def test_draft_user_message_and_markdown(small_lib_path: Path) -> None:
    llm = RecLLM(good_draft(RUTH, NICKEL))
    ctx = open_ctx(small_lib_path, llm)
    set_sections(ctx, RUTH, method_points="RDE 测试", key_results="")
    res = run_draft_topic(
        ctx,
        DraftParams(name="酸性 OER", selection=PaperSelection(citekeys=[RUTH, NICKEL])),
        NullJob(),
    )
    tier, system, user = llm.calls[0]
    assert tier == "summarize"
    assert RUTH in user and NICKEL in user and "Ni-N-C" in user and "RDE 测试" in user
    assert P.EMPTY_SECTION in user  # 空节明示，不留白
    assert "资料不足" in system and "3 到 6 类" in system and P.TRENDS_HEADING in system
    assert res.slug == "酸性-OER"
    path = small_lib_path / "exports" / "topics" / "酸性-OER.draft.md"
    assert Path(res.draft_path) == path
    md = path.read_text(encoding="utf-8")
    assert md == res.markdown
    assert "## 催化剂设计" in md and "### 要点" in md
    assert f"- 要点一 [[{RUTH}]] [[{NICKEL}]]" in md
    assert f"## {P.TRENDS_HEADING}" in md
    assert "资料不足：缺长期稳定性" in md
    assert not (small_lib_path / "topics" / "酸性-OER.md").exists()  # 初稿不写进真源
    assert check_topic(ctx, md).ok


def test_draft_user_message_lists_duplicates(small_lib_path: Path) -> None:
    llm = RecLLM(good_draft(HYB, HYB2))
    ctx = open_ctx(small_lib_path, llm)
    res = run_draft_topic(
        ctx, DraftParams(name="膜", selection=PaperSelection(tags=["膜"])), NullJob()
    )
    assert "疑似重复" in llm.calls[0][2]
    assert len(res.duplicates) == 1


def test_draft_rejects_empty_and_unconditioned(small_lib_path: Path) -> None:
    ctx = open_ctx(small_lib_path, RecLLM(good_draft("a")))
    with pytest.raises(PaperNestError) as ei:
        run_draft_topic(
            ctx, DraftParams(name="x", selection=PaperSelection(tags=["不存在"])), NullJob()
        )
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError) as ei:
        run_draft_topic(ctx, DraftParams(name="x"), NullJob())
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert get_kind("topic_draft").params_model is DraftParams


def test_draft_schema_rejects_out_of_digest_and_empty_citekeys() -> None:
    schema = P.schema_for(["a", "b"])
    ok = {"groups": [{"heading": "g", "points": [{"text": "t", "citekeys": ["a"]}]}]}
    schema.model_validate(ok)
    for bad in (
        {"groups": [{"heading": "g", "points": [{"text": "t", "citekeys": ["zzz"]}]}]},
        {"groups": [{"heading": "g", "points": [{"text": "t", "citekeys": []}]}]},
        {"groups": [{"heading": "g", "points": [{"text": "t"}]}]},
        {
            "groups": [{"heading": "g", "points": []}],
            "trends": {"points": [{"text": "t", "citekeys": ["x"]}]},
        },
        {"groups": []},
    ):
        with pytest.raises(ValidationError):
            schema.model_validate(bad)
    # 也支持 validation context
    with pytest.raises(ValidationError):
        P.TopicDraft.model_validate(ok, context={"citekeys": ["b"]})


def test_draft_schema_tolerates_shape_drift() -> None:
    d = P.schema_for(["a", "b"]).model_validate(
        {
            "groups": [
                {"title": "g", "points": {"point": "t", "citations": "[[a]], b"}},
            ],
            "trends": "只有一段话",
            "gaps": "单个字符串",
        }
    )
    assert d.groups[0].heading == "g"
    assert d.groups[0].points[0].citekeys == ["a", "b"]
    assert d.trends.summary == "只有一段话"
    assert d.gaps == ["单个字符串"]


def test_draft_out_of_range_citekey_goes_to_correction_round(small_lib_path: Path) -> None:
    bad = good_draft(RUTH, NICKEL)
    bad["groups"][0]["points"][0]["citekeys"] = [RUTH, "2099-Fake-Paper"]
    tr = FakeOpenAITransport(
        [
            json.dumps(bad, ensure_ascii=False),
            json.dumps(good_draft(RUTH, NICKEL), ensure_ascii=False),
        ]
    )
    llm = OpenAICompatLLM(
        LlmCfg(base_url="https://x.example/v1"),
        "sk-test",
        http_client=httpx.Client(transport=tr),
        sleep=lambda s: None,
    )
    ctx = open_ctx(small_lib_path, llm)
    logs: list[str] = []

    class Job(NullJob):
        def log(self, text: str) -> None:
            logs.append(text)

    res = run_draft_topic(
        ctx, DraftParams(name="x", selection=PaperSelection(citekeys=[RUTH, NICKEL])), Job()
    )
    assert len(tr.bodies) == 2  # 第二轮是修正轮
    assert "2099-Fake-Paper" in json.dumps(tr.bodies[1], ensure_ascii=False)
    assert any("修正轮" in ln for ln in logs)
    assert "2099-Fake-Paper" not in res.markdown


def test_draft_cap(small_lib_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import papernest.services.topics as T

    monkeypatch.setattr(T, "MAX_DRAFT_PAPERS", 1)
    ctx = open_ctx(small_lib_path, RecLLM(good_draft("a")))
    with pytest.raises(PaperNestError) as ei:
        run_draft_topic(
            ctx, DraftParams(name="x", selection=PaperSelection(tags=["电催化"])), NullJob()
        )
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


# ---- check / save / list / read ----


def test_check_topic_reports_missing(small_lib_path: Path) -> None:
    ctx = open_ctx(small_lib_path)
    c = check_topic(ctx, f"见 [[{RUTH}]] 与 [[{RUTH}]]、[[2099-Nope]]；[[{QD}|别名]]")
    assert c.citekeys == [RUTH, "2099-Nope", QD]
    assert c.missing == ["2099-Nope"]
    assert not c.ok
    assert check_topic(ctx, "没有引用").ok


def test_save_plan_apply_and_list_read(small_lib_path: Path) -> None:
    ctx = open_ctx(small_lib_path)
    md = f"# 综述\r\n\r\n- 要点 [[{RUTH}]] [[2099-Nope]]\r\n"
    plan = plan_save_topic(ctx, "我的综述", md)
    assert not plan.exists and plan.path == "topics/我的综述.md"
    assert plan.check.missing == ["2099-Nope"]
    assert any("2099-Nope" in w for w in plan.warnings)
    assert not (small_lib_path / "topics" / "我的综述.md").exists()
    path = apply_save_topic(ctx, plan)
    raw = path.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n") and not raw.endswith(b"\n\n")
    assert read_topic(ctx, "我的综述") == raw.decode("utf-8")
    info = list_topics(ctx)
    assert [(t.slug, t.citekeys, t.missing, t.has_docx) for t in info] == [
        ("我的综述", 2, 1, False)
    ]
    # 覆盖：diff 摘要
    plan2 = plan_save_topic(ctx, "我的综述", "# 综述\n\n- 新要点\n")
    assert plan2.exists and plan2.added_lines >= 1 and plan2.removed_lines >= 1
    assert any(ln.startswith("-") for ln in plan2.diff)
    with pytest.raises(PaperNestError) as ei:
        read_topic(ctx, "不存在的")
    assert ei.value.code == ErrorCode.SOURCE_MISSING


def test_save_empty_rejected(small_lib_path: Path) -> None:
    ctx = open_ctx(small_lib_path)
    with pytest.raises(PaperNestError) as ei:
        plan_save_topic(ctx, "x", "  \n\n")
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_apply_save_stale_plan_rejected(small_lib_path: Path) -> None:
    ctx = open_ctx(small_lib_path)
    plan = plan_save_topic(ctx, "t", "# 第一版\n")
    # 预览之后别处先写了同名综述
    (small_lib_path / "topics").mkdir(exist_ok=True)
    (small_lib_path / "topics" / "t.md").write_text("# 别人写的\n", encoding="utf-8")
    with pytest.raises(PaperNestError) as ei:
        apply_save_topic(ctx, plan)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert "预览之后" in ei.value.message
    assert (small_lib_path / "topics" / "t.md").read_text(encoding="utf-8") == "# 别人写的\n"
    # 引用的笔记在预览后被删，也算库变了（check 结果不同）
    plan2 = plan_save_topic(ctx, "u", f"[[{QD}]]\n")
    (small_lib_path / "notes" / f"{QD}.md").unlink()
    with pytest.raises(PaperNestError):
        apply_save_topic(ctx, plan2)
    assert not (small_lib_path / "topics" / "u.md").exists()


# ---- docx ----

SAMPLE = f"""# 主题综述

## 分类一

这是正文，含 **粗体** 与引用 [[{RUTH}]]。
第二行接着写。

- 列表项一 [[{NICKEL}]]
* 列表项二

> 引用块 [[{QD}]]

---

| 方法 | 性能 |
| --- | --- |
| **RDE** | 320 mV [[{RUTH}]] |
| 其他 | - |

### 要点

尾段。
"""


def _read_docx(path: Path) -> Any:
    return Document(io.BytesIO(path.read_bytes()))


def test_export_docx_structure(small_lib_path: Path) -> None:
    ctx = open_ctx(small_lib_path)
    apply_save_topic(ctx, plan_save_topic(ctx, "综述甲", SAMPLE))
    res = export_topic_docx(ctx, "综述甲")
    path = small_lib_path / "exports" / "topics" / "综述甲.docx"
    assert Path(res.path) == path and path.is_file()
    assert res.warnings == [] and res.missing_citekeys == []
    doc = _read_docx(path)
    # 段落：1 一级 + 1 二级 + 正文 + 2 列表 + 1 引用 + 1 分隔线 + 1 三级 + 尾段
    assert len(doc.paragraphs) == res.paragraphs == 9
    assert len(doc.tables) == res.tables == 1
    texts = [p.text for p in doc.paragraphs]
    assert texts[0] == "主题综述" and doc.paragraphs[0].style.name == "Heading 1"
    assert doc.paragraphs[1].style.name == "Heading 2"
    assert (
        texts[2] == f"这是正文，含 粗体 与引用 [[{RUTH}]]。第二行接着写。"
    )  # 汉字间软换行不加空格
    assert [p.style.name for p in doc.paragraphs[3:5]] == ["List Bullet"] * 2
    body = doc.paragraphs[2]
    assert [r.bold for r in body.runs if r.text == "粗体"] == [True]
    cites = [r for p in doc.paragraphs for r in p.runs if r.text.startswith("[[")]
    assert len(cites) == 3
    for r in cites:
        assert r.italic is True and r.font.name == "Consolas"
        assert r.font.size.pt == 9.5 and str(r.font.color.rgb) == "445588"
    quote = doc.paragraphs[5]
    assert quote.paragraph_format.left_indent.pt == 18
    assert all(r.italic for r in quote.runs)
    assert "w:pBdr" in doc.paragraphs[6]._p.xml
    t = doc.tables[0]
    assert t.style.name == "Light Grid Accent 1"
    assert [c.text for c in t.rows[0].cells] == ["方法", "性能"]
    assert all(r.bold for c in t.rows[0].cells for r in c.paragraphs[0].runs)
    assert t.cell(1, 0).text == "RDE" and len(t.rows) == 3  # 分隔行被跳过
    assert any(r.italic for r in t.cell(1, 1).paragraphs[0].runs if r.text.startswith("[["))
    normal = doc.styles["Normal"]
    assert normal.font.size.pt == 10.5 and normal.font.name == "微软雅黑"
    assert normal.element.rPr.rFonts.get(qn("w:eastAsia")) == "微软雅黑"
    assert info_has_docx(ctx)


def info_has_docx(ctx: ServiceContext) -> bool:
    return list_topics(ctx)[0].has_docx


def test_export_docx_missing_citekey_still_generated(small_lib_path: Path) -> None:
    ctx = open_ctx(small_lib_path)
    apply_save_topic(ctx, plan_save_topic(ctx, "缺引用", f"正文 [[{RUTH}]] [[2099-Nope]]\n"))
    res = export_topic_docx(ctx, "缺引用")
    assert res.missing_citekeys == ["2099-Nope"]
    assert (small_lib_path / "exports" / "topics" / "缺引用.docx").is_file()


def test_export_docx_unsupported_syntax_warns_and_keeps_text(small_lib_path: Path) -> None:
    ctx = open_ctx(small_lib_path)
    md = (
        "##### 五级标题\n\n"
        "1. 有序项\n\n"
        "- 顶层\n  - 嵌套项\n\n"
        "![图](a.png)\n\n"
        "脚注[^1]\n\n"
        "```\ncode line\n```\n"
    )
    apply_save_topic(ctx, plan_save_topic(ctx, "不支持", md))
    res = export_topic_docx(ctx, "不支持")
    joined = "\n".join(res.warnings)
    for kw in ("5 级标题", "有序列表", "嵌套列表", "图片", "脚注", "代码块"):
        assert kw in joined
    texts = [p.text for p in _read_docx(Path(res.path)).paragraphs]
    for kept in ("##### 五级标题", "1. 有序项", "- 嵌套项".replace("- ", ""), "code line"):
        assert any(kept in t for t in texts), kept


def test_docx_bold_containing_citekey_and_empty_readback() -> None:
    b = topics_docx.build_docx("**加粗 [[a-b]] 内**\n")
    assert b.paragraphs == 1 and b.citekeys == ["a-b"]
    empty = topics_docx.build_docx("")
    assert empty.paragraphs == 0 and empty.tables == 0


def test_docx_missing_dependency_reports_clearly(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real = builtins.__import__

    def fake(name: str, *a: Any, **k: Any) -> Any:
        if name == "docx" or name.startswith("docx."):
            raise ImportError("no docx")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(PaperNestError) as ei:
        topics_docx.build_docx("x")
    assert ei.value.code == ErrorCode.NOT_SUPPORTED
    assert "python-docx" in ei.value.message


def test_docx_verification_failure_is_internal() -> None:
    with pytest.raises(PaperNestError) as ei:
        topics_docx._verify(__import__("docx"), topics_docx.build_docx("a\n").data, 5, 0, 0)
    assert ei.value.code == ErrorCode.INTERNAL
