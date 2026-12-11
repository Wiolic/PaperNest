"""写作页 → Word 块（规格 10c 第 5.4 节、第 7 节；规格 10 第 11 节）：Word 不在与重新检测、
多文档下拉与记忆、状态四格与提醒、参考文献列表（库里已无标红）与定位、插入（参数、合并开关、
≤20）、换样式写 QSettings 且文献页"复制引用"用它、刷新、移表、自动建议、纯文本副本。

Word 一律用 FakeWord，库是 tests/gui/sample_library.py 的虚构样例库，不触网。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QSettings

from papernest.interfaces.gui.main_window import MainWindow
from papernest.interfaces.gui.pages.library import LibraryPage
from papernest.interfaces.gui.pages.writing import STYLE_PREF, WritingPage
from papernest.interfaces.gui.pages.writing_word import DOC_PREF, WordPanel
from papernest.services import word as word_mod
from papernest.services.word import AutociteResult, Suggestion
from papernest.services.word.port import CITE_PREFIX
from tests.fakes.word import FakeDoc, FakeWord, cite
from tests.gui.sample_library import FEATURED, make_sample_library
from tests.gui.test_library_page import TIMEOUT, _open

KEY_A = FEATURED[0][0]
KEY_B = FEATURED[1][0]


@pytest.fixture
def lib(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_sample_library(tmp_path_factory.mktemp("w") / "lib", 30)


@pytest.fixture
def opened(
    qtbot, lib: Path, gui_settings: QSettings
) -> Iterator[tuple[MainWindow, WordPanel, FakeWord, list[str]]]:  # type: ignore[no-untyped-def]
    win, launcher = _open(qtbot, lib, gui_settings)
    fake = FakeWord()
    assert win.session is not None
    win.session.ctx.word = lambda: fake  # 不起真的 Word
    page = win.pages["writing"]
    assert isinstance(page, WritingPage)
    panel = page.word
    notices: list[str] = []
    panel.notify = notices.append  # type: ignore[method-assign]
    yield win, panel, fake, notices
    win.close()
    launcher.shutdown()


def _show(qtbot, win: MainWindow, panel: WordPanel) -> None:  # type: ignore[no-untyped-def]
    win.show_page("writing")
    page = win.pages["writing"]
    assert isinstance(page, WritingPage)
    page.set_section("word")
    _settle(qtbot, panel)


def _settle(qtbot, panel: WordPanel) -> None:  # type: ignore[no-untyped-def]
    """Word 线程里排着的活做完、回调（经信号排队）也处理完；写操作之后还会再读一次。"""
    for _ in range(3):
        panel.word_pool.waitForDone(TIMEOUT)
        qtbot.wait(30)
        qtbot.waitUntil(lambda: not panel.loading, timeout=TIMEOUT)


def _doc(fake: FakeWord, name: str = "第三章.docx", text: str = "前文后文") -> FakeDoc:
    doc = fake.add(FakeDoc(name, [text], path=f"D:/样例/{name}"))
    doc.set_cursor(0, 2)
    return doc


# ---- Word 不在 ----


def test_offline_then_retry(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    win, panel, fake, _n = opened
    _show(qtbot, win, panel)
    assert panel.body.currentWidget() is panel.offline_view
    assert panel.offline_text.detail == "Word 里没有打开的文档"
    assert not panel.refresh_btn.isEnabled()
    _doc(fake)
    panel.retry_btn.clicked.emit()
    _settle(qtbot, panel)
    assert panel.body.currentWidget() is panel.main
    assert panel.doc_btn.value == "第三章.docx" and panel.refresh_btn.isEnabled()


def test_not_supported_is_offline(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    from papernest.core.errors import ErrorCode, PaperNestError

    win, panel, _fake, _n = opened

    def boom() -> FakeWord:
        raise PaperNestError(ErrorCode.NOT_SUPPORTED, "不支持")

    assert win.session is not None
    win.session.ctx.word = boom
    _show(qtbot, win, panel)
    assert panel.body.currentWidget() is panel.offline_view
    assert "Microsoft Word" in panel.offline_text.detail


# ---- 文档下拉与状态 ----


def test_documents_menu_and_memory(qtbot, opened, gui_settings: QSettings) -> None:  # type: ignore[no-untyped-def]
    win, panel, fake, _n = opened
    a = _doc(fake, "甲.docx")
    b = _doc(fake, "乙.docx")
    fake.activate(a)
    _show(qtbot, win, panel)
    assert panel.doc_btn.value == "甲.docx"
    menu = panel.doc_menu()
    names = [act.text() for act in menu.actions()]
    assert names == ["甲.docx", "乙.docx"]
    menu.actions()[1].trigger()
    _settle(qtbot, panel)
    assert gui_settings.value(DOC_PREF) == b.info.key
    assert panel.doc_btn.value == "乙.docx" and panel.doc_arg() == b.info.key
    # 记住的文档关掉了：回到活动文档
    fake.docs.remove(b)  # type: ignore[attr-defined]
    panel.snap = None
    panel.reload()
    _settle(qtbot, panel)
    assert panel.doc_btn.value == "甲.docx"


def test_status_cells_alerts_and_references(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    win, panel, fake, _n = opened
    assert win.session is not None
    ctx = win.session.ctx
    ctx.state.add_word_cite("a" * 12, [KEY_A, "2099-Gone-Key"])
    ctx.state.add_word_cite("b" * 12, [KEY_A])
    doc = fake.add(FakeDoc("稿.docx", [[cite("a" * 12, "[1,2]"), "正文", cite("b" * 12, "[1]")]]))
    doc.track_revisions = True
    _show(qtbot, win, panel)
    assert panel.stat_cites.value == "2"
    assert panel.stat_style.value == "尚未使用"
    alerts = [
        panel.alert_lay.itemAt(i).widget().text()  # type: ignore[union-attr]
        for i in range(panel.alert_lay.count())
    ]
    assert any("修订模式" in a for a in alerts)
    assert any("库里已没有" in a for a in alerts)
    assert panel.stat_alerts.value == str(len(alerts))
    rows = panel.refs.rows
    assert [r.number for r in rows] == ["[1]", "[2]"]
    assert rows[0].trailing == "2 处" and not rows[0].danger
    assert rows[1].danger and "库里已没有" in rows[1].meta
    # 单击定位到第一次引用
    rows[0].clicked.emit()
    _settle(qtbot, panel)
    assert doc.selected == [doc.cite_controls()[0].handle]
    assert doc.calls == []  # 只读：不改文档


# ---- 插入 ----


def test_search_pick_and_insert(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    win, panel, fake, notices = opened
    doc = _doc(fake)
    _show(qtbot, win, panel)
    panel.search.setText(KEY_A)  # citekey 也能搜到
    panel.run_search()
    qtbot.waitUntil(lambda: any(h.citekey == KEY_A for h in panel.hits), timeout=TIMEOUT)
    row = next(
        r for r, h in zip(panel.hit_rows.rows, panel.hits, strict=True) if h.citekey == KEY_A
    )
    row.clicked.emit()
    assert panel.pending == [KEY_A] and panel.pending_cap.text() == "待插入 · 1"
    assert panel.insert_btn.isEnabled()
    panel.insert_pending()
    _settle(qtbot, panel)
    assert len(doc.cite_controls()) == 1
    assert doc.undo_records == ["PaperNest：插入引用"]
    assert notices and notices[-1].startswith("已插入 ") and "参考文献已更新" in notices[-1]
    assert panel.pending == [] and not panel.insert_btn.isEnabled()
    assert panel.stat_cites.value == "1"  # 写完重读


def test_merge_switch_is_passed(
    qtbot, opened, monkeypatch: pytest.MonkeyPatch, gui_settings: QSettings
) -> None:  # type: ignore[no-untyped-def]
    win, panel, fake, _n = opened
    _doc(fake)
    _show(qtbot, win, panel)
    seen: list[tuple[Any, list[str], bool]] = []
    real = word_mod.insert_citation

    def spy(ctx: Any, doc: Any, keys: list[str], merge_adjacent: bool = True) -> Any:
        seen.append((doc, list(keys), merge_adjacent))
        return real(ctx, doc, keys, merge_adjacent=merge_adjacent)

    monkeypatch.setattr(word_mod, "insert_citation", spy)
    panel.merge.setChecked(False)
    assert gui_settings.value("writing/merge") == "false"
    panel.pending = [KEY_A, KEY_B]
    panel.insert_pending()
    _settle(qtbot, panel)
    assert seen == [(panel.doc_arg(), [KEY_A, KEY_B], False)]


def test_pending_limit(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.writing_data import PaperHit

    win, panel, fake, notices = opened
    _doc(fake)
    _show(qtbot, win, panel)
    for i in range(20):
        panel.toggle_pending(PaperHit(f"k{i}", f"t{i}", ""))
    panel.toggle_pending(PaperHit("k20", "t20", ""))
    assert len(panel.pending) == 20 and notices[-1] == "一处最多插入 20 篇"
    panel.remove_pending("k3")
    assert len(panel.pending) == 19 and "k3" not in panel.pending


# ---- 样式、刷新、移表 ----


def test_style_choice_saved_and_used_by_copy_reference(  # type: ignore[no-untyped-def]
    qtbot, opened, gui_settings: QSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    win, panel, fake, notices = opened
    doc = _doc(fake)
    _show(qtbot, win, panel)
    panel.pending = [KEY_A]
    panel.insert_pending()
    _settle(qtbot, panel)
    menu = panel.style_menu()
    apa = next(a for a in menu.actions() if a.text().upper().startswith("APA"))
    apa.trigger()
    _settle(qtbot, panel)
    assert gui_settings.value(STYLE_PREF) == "apa"
    assert "apa" in doc.parts[0]
    assert panel.stat_style.value.upper().startswith("APA")
    assert notices[-1].startswith("已换成")
    # 文献页"复制引用"用写作页选的样式
    lib_page = win.pages["library"]
    assert isinstance(lib_page, LibraryPage)
    styles: list[str | None] = []
    monkeypatch.setattr(
        word_mod,
        "format_reference",
        lambda _ctx, ck, style=None: styles.append(style) or f"ref {ck}",
    )
    lib_page.copy_reference = lib_page.copy_reference  # 用真实方法
    copied: list[str] = []
    monkeypatch.setattr(lib_page, "copy_text", copied.append)
    monkeypatch.setattr(lib_page.detail.btn_more, "flash", lambda _t: None)
    lib_page.copy_reference(KEY_A)
    qtbot.waitUntil(lambda: bool(copied), timeout=TIMEOUT)
    assert styles == ["apa"] and copied == [f"ref {KEY_A}"]
    # 记住的样式不在列表里：退回库默认
    gui_settings.setValue(STYLE_PREF, "no-such-style")
    copied.clear()
    lib_page.copy_reference(KEY_A)
    qtbot.waitUntil(lambda: bool(copied), timeout=TIMEOUT)
    assert styles[-1] is None


def test_refresh_and_move_bibliography(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    win, panel, fake, notices = opened
    doc = _doc(fake)
    _show(qtbot, win, panel)
    panel.pending = [KEY_A]
    panel.insert_pending()
    _settle(qtbot, panel)
    panel.refresh_doc()
    _settle(qtbot, panel)
    assert notices[-1].startswith("已更新：1 处引用、1 篇文献")
    doc.set_cursor(0, 0)
    panel.move_bibliography()
    _settle(qtbot, panel)
    assert notices[-1].startswith("参考文献表已移到光标处")
    assert "PaperNest：移动参考文献表" in doc.undo_records


# ---- 自动建议 ----


def _autocite_job(panel: WordPanel, doc: FakeDoc, sentence: str, anchor: str) -> str:
    ctx = panel.session.ctx
    rec = ctx.state.job_create("word_autocite", {"doc": None})
    from papernest.services.citations import Judged

    sug = Suggestion(
        sid="s1",
        para_index=0,
        sentence=sentence,
        anchor=anchor,
        claim=sentence,
        needs_citation=True,
        located=True,
        support=[
            Judged(
                citekey=KEY_A,
                title="Ti A",
                journal=None,
                year=2024,
                verdict="support",
                reason="理由一",
            )
        ],
        contradict=[
            Judged(
                citekey=KEY_B,
                title="Ti B",
                journal=None,
                year=2023,
                verdict="contradict",
                reason="相反",
            )
        ],
        default_keys=[KEY_A],
    )
    lost = Suggestion(
        sid="s2",
        para_index=-1,
        sentence="找不到的句子。",
        anchor=None,
        claim="x",
        needs_citation=True,
        located=False,
        support=[
            Judged(
                citekey=KEY_B, title="Ti B", journal=None, year=2023, verdict="support", reason="r"
            )
        ],
        default_keys=[KEY_B],
    )
    result = AutociteResult(
        doc_key=doc.info.key, doc_fingerprint="x", suggestions=[sug, lost], skipped_paragraphs=0
    )
    ctx.state.job_update(rec.id, status="running")
    ctx.state.job_update(rec.id, status="succeeded", result=result.model_dump(mode="json"))
    return rec.id


def test_autocite_shows_defaults_and_inserts(
    qtbot, opened, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.dialogs.autocite import AutociteDialog

    win, panel, fake, _n = opened
    sentence = "Ruthenium oxide stays stable in acid for a long time."
    doc = fake.add(FakeDoc("稿.docx", [sentence], path="D:/样例/稿.docx"))
    _show(qtbot, win, panel)
    job = _autocite_job(panel, doc, sentence, "stays stable in acid for a long time")
    dlg = AutociteDialog(panel)
    qtbot.addWidget(dlg)
    qtbot.waitUntil(lambda: dlg.result is not None, timeout=TIMEOUT)
    assert dlg.job_id == job and len(dlg.cards) == 2
    ok, lost = dlg.cards
    assert ok.picked() == [KEY_A]  # 默认勾第一条支持
    assert not lost.enabled and lost.picked() == []  # 未定位：不可勾
    dlg.none.clicked.emit()
    assert dlg.choices() == []
    dlg.all_default.clicked.emit()
    assert [c.sid for c in dlg.choices()] == ["s1"]
    dlg.do_insert()
    _settle(qtbot, panel)
    qtbot.waitUntil(lambda: dlg.stack.currentWidget() is dlg.done_view, timeout=TIMEOUT)
    assert "已插入 1 处引用" in dlg.done_line.text()
    assert len(doc.cite_controls()) == 1
    assert job in panel.applied_autocite
    # 写入过的不再自动显示
    again = AutociteDialog(panel)
    qtbot.addWidget(again)
    panel.word_pool.waitForDone(TIMEOUT)
    qtbot.wait(100)
    assert again.result is None


def test_autocite_estimate_and_start(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.dialogs.autocite import AutociteDialog

    win, panel, fake, _n = opened
    fake.add(
        FakeDoc("稿.docx", ["A sufficiently long paragraph about ruthenium oxide in acid media."])
    )
    _show(qtbot, win, panel)
    dlg = AutociteDialog(panel)
    qtbot.addWidget(dlg)
    dlg.tags.setText("析氧，CO2RR")
    dlg.do_estimate()
    qtbot.waitUntil(lambda: dlg.estimate is not None, timeout=TIMEOUT)
    assert dlg.start_btn.isEnabled() and "预计最多调用 LLM" in dlg.est_line.text()
    submitted: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        panel.session.runner, "submit", lambda kind, p: submitted.append((kind, p)) or "job-x"
    )
    monkeypatch.setattr(dlg, "confirm_calls", lambda _e: True)
    monkeypatch.setattr(dlg, "poll_job", lambda: None)
    dlg.do_start()
    qtbot.waitUntil(lambda: bool(submitted), timeout=TIMEOUT)
    kind, payload = submitted[0]
    assert kind == "word_autocite" and payload["confirm"] is True
    assert payload["selection"]["tags"] == ["析氧", "CO2RR"]
    assert payload["scope"] == "document"
    qtbot.waitUntil(lambda: dlg.job_id == "job-x", timeout=TIMEOUT)
    assert dlg.stack.currentWidget() is dlg.progress_view


# ---- 纯文本副本 ----


def test_plain_copy_preview_and_result(
    qtbot, opened, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    win, panel, fake, _n = opened
    src = tmp_path / "稿.docx"
    src.write_bytes(b"fake docx")
    doc = fake.add(FakeDoc("稿.docx", ["前文后文"], path=str(src)))
    doc.set_cursor(0, 2)
    _show(qtbot, win, panel)
    panel.pending = [KEY_A]
    panel.insert_pending()
    _settle(qtbot, panel)
    doc.info.saved = True
    plans: list[Any] = []
    results: list[Any] = []
    monkeypatch.setattr(panel, "confirm_plain", lambda plan: plans.append(plan) or True)
    monkeypatch.setattr(panel, "show_plain_result", lambda res, key: results.append((res, key)))
    panel.plain_copy()
    _settle(qtbot, panel)
    qtbot.waitUntil(lambda: bool(results), timeout=TIMEOUT)
    assert plans[0].counts.cites == 1
    res, key = results[0]
    assert Path(res.path).exists() and key == doc.info.key
    assert doc.cite_controls() != []  # 原文档不动


def test_plain_copy_cancel(qtbot, opened, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    win, panel, fake, _n = opened
    src = tmp_path / "稿.docx"
    src.write_bytes(b"fake docx")
    fake.add(FakeDoc("稿.docx", ["文字"], path=str(src)))
    _show(qtbot, win, panel)
    monkeypatch.setattr(panel, "confirm_plain", lambda _plan: False)
    called: list[Any] = []
    monkeypatch.setattr(word_mod, "apply_plain_copy", lambda *a: called.append(a))
    panel.plain_copy()
    _settle(qtbot, panel)
    assert called == []


def test_cite_prefix_constant() -> None:
    assert CITE_PREFIX.startswith("papernest:")
