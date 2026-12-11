"""写作页 → 引文献块（规格 10c 第 5.4 节、第 7 节；规格 09 第 6.5 节）：超阈值确认、提交参数、
结果卡与默认勾选、复制 Markdown、插入所选到 Word（FakeWord）、最近任务回看。

样例库是虚构的；不提交真实任务（LLM），已完成的任务直接写进 state。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from papernest.interfaces.gui.main_window import MainWindow
from papernest.interfaces.gui.pages.writing import WritingPage
from papernest.interfaces.gui.pages.writing_cite import CitePanel
from papernest.interfaces.gui.writing_data import cite_markdown, split_list
from papernest.services.citations import CiteResult, ClaimResult, Judged
from tests.fakes.word import FakeDoc, FakeWord
from tests.gui.sample_library import FEATURED, make_sample_library
from tests.gui.test_library_page import TIMEOUT, _open

KEY_A = FEATURED[0][0]
KEY_B = FEATURED[1][0]
KEY_C = FEATURED[2][0]


def _result() -> CiteResult:
    return CiteResult(
        claims=[
            ClaimResult(
                text="配位环境的不对称会削弱中间体吸附",
                needs_citation=True,
                judged=[
                    Judged(
                        citekey=KEY_A,
                        title="Ti A",
                        journal="Joule",
                        year=2025,
                        verdict="support",
                        reason="机理一致",
                    ),
                    Judged(
                        citekey=KEY_B,
                        title="Ti B",
                        journal=None,
                        year=2022,
                        verdict="unclear",
                        reason="只部分相关",
                    ),
                ],
            ),
            ClaimResult(
                text="低铱载量的阳极仍可维持工业电流密度",
                needs_citation=True,
                judged=[
                    Judged(
                        citekey=KEY_C,
                        title="Ti C",
                        journal=None,
                        year=2024,
                        verdict="contradict",
                        reason="认为不稳定",
                    ),
                    Judged(
                        citekey=KEY_B,
                        title="Ti B",
                        journal=None,
                        year=2022,
                        verdict="support",
                        reason="支持",
                    ),
                ],
            ),
            ClaimResult(text="本文第二节介绍方法。", needs_citation=False, reason_if_not="过渡句"),
        ],
        llm_calls=4,
    )


@pytest.fixture
def lib(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_sample_library(tmp_path_factory.mktemp("c") / "lib", 30)


@pytest.fixture
def opened(
    qtbot, lib: Path, gui_settings: QSettings
) -> Iterator[tuple[MainWindow, CitePanel, list[str]]]:  # type: ignore[no-untyped-def]
    win, launcher = _open(qtbot, lib, gui_settings)
    assert win.session is not None
    win.session.ctx.word = lambda: FakeWord()
    page = win.pages["writing"]
    assert isinstance(page, WritingPage)
    notices: list[str] = []
    page.cite.notify = notices.append  # type: ignore[method-assign]
    win.show_page("writing")
    page.set_section("cite")
    yield win, page.cite, notices
    win.close()
    launcher.shutdown()


def _done_job(panel: CitePanel, text: str = "配位环境的不对称会削弱中间体吸附。") -> str:
    st = panel.session.ctx.state
    rec = st.job_create("cite", {"text": text})
    st.job_update(rec.id, status="running")
    st.job_update(rec.id, status="succeeded", result=_result().model_dump(mode="json"))
    return rec.id


def _open_job(qtbot, panel: CitePanel, job: str) -> None:  # type: ignore[no-untyped-def]
    panel.open_job(job)
    qtbot.waitUntil(lambda: panel.view is not None and panel.view.job.id == job, timeout=TIMEOUT)


def test_pure_helpers() -> None:
    assert split_list("析氧， CO2RR、析氧;单原子") == ["析氧", "CO2RR", "单原子"]
    md = cite_markdown(_result(), {KEY_A: "Joule · 2025"})
    assert f"- [[{KEY_A}]] Ti A（Joule · 2025） — 支持：机理一致" in md
    assert "> 本文第二节介绍方法。" in md and "无需引用：过渡句" in md


def test_empty_state_and_recent(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, panel, _n = opened
    assert panel.result_stack.currentWidget() is panel.placeholder
    assert not panel.copy_btn.isEnabled() and not panel.insert_btn.isEnabled()
    job = _done_job(panel)
    panel.load_recent()
    qtbot.waitUntil(lambda: bool(panel.recent), timeout=TIMEOUT)
    assert panel.recent[0].job_id == job
    assert panel.recent_rows.items[0].label.startswith("配位环境的不对称会削弱中…")
    panel.recent_rows.clicked.emit(job)
    qtbot.waitUntil(lambda: panel.view is not None, timeout=TIMEOUT)
    assert panel.text.toPlainText() == "配位环境的不对称会削弱中间体吸附。"
    assert "已完成" in panel.state_line.text()


def test_cards_default_picks_and_copy(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, panel, _n = opened
    _open_job(qtbot, panel, _done_job(panel))
    assert panel.result_stack.currentWidget() is panel.area
    assert len(panel.cards) == 3
    first, second, skip = panel.cards
    assert [r.box.isChecked() for r in first.rows] == [True, False]
    assert [r.box.isChecked() for r in second.rows] == [False, True]  # 第一条"支持"
    assert [r.badge.label for r in second.rows] == ["相反", "支持"]
    assert skip.rows == []
    assert panel.picked() == [KEY_A, KEY_B]
    first.rows[0].box.setChecked(False)
    assert panel.picked() == [KEY_B]
    panel.copy_markdown()
    assert f"[[{KEY_A}]]" in QApplication.clipboard().text()


def test_title_opens_paper(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    win, panel, _n = opened
    _open_job(qtbot, panel, _done_job(panel))
    seen: list[str] = []
    panel.page.open_paper.connect(seen.append)
    panel.cards[0].rows[0].title._on_click()
    assert seen == [KEY_A]


def test_insert_selected_into_word(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    win, panel, notices = opened
    doc = FakeDoc("稿.docx", ["前文后文"])
    fake = FakeWord([doc])
    win.session.ctx.word = lambda: fake
    doc.set_cursor(0, 2)
    _open_job(qtbot, panel, _done_job(panel))
    panel.insert_selected()
    qtbot.waitUntil(lambda: bool(notices), timeout=TIMEOUT)
    assert notices[-1].startswith("已插入 ")
    ctl = doc.cite_controls()
    assert len(ctl) == 1
    cid = ctl[0].tag.rsplit(":", 1)[-1]
    assert win.session.ctx.state.get_word_cite(cid) == [KEY_A, KEY_B]  # 一处引用，按论点顺序


def test_find_confirms_over_threshold(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, panel, _n = opened
    long_text = "。".join(f"第{i}句讲的是一个需要引用的论点" for i in range(40)) + "。"
    panel.text.setPlainText(long_text)
    panel.tags.setText("单原子，CO2RR")
    panel.top.setChecked(True)
    panel.max_c.setValue(200)
    asked: list[int] = []
    submitted: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        panel, "confirm_calls", lambda v: asked.append(v.plan.estimated_calls_max) or False
    )
    monkeypatch.setattr(
        panel.session.runner, "submit", lambda kind, p: submitted.append((kind, p)) or "job-1"
    )
    panel.find()
    qtbot.waitUntil(lambda: bool(asked), timeout=TIMEOUT)
    qtbot.wait(50)
    assert submitted == [] and panel.go_btn.isEnabled()  # 取消：不提交
    monkeypatch.setattr(panel, "confirm_calls", lambda _v: True)
    monkeypatch.setattr(panel, "poll_job", lambda: None)
    panel.find()
    qtbot.waitUntil(lambda: bool(submitted), timeout=TIMEOUT)
    kind, payload = submitted[0]
    assert kind == "cite" and payload["confirm"] is True
    assert payload["selection"]["tags"] == ["单原子", "CO2RR"]
    assert payload["selection"]["top_journals"] is True
    assert payload["mode"] == "paragraph" and payload["max_candidates"] == 200
    qtbot.waitUntil(lambda: panel.job_id == "job-1", timeout=TIMEOUT)
    assert "进行中" in panel.state_line.text()


def test_find_needs_text(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, panel, _n = opened
    panel.find()
    assert panel.state_line.text() == "先在上面贴一段正文"


def test_running_job_finishes(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, panel, _n = opened
    st = panel.session.ctx.state
    rec = st.job_create("cite", {"text": "x"})
    st.job_update(rec.id, status="running")
    panel.job_id = rec.id
    panel.poll_job()
    qtbot.waitUntil(lambda: "进行中" in panel.state_line.text(), timeout=TIMEOUT)
    st.job_update(rec.id, status="succeeded", result=_result().model_dump(mode="json"))
    panel._polling = False
    panel.poll_job()
    qtbot.waitUntil(lambda: panel.view is not None and len(panel.cards) == 3, timeout=TIMEOUT)
