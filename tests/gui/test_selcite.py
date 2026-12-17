"""Word 选中引文献的界面（规格 10g 第 6、7 节）：浮动小窗（回车、双击、Esc、无 support）、
快捷键控制器、设置页快捷键一行、写作页"取 Word 选中"与插到来源句。

Word 用 FakeWord，LLM 不调：任务结果直接构造；不向系统注册快捷键（conftest 的替身后端）。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid

from papernest.interfaces.gui import hotkey
from papernest.interfaces.gui.dialogs import selcite as dlg_mod
from papernest.interfaces.gui.dialogs.selcite import SelCiteController, SelCiteDialog
from papernest.interfaces.gui.main_window import MainWindow
from papernest.interfaces.gui.pages.settings import SettingsPage
from papernest.interfaces.gui.pages.settings_writing import WritingPrefsPanel
from papernest.interfaces.gui.pages.writing import WritingPage
from papernest.interfaces.gui.pages.writing_cite import CitePanel
from papernest.services.citations import ClaimResult, Judged
from papernest.services.word import SelCiteResult, SelCiteTarget, read_selection_target
from tests.fakes.word import FakeDoc, FakeWord
from tests.gui.conftest import FakeHotkeyBackend
from tests.gui.sample_library import FEATURED, make_sample_library
from tests.gui.test_library_page import TIMEOUT, _open

KEY_A = FEATURED[0][0]
KEY_B = FEATURED[1][0]
KEY_C = FEATURED[2][0]
S1 = "配位环境的不对称会削弱中间体吸附。"
S2 = "低铱载量的阳极仍可维持工业电流密度。"
PARA = f"{S1}{S2}"


# 小窗关掉即删除（WA_DeleteOnClose）；qtbot 收尾会再关已删的窗而报错，故自己收尾
_OPEN: list[QWidget] = []


@pytest.fixture(autouse=True)
def _close_open_dialogs():  # type: ignore[no-untyped-def]
    yield
    while _OPEN:
        w = _OPEN.pop()
        if isValid(w):
            w.close()


def _j(key: str, verdict: str, title: str = "T") -> Judged:
    return Judged(
        citekey=key,
        title=title,
        journal=None,
        year=2024,
        verdict=verdict,
        reason=f"理由{key[-4:]}",  # type: ignore[arg-type]
    )


def _result(
    target: SelCiteTarget, support: list[str], contra: list[str] | None = None
) -> SelCiteResult:
    sup = [_j(k, "support", f"Ti {i}") for i, k in enumerate(support)]
    con = [_j(k, "contradict", "相反篇") for k in contra or []]
    return SelCiteResult(
        target=target,
        claim=ClaimResult(text=target.sentence, needs_citation=True, judged=[*sup, *con]),
        support=sup,
        contradict=con,
        default_keys=support[:1],
        llm_calls=4,
    )


@pytest.fixture
def lib(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_sample_library(tmp_path_factory.mktemp("s") / "lib", 30)


@pytest.fixture
def env(
    qtbot, lib: Path, gui_settings: QSettings
) -> Iterator[tuple[MainWindow, FakeDoc, FakeWord]]:  # type: ignore[no-untyped-def]
    win, launcher = _open(qtbot, lib, gui_settings)
    assert win.session is not None
    doc = FakeDoc("稿.docx", [PARA, "后面还有一段正文用来占位，长度足够。"])
    doc.set_cursor(0, 0, select=len(S1))
    fake = FakeWord([doc])
    win.session.ctx.word = lambda: fake
    yield win, doc, fake
    win.close()
    launcher.shutdown()


def _target(win: MainWindow) -> SelCiteTarget:
    assert win.session is not None
    return read_selection_target(win.session.ctx, None)


def _dialog(
    qtbot, win: MainWindow, support: list[str], contra: list[str] | None = None
) -> SelCiteDialog:  # type: ignore[no-untyped-def]
    dlg = SelCiteDialog(win.session, win.word_pool())
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    _OPEN.append(dlg)
    dlg.show()
    dlg.show_result(_result(_target(win), support, contra))
    return dlg


def _settle_word(qtbot, win: MainWindow, dlg: SelCiteDialog, state: str) -> None:  # type: ignore[no-untyped-def]
    qtbot.waitUntil(lambda: dlg.state == state, timeout=TIMEOUT)


# ---- 小窗 ----


def test_result_rows_first_checked_and_contradict_folded(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    win, _doc, _w = env
    dlg = _dialog(qtbot, win, [KEY_A, KEY_B], [KEY_C])
    assert [r.citekey for r in dlg.rows] == [KEY_A, KEY_B]
    assert [r.box.isChecked() for r in dlg.rows] == [True, False]
    assert dlg.picked() == [KEY_A]
    assert dlg.insert_btn.isEnabled()
    assert dlg.more_line is not None and dlg.contra_label is not None
    assert dlg.more_line.label == "相反 1 条 ▾" and not dlg.contra_label.isVisible()
    dlg.more_line.clicked.emit()
    assert dlg.contra_label.isVisible()
    assert dlg.width() == 460


def test_enter_inserts_checked_at_sentence_end(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    win, doc, fake = env
    dlg = _dialog(qtbot, win, [KEY_A, KEY_B])
    doc.set_cursor(1, 3)  # 光标早已不在那句话上
    qtbot.keyClick(dlg, Qt.Key.Key_Return)
    _settle_word(qtbot, win, dlg, "done")
    (c,) = doc.cite_controls()
    assert doc.para_text(0).index(c.text) < doc.para_text(0).index(S2[:4])  # 在第一句末，不在光标处
    assert doc.undo_records == ["PaperNest：插入引用"]
    assert doc.activations == 1  # Word 回到前台
    assert dlg.status_line.text().startswith("已插入 ") and dlg._auto_close.isActive()
    assert not dlg.insert_btn.isEnabled()


def test_double_click_inserts_only_that_row(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    win, doc, _w = env
    dlg = _dialog(qtbot, win, [KEY_A, KEY_B])
    qtbot.mouseDClick(dlg.rows[1], Qt.MouseButton.LeftButton)
    _settle_word(qtbot, win, dlg, "done")
    (c,) = doc.cite_controls()
    cid = c.tag.rsplit(":", 1)[-1]
    assert win.session.ctx.state.get_word_cite(cid) == [KEY_B]  # 只插被双击的，不含已勾的第一条


def _multi_dialog(qtbot, win: MainWindow, doc: FakeDoc) -> SelCiteDialog:  # type: ignore[no-untyped-def]
    from papernest.services.word import SelCitePartResult

    doc.set_cursor(0, 0, select=len(PARA))  # 选整段：两句
    target = _target(win)
    assert len(target.parts) == 2
    parts = [
        SelCitePartResult(
            part=i,
            claim=ClaimResult(text=p.sentence, needs_citation=True, judged=[]),
            support=[_j(k, "support", f"T{k[-3:]}") for k in keys],
            default_keys=keys[:1],
        )
        for i, (p, keys) in enumerate(zip(target.parts, [[KEY_A, KEY_B], [KEY_C]], strict=True))
    ]
    res = SelCiteResult(
        target=target,
        claim=parts[-1].claim,
        support=parts[-1].support,
        default_keys=parts[-1].default_keys,
        parts=parts,
    )
    dlg = SelCiteDialog(win.session, win.word_pool())
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    _OPEN.append(dlg)
    dlg.show()
    dlg.show_result(res)
    return dlg


def test_multi_sentence_groups_rows_and_inserts_each_at_own_sentence(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    # 10g ★ 验收用户定：整段选中时分句插
    win, doc, _w = env
    dlg = _multi_dialog(qtbot, win, doc)
    assert len(dlg.part_heads) == 2 and dlg.part_heads[0].text().startswith("第 1 句：")
    assert [(r.part, r.citekey, r.box.isChecked()) for r in dlg.rows] == [
        (0, KEY_A, True),
        (0, KEY_B, False),
        (1, KEY_C, True),
    ]
    assert dlg.picks() == {0: [KEY_A], 1: [KEY_C]}
    doc.set_cursor(1, 3)
    qtbot.keyClick(dlg, Qt.Key.Key_Return)
    _settle_word(qtbot, win, dlg, "done")
    c1, c2 = doc.cite_controls()
    text = doc.para_text(0)
    assert text.index(c1.text) < text.index(S2[:4]) < text.rindex(c2.text)
    assert doc.undo_records == ["PaperNest：插入引用"]
    assert dlg.status_line.text().startswith("已插入 2 句")


def test_window_is_resizable_and_user_size_is_kept(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    # ★ 验收：原无边框小窗拉不动、自动定高与排版互相触发
    win, doc, _w = env
    dlg = _multi_dialog(qtbot, win, doc)
    assert not (dlg.windowFlags() & Qt.WindowType.FramelessWindowHint)
    assert dlg.minimumHeight() < dlg.maximumHeight() and dlg.minimumWidth() < dlg.maximumWidth()
    assert not dlg.notice_line.isVisibleTo(dlg)  # 多句不显示整段的"已有引用"提示
    dlg.resize(520, 300)
    dlg.fit_height()
    assert (dlg.width(), dlg.height()) == (520, 300)


def test_multi_sentence_double_click_inserts_only_that_sentence(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    win, doc, _w = env
    dlg = _multi_dialog(qtbot, win, doc)
    qtbot.mouseDClick(dlg.rows[1], Qt.MouseButton.LeftButton)
    _settle_word(qtbot, win, dlg, "done")
    (c,) = doc.cite_controls()
    assert win.session.ctx.state.get_word_cite(c.tag.rsplit(":", 1)[-1]) == [KEY_B]
    assert doc.para_text(0).index(c.text) < doc.para_text(0).index(S2[:4])


def test_rows_show_already_cited_number(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    # 10g ★ 验收用户追加：候选已在文中被引时标出编号
    from papernest.services import word as W

    win, doc, _w = env
    doc.set_cursor(1, 2)
    W.insert_citation(win.session.ctx, None, [KEY_B])
    doc.set_cursor(0, 0, select=len(S1))
    dlg = _dialog(qtbot, win, [KEY_A, KEY_B])
    row_a, row_b = dlg.rows
    qtbot.waitUntil(lambda: row_b.cited_line.isVisibleTo(dlg), timeout=TIMEOUT)
    assert row_b.cited_line.text() == "文中已引 [1]"
    assert not row_a.cited_line.isVisibleTo(dlg)


def test_escape_closes_without_touching_document(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    win, doc, _w = env
    # 关掉即删除（WA_DeleteOnClose），不交给 qtbot 收尾，免得收尾时再关一次已删的窗
    dlg = SelCiteDialog(win.session, win.word_pool())
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dlg.show()
    dlg.show_result(_result(_target(win), [KEY_A]))
    win.word_pool().waitForDone(5000)
    closed: list[bool] = []
    dlg.closed.connect(lambda: closed.append(True))
    qtbot.keyClick(dlg, Qt.Key.Key_Escape)
    assert closed == [True] and not dlg.isVisible()
    assert doc.cite_controls() == [] and doc.undo_records == [] and doc.calls == []


def test_no_support_enter_does_nothing(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    win, doc, _w = env
    dlg = _dialog(qtbot, win, [])
    assert dlg.rows == [] and dlg.picked() == [] and not dlg.insert_btn.isEnabled()
    assert "没有找到支持" in dlg.notice_line.text()
    qtbot.keyClick(dlg, Qt.Key.Key_Return)
    win.word_pool().waitForDone(TIMEOUT)
    assert dlg.state == "ready" and doc.cite_controls() == []


def test_unchecked_everything_enter_does_nothing(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    win, doc, _w = env
    dlg = _dialog(qtbot, win, [KEY_A])
    dlg.rows[0].box.setChecked(False)
    assert not dlg.insert_btn.isEnabled()
    qtbot.keyClick(dlg, Qt.Key.Key_Return)
    win.word_pool().waitForDone(TIMEOUT)
    assert dlg.state == "ready" and doc.cite_controls() == []


def test_not_located_keeps_document_and_dialog(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    win, doc, _w = env
    dlg = _dialog(qtbot, win, [KEY_A])
    doc._blocks[0].items[:] = list("这一段被整个改写成别的内容，原来的句子已经不在了。")  # type: ignore[union-attr]  # pyright: ignore[reportPrivateUsage]
    qtbot.keyClick(dlg, Qt.Key.Key_Return)
    _settle_word(qtbot, win, dlg, "ready")
    assert "找不到了" in dlg.notice_line.text() and doc.cite_controls() == []


def test_already_cited_hint_and_needs_citation_false(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    win, _doc, _w = env
    t = _target(win).model_copy(update={"already_cited": True})
    dlg = SelCiteDialog(win.session, win.word_pool())
    _OPEN.append(dlg)
    dlg.show_result(
        SelCiteResult(
            target=t,
            claim=ClaimResult(text=t.sentence, needs_citation=False, reason_if_not="过渡句"),
        )
    )
    assert "已有引用，插入会合并进去" in dlg.notice_line.text()
    assert "不需要引用：过渡句" in dlg.notice_line.text() and dlg.rows == []


def test_start_reads_target_then_submits(qtbot, env, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    win, _doc, _w = env
    dlg = SelCiteDialog(win.session, win.word_pool())
    _OPEN.append(dlg)
    seen: list[SelCiteTarget] = []
    monkeypatch.setattr(dlg, "submit", seen.append)
    dlg.start()
    qtbot.waitUntil(lambda: bool(seen), timeout=TIMEOUT)
    assert seen[0].sentence == S1.strip()
    assert dlg.state == "searching" and dlg.status_line.text() == "找文献中…"
    assert dlg.sentence_line.text().startswith("配位环境")


def test_start_failure_shows_error_and_auto_closes(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    win, doc, _w = env
    doc.set_cursor(1, 0, select=3)  # 选区太短
    dlg = SelCiteDialog(win.session, win.word_pool())
    _OPEN.append(dlg)
    dlg.start()
    qtbot.waitUntil(lambda: dlg.state == "error", timeout=TIMEOUT)
    assert dlg.status_line.text() == "选中的文字太短"
    assert dlg._auto_close.isActive() and dlg._auto_close.interval() == dlg_mod.ERROR_CLOSE_MS


def test_open_in_writing_emits_job_and_main_window_shows_card(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    win, _doc, _w = env
    dlg = _dialog(qtbot, win, [KEY_A])
    assert not dlg.open_btn.isEnabled()  # 还没有任务号
    ctx = win.session.ctx
    rec = ctx.state.job_create("word_cite_selection", {})
    ctx.state.job_update(rec.id, status="running")
    ctx.state.job_update(
        rec.id, status="succeeded", result=_result(_target(win), [KEY_A]).model_dump(mode="json")
    )
    dlg.job_id = rec.id
    dlg._update_buttons()
    assert dlg.open_btn.isEnabled()
    dlg.open_in_writing.connect(win.open_selcite_job)
    dlg.open_writing()
    assert win.current_page() == "writing"
    page = win.pages["writing"]
    assert isinstance(page, WritingPage) and page.section == "cite"
    qtbot.waitUntil(lambda: page.cite.view is not None, timeout=TIMEOUT)
    assert page.cite.source is not None and page.cite.source.sentence == _target(win).sentence


# ---- 控制器与主窗口 ----


def test_controller_keeps_one_dialog(qtbot, env, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    win, _doc, _w = env
    monkeypatch.setattr(SelCiteDialog, "submit", lambda self, t: None)
    monkeypatch.setattr(SelCiteDialog, "show_front", lambda self: None)
    ctl: SelCiteController = win.selcite
    first = ctl.trigger()
    assert first is not None and ctl.dialog is first
    second = ctl.trigger()
    assert second is not None and second is not first and ctl.dialog is second
    assert first._closing and not second._closing
    ctl.close()
    assert second._closing and ctl.dialog is None


def test_hotkey_press_opens_dialog(qtbot, env, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    win, _doc, _w = env
    monkeypatch.setattr(SelCiteDialog, "submit", lambda self, t: None)
    monkeypatch.setattr(SelCiteDialog, "show_front", lambda self: None)
    win._hotkey.fire()
    assert win.selcite.dialog is not None
    win.selcite.close()


def test_main_window_registers_default_and_unregisters_slot(
    qtbot, env, hotkey_backend: FakeHotkeyBackend
) -> None:  # type: ignore[no-untyped-def]
    win, _doc, _w = env
    assert win.hotkey_status.state == "ok" and win.hotkey_status.text == "Ctrl+Shift+I"
    assert list(hotkey_backend.registered.values()) == [(6, ord("I"))]


def test_main_window_honours_setting_and_off(
    qtbot, lib: Path, gui_settings: QSettings, hotkey_backend: FakeHotkeyBackend
) -> None:  # type: ignore[no-untyped-def]
    gui_settings.setValue(hotkey.SHORTCUT_PREF, "")
    win, launcher = _open(qtbot, lib, gui_settings)
    try:
        assert win.hotkey_status.state == "off" and hotkey_backend.registered == {}
    finally:
        win.close()
        launcher.shutdown()


# ---- 设置页一行 ----


def _settings_panel(win: MainWindow) -> WritingPrefsPanel:
    win.show_page("settings")
    page = win.pages["settings"]
    assert isinstance(page, SettingsPage)
    page.request_section("writing")
    panel = page.panels["writing"]
    assert isinstance(panel, WritingPrefsPanel)
    return panel


def test_settings_row_shows_default_changes_and_restores(
    qtbot, env, gui_settings: QSettings, hotkey_backend: FakeHotkeyBackend
) -> None:  # type: ignore[no-untyped-def]
    win, _doc, _w = env
    panel = _settings_panel(win)
    panel.load()
    assert panel.edit.text() == "Ctrl+Shift+I" and not panel.state_line.isVisibleTo(panel)
    panel.edit.setText("alt+ctrl+f9")
    panel.commit()
    assert panel.edit.text() == "Ctrl+Alt+F9"
    assert list(hotkey_backend.registered.values()) == [(3, 0x78)]
    assert gui_settings.value(hotkey.SHORTCUT_PREF) == "Ctrl+Alt+F9"
    panel.restore_default()
    assert panel.edit.text() == hotkey.DEFAULT_HOTKEY
    assert gui_settings.value(hotkey.SHORTCUT_PREF) == hotkey.DEFAULT_HOTKEY
    panel.edit.setText("")  # 空 = 关
    panel.commit()
    assert hotkey_backend.registered == {} and gui_settings.value(hotkey.SHORTCUT_PREF) in (
        "",
        None,
    )
    assert win.hotkey_status.state == "off"


def test_settings_row_red_text_when_taken(qtbot, env, hotkey_backend: FakeHotkeyBackend) -> None:  # type: ignore[no-untyped-def]
    win, _doc, _w = env
    panel = _settings_panel(win)
    hotkey_backend.taken.add((3, 0x78))
    panel.edit.setText("Ctrl+Alt+F9")
    panel.commit()
    assert panel.state_line.text() == "这个快捷键被占用了" and panel.state_line.isVisibleTo(panel)
    panel.edit.setText("Ctrl+Alt+F8")
    panel.commit()
    assert not panel.state_line.isVisibleTo(panel)


def test_hotkey_edit_records_key_press(qtbot, env) -> None:  # type: ignore[no-untyped-def]
    win, _doc, _w = env
    panel = _settings_panel(win)
    qtbot.keyClick(
        panel.edit,
        Qt.Key.Key_G,
        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
    )
    assert panel.edit.text() == "Ctrl+Shift+G"
    qtbot.keyClick(panel.edit, Qt.Key.Key_Backspace)
    assert panel.edit.text() == ""


# ---- 写作页引文献卡 ----


@pytest.fixture
def card(qtbot, env) -> tuple[MainWindow, CitePanel, FakeDoc, list[str]]:  # type: ignore[no-untyped-def]
    win, doc, _w = env
    page = win.pages["writing"]
    assert isinstance(page, WritingPage)
    notices: list[str] = []
    page.cite.notify = notices.append  # type: ignore[method-assign]
    win.show_page("writing")
    page.set_section("cite")
    return win, page.cite, doc, notices


def test_card_fetch_selection_fills_text_mode_and_source(qtbot, card) -> None:  # type: ignore[no-untyped-def]
    _win, panel, _doc, _n = card
    panel.fetch_btn.clicked.emit()
    qtbot.waitUntil(lambda: panel.source is not None, timeout=TIMEOUT)
    assert panel.text.toPlainText().startswith("配位环境")
    assert panel.mode.currentData() == "sentence"
    assert panel.source_line.isVisibleTo(panel)
    assert panel.source_line.text() == "来自 Word：稿.docx 第 1 段"
    panel.text.setPlainText("我改了正文")
    assert panel.source is None and not panel.source_line.isVisibleTo(panel)


def test_card_fetch_failure_shows_reason_only(qtbot, card) -> None:  # type: ignore[no-untyped-def]
    _win, panel, doc, _n = card
    doc.set_cursor(1, 0, select=2)
    panel.fetch_btn.clicked.emit()
    qtbot.waitUntil(lambda: panel.state_line.text() == "选中的文字太短", timeout=TIMEOUT)
    assert panel.source is None and panel.text.toPlainText() == ""


def _finished_selection_job(win: MainWindow, support: list[str]) -> str:
    ctx = win.session.ctx
    rec = ctx.state.job_create("word_cite_selection", {})
    ctx.state.job_update(rec.id, status="running")
    ctx.state.job_update(
        rec.id, status="succeeded", result=_result(_target(win), support).model_dump(mode="json")
    )
    return rec.id


def test_card_inserts_at_source_sentence_not_caret(qtbot, card) -> None:  # type: ignore[no-untyped-def]
    win, panel, doc, notices = card
    panel.fetch_btn.clicked.emit()
    qtbot.waitUntil(lambda: panel.source is not None, timeout=TIMEOUT)
    panel.open_job(_finished_selection_job(win, [KEY_A]))
    qtbot.waitUntil(lambda: panel.view is not None and bool(panel.cards), timeout=TIMEOUT)
    assert panel.source is not None  # 任务结果自带来源句
    doc.set_cursor(1, 5)  # 光标挪到别处
    panel.insert_selected()
    qtbot.waitUntil(lambda: bool(notices), timeout=TIMEOUT)
    assert notices[-1].startswith("已插到句末 ")
    (c,) = doc.cite_controls()
    assert doc.para_text(0).index(c.text) < doc.para_text(0).index(S2[:4])
    assert doc.para_text(1).count(c.text) == 0


def test_card_own_cite_job_keeps_source_and_inserts_at_sentence(qtbot, card, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """10g ★ 验收发现：卡片"找文献"发起的是 cite 任务，结果里没有 target；
    打开结果时曾把来源句清掉，插入就退回了光标处。"""
    from papernest.services.citations import CiteResult

    win, panel, doc, notices = card
    ctx = win.session.ctx
    panel.fetch_btn.clicked.emit()
    qtbot.waitUntil(lambda: panel.source is not None, timeout=TIMEOUT)

    def fake_submit(kind: str, payload: dict) -> str:  # type: ignore[type-arg]
        assert kind == "cite"
        rec = ctx.state.job_create("cite", payload)
        ctx.state.job_update(rec.id, status="running")
        claim = ClaimResult(text=S1, needs_citation=True, judged=[_j(KEY_A, "support", "Ti")])
        res = CiteResult(claims=[claim], llm_calls=2)
        ctx.state.job_update(rec.id, status="succeeded", result=res.model_dump(mode="json"))
        return rec.id

    monkeypatch.setattr(win.session.runner, "submit", fake_submit)
    monkeypatch.setattr(panel, "confirm_calls", lambda _v: True)
    panel.go_btn.clicked.emit()
    qtbot.waitUntil(lambda: panel.view is not None and bool(panel.cards), timeout=TIMEOUT)
    assert panel.source is not None and panel.source_line.isVisibleTo(panel)
    doc.set_cursor(1, 5)  # 光标挪到别段
    panel.insert_selected()
    qtbot.waitUntil(lambda: bool(notices), timeout=TIMEOUT)
    assert notices[-1].startswith("已插到句末 ")
    (c,) = doc.cite_controls()
    assert doc.para_text(0).index(c.text) < doc.para_text(0).index(S2[:4])
    assert doc.para_text(1).count(c.text) == 0


def test_card_rows_show_already_cited_number(qtbot, card) -> None:  # type: ignore[no-untyped-def]
    from papernest.services import word as W

    win, panel, doc, _n = card
    doc.set_cursor(1, 2)
    W.insert_citation(win.session.ctx, None, [KEY_B])
    doc.set_cursor(0, 0, select=len(S1))
    panel.open_job(_finished_selection_job(win, [KEY_A, KEY_B]))
    qtbot.waitUntil(lambda: panel.view is not None and bool(panel.cards), timeout=TIMEOUT)
    rows = {r.citekey: r for c in panel.cards for r in c.rows}
    qtbot.waitUntil(lambda: rows[KEY_B].cited_line.isVisibleTo(panel), timeout=TIMEOUT)
    assert rows[KEY_B].cited_line.text() == "文中已引 [1]"
    assert not rows[KEY_A].cited_line.isVisibleTo(panel)


def test_card_without_source_still_inserts_at_caret(qtbot, card) -> None:  # type: ignore[no-untyped-def]
    win, panel, doc, notices = card
    ctx = win.session.ctx
    rec = ctx.state.job_create("word_cite_selection", {})
    ctx.state.job_update(rec.id, status="running")
    ctx.state.job_update(
        rec.id, status="succeeded", result=_result(_target(win), [KEY_A]).model_dump(mode="json")
    )
    panel.open_job(rec.id)
    qtbot.waitUntil(lambda: panel.view is not None and bool(panel.cards), timeout=TIMEOUT)
    panel.text.setPlainText("手改过的正文")  # 清掉来源
    assert panel.source is None
    doc.set_cursor(1, 5)
    panel.insert_selected()
    qtbot.waitUntil(lambda: bool(notices), timeout=TIMEOUT)
    assert notices[-1].startswith("已插入 ")
    assert (
        len(doc.cite_controls()) == 1 and doc.para_text(1) != "后面还有一段正文用来占位，长度足够。"
    )
