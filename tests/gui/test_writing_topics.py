"""写作页 → 综述块（规格 10c 第 5.4 节、第 5 段约定、第 7 节）。

库用 tests/gui/sample_library.py 的虚构样例；起草任务只记录提交参数，不真的跑 LLM。
注意：QTest.keyClicks 不能输入中文，中文一律 setText / setPlainText。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QSettings

from papernest.core.state import JobRecord
from papernest.interfaces.gui.dialogs.topic_dialogs import NewTopicInput
from papernest.interfaces.gui.main_window import MainWindow
from papernest.interfaces.gui.pages import writing_topics
from papernest.interfaces.gui.pages.writing import WritingPage
from papernest.interfaces.gui.pages.writing_topics import TopicsPanel
from papernest.prompts.topic_draft import TopicDraft
from papernest.services import topics
from tests.gui.sample_library import FEATURED, make_sample_library
from tests.gui.test_library_page import TIMEOUT, _open

K1, K2 = FEATURED[0][0], FEATURED[1][0]


def _draft() -> TopicDraft:
    return TopicDraft.model_validate({"groups": [{"heading": "一类", "points": []}]})


GONE = "2099-Nope-Missing"
TEXT_A = f"# 甲主题\n\n- [[{K1}]] 一\n- [[{K2}]] 二\n"
TEXT_B = f"# 乙主题\n\n- [[{K1}]] 一\n"


class Env:
    def __init__(self, win: MainWindow, panel: TopicsPanel, notices: list[str]) -> None:
        self.win = win
        self.panel = panel
        self.notices = notices

    @property
    def ctx(self) -> Any:
        return self.panel.session.ctx

    def make_topic(self, name: str, text: str) -> Path:
        return topics.apply_save_topic(self.ctx, topics.plan_save_topic(self.ctx, name, text))

    def file(self, slug: str) -> Path:
        return self.ctx.library.root / "topics" / f"{slug}.md"


@pytest.fixture
def env(
    qtbot,  # type: ignore[no-untyped-def]
    tmp_path_factory: pytest.TempPathFactory,
    gui_settings: QSettings,
) -> Iterator[Env]:
    lib = make_sample_library(tmp_path_factory.mktemp("s") / "lib", 10)
    win, launcher = _open(qtbot, lib, gui_settings)
    page = win.pages["writing"]
    assert isinstance(page, WritingPage)
    page.set_section("topic")
    panel = page.topics
    notices: list[str] = []
    panel.notify = notices.append  # type: ignore[method-assign]
    # pytest-qt 先关窗再收尾 fixture：默认放弃未保存修改，免得关窗时弹模态框卡住
    panel.ask_unsaved = lambda: "discard"  # type: ignore[method-assign]
    panel.ask_reveal = lambda folder: False  # type: ignore[method-assign]
    e = Env(win, panel, notices)
    qtbot.waitUntil(lambda: panel.session is not None, timeout=TIMEOUT)
    yield e
    win.close()
    launcher.shutdown()


def _opened(qtbot, env: Env, *names: str) -> None:  # type: ignore[no-untyped-def]
    """建好主题文件，显示写作页，等第一个主题载入。"""
    for n, t in zip(names, (TEXT_A, TEXT_B), strict=False):
        env.make_topic(n, t)
    env.win.show_page("writing")
    p = env.panel
    p.reload_topics()
    qtbot.waitUntil(lambda: p.current == names[0] and p.check is not None, timeout=TIMEOUT)


def _wait_check(qtbot, p: TopicsPanel, count: int) -> None:  # type: ignore[no-untyped-def]
    qtbot.waitUntil(lambda: p.check is not None and len(p.check.citekeys) == count, timeout=TIMEOUT)


# ---- 列表与载入 ----


def test_empty_state(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    env.win.show_page("writing")
    p = env.panel
    p.reload_topics()
    qtbot.wait(300)
    assert p.stack.currentWidget() is p.empty
    assert p.empty.title == "还没有综述"


def test_list_and_open(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    _opened(qtbot, env, "a-topic", "b-topic")
    assert [i.key for i in p.side_rows.items] == ["a-topic", "b-topic"]
    assert [i.trailing for i in p.side_rows.items] == ["2 篇", "1 篇"]
    assert p.editor.toPlainText() == TEXT_A
    assert not p.dirty
    assert p.title_line.text() == "a-topic"
    qtbot.waitUntil(lambda: p.sub_line.text().startswith("引用 2 篇 · 上次保存 "), timeout=TIMEOUT)
    # 点选另一个
    p.side_rows.clicked.emit("b-topic")
    qtbot.waitUntil(
        lambda: p.current == "b-topic" and p.editor.toPlainText() == TEXT_B, timeout=TIMEOUT
    )
    assert p.side_rows.active == "b-topic"
    qtbot.waitUntil(lambda: p.preview.source_text() == TEXT_B, timeout=TIMEOUT)


# ---- 编辑、校验、状态条 ----


def test_edit_status_dirty(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    _opened(qtbot, env, "a-topic")
    assert p.dirty_line.isHidden()
    p.editor.setPlainText(TEXT_A + f"- [[{GONE}]] 没有\n")
    assert p.dirty and not p.dirty_line.isHidden()
    qtbot.waitUntil(lambda: p.count_line.text() == "引用 3 篇", timeout=TIMEOUT)
    assert p.missing_label.text() == "1 篇找不到："
    assert [w.label for w in p.missing_links] == [GONE]  # type: ignore[attr-defined]
    assert p.preview.source_text() == p.editor.toPlainText()
    # 改回原样：不再是未保存态
    p.editor.setPlainText(TEXT_A)
    assert not p.dirty and p.dirty_line.isHidden()
    _wait_check(qtbot, p, 2)
    assert p.missing_links == []


def test_missing_highlight_and_jump(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    _opened(qtbot, env, "a-topic")
    text = f"开头\n[[{K1}]]\n中间 [[{GONE}]] 与 [[{GONE}]]\n"
    p.editor.setPlainText(text)
    qtbot.waitUntil(lambda: p.editor.highlighter.missing == {GONE}, timeout=TIMEOUT)
    # 第一个缺失的位置被选中
    p.missing_links[0].clicked.emit()  # type: ignore[attr-defined]
    cur = p.editor.textCursor()
    first = text.index(f"[[{GONE}]]")
    assert cur.selectionStart() == first
    assert cur.selectedText() == f"[[{GONE}]]"
    # 高亮格式：缺失的是红底，正常的是蓝底
    block = p.editor.document().findBlockByLineNumber(1)
    fmts = block.layout().formats()
    assert fmts and fmts[0].format.background().color().name().upper() == "#E9F2FB"
    block3 = p.editor.document().findBlockByLineNumber(2)
    assert block3.layout().formats()[0].format.background().color().name().upper() == "#F6DCDC"


def test_stale_check_discarded(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    _opened(qtbot, env, "a-topic")
    p.editor.setPlainText(f"[[{GONE}]]")
    p._run_check()
    p.editor.setPlainText(f"[[{K1}]]")
    p._run_check()
    qtbot.waitUntil(lambda: p.check is not None and p.check.citekeys == [K1], timeout=TIMEOUT)
    qtbot.wait(200)
    assert p.check.citekeys == [K1]  # type: ignore[union-attr]
    assert p.editor.highlighter.missing == set()


# ---- 保存 ----


def test_save_plan_confirm_apply(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    _opened(qtbot, env, "a-topic")
    seen: list[topics.TopicSavePlan] = []

    def confirm(plan: topics.TopicSavePlan) -> bool:
        seen.append(plan)
        return True

    p.confirm_save = confirm  # type: ignore[method-assign]
    new = TEXT_A + "- 新增一行\n"
    p.editor.setPlainText(new)
    p.save()
    qtbot.waitUntil(lambda: env.notices == ["已保存"], timeout=TIMEOUT)
    assert len(seen) == 1 and seen[0].added_lines == 1 and seen[0].exists
    assert env.file("a-topic").read_text(encoding="utf-8") == new
    assert not p.dirty and p.dirty_line.isHidden()


def test_save_cancelled_keeps_file(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    _opened(qtbot, env, "a-topic")
    p.confirm_save = lambda plan: False  # type: ignore[method-assign]
    p.editor.setPlainText(TEXT_A + "- 不保存\n")
    p.save()
    qtbot.wait(500)
    assert env.file("a-topic").read_text(encoding="utf-8") == TEXT_A
    assert p.dirty and env.notices == []


def test_save_dialog_content(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.dialogs.topic_dialogs import SaveDiffDialog

    p = env.panel
    plan = topics.plan_save_topic(env.ctx, "新综述", f"# 新\n[[{GONE}]]\n")
    dlg = SaveDiffDialog(plan)
    qtbot.addWidget(dlg)
    assert dlg.summary.text() == f"新增 {plan.added_lines} 行、删除 {plan.removed_lines} 行"
    assert any(GONE in n for n in dlg.notes)
    assert "+# 新" in dlg.diff.toPlainText()
    assert p is not None


# ---- 新建与起草 ----


def test_new_without_draft_loads_skeleton(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    env.win.show_page("writing")
    asked: list[Any] = []
    p.ask_new_topic = lambda fixed_name=None: (
        asked.append(fixed_name)
        or NewTopicInput(  # type: ignore[method-assign]
            "我的综述", [], "single", False
        )
    )
    shown: list[tuple[int, bool]] = []

    def confirm(digest: topics.Digest, draft: bool) -> bool:
        shown.append((len(digest.papers), draft))
        return True

    p.confirm_digest = confirm  # type: ignore[method-assign]
    p.new_topic()
    qtbot.waitUntil(lambda: p.current == "我的综述", timeout=TIMEOUT)
    assert asked == [None] and shown and shown[0][1] is False and shown[0][0] >= 1
    text = p.editor.toPlainText()
    assert text.startswith("# 我的综述\n\n- [[")
    assert all(line.startswith("- [[") for line in text.splitlines()[2:] if line)
    assert p.dirty and not p.has_file and not p.dirty_line.isHidden()
    assert not env.file("我的综述").exists()  # 保存前没有文件
    qtbot.waitUntil(lambda: p.check is not None, timeout=TIMEOUT)
    assert p.check.missing == []  # type: ignore[union-attr]


def test_new_digest_error_shown(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    env.win.show_page("writing")
    p.ask_new_topic = lambda fixed_name=None: NewTopicInput("空条件", [], "", False)  # type: ignore[method-assign]
    errors: list[BaseException] = []
    p.report_error = errors.append  # type: ignore[method-assign]
    p.new_topic()
    qtbot.waitUntil(lambda: bool(errors), timeout=TIMEOUT)
    assert p.current == ""


def test_new_with_draft_submits_and_loads(qtbot, env: Env, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    env.win.show_page("writing")
    submitted: list[tuple[str, dict[str, Any]]] = []

    def fake_submit(kind: str, params: dict[str, Any]) -> str:
        submitted.append((kind, params))
        return "job-1"

    monkeypatch.setattr(p.session.runner, "submit", fake_submit)
    p.ask_new_topic = lambda fixed_name=None: NewTopicInput(  # type: ignore[method-assign]
        "起草主题", ["CO2RR"], "", True
    )
    p.confirm_digest = lambda digest, draft: draft  # type: ignore[method-assign]
    p.new_topic()
    qtbot.waitUntil(lambda: bool(submitted), timeout=TIMEOUT)
    kind, params = submitted[0]
    assert kind == "topic_draft"
    assert params["name"] == "起草主题"
    assert params["selection"]["tags"] == ["CO2RR"]
    assert params["selection"]["keyword_regex"] is None
    assert p.pending_job == ("job-1", "起草主题")
    assert env.notices == ["已开始起草，进度见左下角任务卡"]

    draft_md = f"# 起草主题\n\n- [[{K1}]] 草稿\n"
    result = topics.DraftResult(
        slug="起草主题",
        draft_path="x",
        markdown=draft_md,
        draft=_draft(),
        citekeys=[K1],
    )
    rec = JobRecord(
        id="job-1",
        kind="topic_draft",
        params={},
        status="succeeded",
        result=result.model_dump(mode="json"),
        created_at="2026-12-11T00:00:00+00:00",
    )
    monkeypatch.setattr(writing_topics.jobs, "get_job", lambda ctx, jid: rec)
    p.on_jobs_idle()
    qtbot.waitUntil(
        lambda: p.current == "起草主题" and p.editor.toPlainText() == draft_md, timeout=TIMEOUT
    )
    assert p.dirty and not p.has_file and p.pending_job is None


def test_draft_failure_notifies(qtbot, env: Env, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    env.win.show_page("writing")
    p.pending_job = ("job-9", "x")
    rec = JobRecord(
        id="job-9",
        kind="topic_draft",
        params={},
        status="failed",
        error={"message": "没有可用的 LLM"},
        created_at="2026-12-11T00:00:00+00:00",
    )
    monkeypatch.setattr(writing_topics.jobs, "get_job", lambda ctx, jid: rec)
    p._fetch_draft()
    qtbot.waitUntil(lambda: bool(env.notices), timeout=TIMEOUT)
    assert "没有可用的 LLM" in env.notices[0]
    assert p.pending_job is None and p.current == ""


def test_draft_replace_asks_when_dirty(qtbot, env: Env, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    _opened(qtbot, env, "a-topic")
    p.editor.setPlainText("改了一半")
    asked: list[bool] = []
    p.confirm_replace = lambda: asked.append(True) or False  # type: ignore[method-assign]
    result = topics.DraftResult(
        slug="a-topic", draft_path="x", markdown="# 新稿\n", draft=_draft(), citekeys=[]
    )
    rec = JobRecord(
        id="j", kind="topic_draft", params={}, status="succeeded",
        result=result.model_dump(mode="json"), created_at="2026-12-11T00:00:00+00:00",
    )  # fmt: skip
    monkeypatch.setattr(writing_topics.jobs, "get_job", lambda ctx, jid: rec)
    p.pending_job = ("j", "a-topic")
    p._fetch_draft()
    qtbot.waitUntil(lambda: bool(asked), timeout=TIMEOUT)
    qtbot.wait(100)
    assert p.editor.toPlainText() == "改了一半"  # 选了不替换


def test_llm_draft_button_uses_current_name(
    qtbot, env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    _opened(qtbot, env, "a-topic")
    seen: list[str | None] = []

    def ask(fixed_name: str | None = None) -> NewTopicInput:
        seen.append(fixed_name)
        return NewTopicInput("被忽略", ["单原子"], "", False)

    p.ask_new_topic = ask  # type: ignore[method-assign]
    submitted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        p.session.runner, "submit", lambda kind, params: submitted.append(params) or "j2"
    )
    p.confirm_digest = lambda digest, draft: True  # type: ignore[method-assign]
    p.draft_btn.clicked.emit()
    qtbot.waitUntil(lambda: bool(submitted), timeout=TIMEOUT)
    assert seen == ["a-topic"]
    assert submitted[0]["name"] == "a-topic"


# ---- 未保存提示 ----


def test_can_leave_asks_when_dirty(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    _opened(qtbot, env, "a-topic")
    calls: list[int] = []
    answers = ["cancel"]

    def ask() -> str:
        calls.append(1)
        return answers[0]

    p.ask_unsaved = ask  # type: ignore[method-assign]
    assert p.can_leave() is True and calls == []  # 干净时不问
    p.editor.setPlainText("改动")
    assert p.can_leave() is False and len(calls) == 1
    assert p.editor.toPlainText() == "改动"
    answers[0] = "discard"
    assert p.can_leave() is True and len(calls) == 2
    assert not p.dirty and p.editor.toPlainText() == TEXT_A


def test_switch_topic_asks_when_dirty(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    _opened(qtbot, env, "a-topic", "b-topic")
    p.ask_unsaved = lambda: "cancel"  # type: ignore[method-assign]
    p.editor.setPlainText("改动")
    p.side_rows.clicked.emit("b-topic")
    qtbot.wait(300)
    assert p.current == "a-topic" and p.editor.toPlainText() == "改动"
    p.ask_unsaved = lambda: "discard"  # type: ignore[method-assign]
    p.side_rows.clicked.emit("b-topic")
    qtbot.waitUntil(
        lambda: p.current == "b-topic" and p.editor.toPlainText() == TEXT_B, timeout=TIMEOUT
    )


def test_page_can_leave_goes_through_panels(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    _opened(qtbot, env, "a-topic")
    p.ask_unsaved = lambda: "cancel"  # type: ignore[method-assign]
    p.editor.setPlainText("改动")
    page = env.win.pages["writing"]
    assert isinstance(page, WritingPage)
    assert page.can_leave() is False


# ---- 导出 ----


def test_export_docx_notifies_path(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    _opened(qtbot, env, "a-topic")
    p.export_btn.clicked.emit()
    qtbot.waitUntil(lambda: bool(env.notices), timeout=TIMEOUT)
    assert env.notices[0].startswith("已导出：")
    path = Path(env.notices[0].removeprefix("已导出："))
    assert path.name == "a-topic.docx" and path.is_file()


def test_export_docx_offers_reveal(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    _opened(qtbot, env, "a-topic")
    opened: list[Path] = []
    env.ctx.opener = opened.append
    p.ask_reveal = lambda folder: True  # type: ignore[method-assign]
    p.export_docx()
    qtbot.waitUntil(lambda: bool(opened), timeout=TIMEOUT)
    assert (opened[0] / "a-topic.docx").is_file()


def test_export_requires_saved_file(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.panel
    env.win.show_page("writing")
    p._install("没存过", "# x\n", baseline="", has_file=False)
    p.export_docx()
    assert env.notices == ["还没有保存，请先保存再导出"]
