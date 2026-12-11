"""文献页编辑（规格 10c 第 5.2 节、第 7 节，第 3 段）：打星即写、加/删标签（候选弹窗）、
研究笔记保存与放弃、按钮行与"更多"菜单、插入到 Word（FakeWord）。

只用 tests/gui/sample_library.py 的虚构库；不触网、不起 Word。每项都核对笔记文件与索引。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, QSettings, Qt
from PySide6.QtGui import QKeySequence, QMouseEvent, QShortcut
from PySide6.QtWidgets import QApplication

from papernest.core.note_io import read_note, research_note_text
from papernest.core.vocab import Vocab
from papernest.interfaces.gui.dialogs.tag_picker import build_options
from papernest.interfaces.gui.library_data import TagInfo
from papernest.interfaces.gui.main_window import MainWindow
from papernest.interfaces.gui.pages.library import LibraryPage
from papernest.services.word.port import CITE_PREFIX
from tests.fakes.word import FakeDoc, FakeWord
from tests.gui.sample_library import FEATURED, make_sample_library
from tests.gui.test_library_page import TIMEOUT, _open, _page, _wait_list

FIRST = FEATURED[0][0]  # 4 星，标签 单原子、CO2RR，有研究笔记
SECOND = FEATURED[1][0]  # 0 星，无研究笔记，没有 PDF


@pytest.fixture
def lib(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_sample_library(tmp_path_factory.mktemp("e") / "lib", 30)


@pytest.fixture
def opened(qtbot, lib: Path, gui_settings: QSettings) -> Iterator[tuple[MainWindow, LibraryPage]]:  # type: ignore[no-untyped-def]
    win, launcher = _open(qtbot, lib, gui_settings)
    page = _page(win)
    _wait_list(qtbot, page)
    qtbot.waitUntil(lambda: bool(page.tag_list.tag_model.tags()), timeout=TIMEOUT)
    yield win, page
    if page.picker is not None:
        page.picker.close()
    win.close()
    launcher.shutdown()


def _open_detail(qtbot, page: LibraryPage, ck: str) -> None:  # type: ignore[no-untyped-def]
    page.open_paper(ck)
    qtbot.waitUntil(
        lambda: page.detail.data is not None and page.detail.data.citekey == ck, timeout=TIMEOUT
    )


def _settle(qtbot, page: LibraryPage) -> None:  # type: ignore[no-untyped-def]
    """等编辑队列空、刷新完。"""
    qtbot.waitUntil(page.edits_idle, timeout=TIMEOUT)
    qtbot.waitUntil(lambda: not page.loading, timeout=TIMEOUT)


def _note(page: LibraryPage, ck: str):  # type: ignore[no-untyped-def]  # noqa: ANN202
    ctx = page.session.ctx  # type: ignore[union-attr]
    return read_note(ctx.library.note_path(ck), ctx.library.config.note.sections)


def _row(page: LibraryPage, ck: str):  # type: ignore[no-untyped-def]  # noqa: ANN202
    return page.session.ctx.index.get(ck)  # type: ignore[union-attr]


# ---- 打星 ----


def test_star_click_writes_and_clears(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    _open_detail(qtbot, page, FIRST)
    stars = page.detail.stars
    assert stars.rating() == 4
    qtbot.mouseClick(stars, Qt.MouseButton.LeftButton, pos=stars.star_center(2).toPoint())
    assert stars.rating() == 2  # 乐观更新
    _settle(qtbot, page)
    assert _note(page, FIRST).paper.rating == 2
    assert _row(page, FIRST).rating == 2
    qtbot.waitUntil(
        lambda: page.model.row_data(page.model.row_of(FIRST)).rating == 2,  # type: ignore[union-attr]
        timeout=TIMEOUT,
    )
    # 点当前那颗清零
    qtbot.mouseClick(stars, Qt.MouseButton.LeftButton, pos=stars.star_center(2).toPoint())
    _settle(qtbot, page)
    assert stars.rating() == 0
    assert _note(page, FIRST).paper.rating is None
    assert _row(page, FIRST).rating in (None, 0)


def test_star_hover_preview(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    _open_detail(qtbot, page, SECOND)
    stars = page.detail.stars
    # 不上屏的窗口收不到 QTest.mouseMove 合成的悬停，直接发移动事件
    pos = stars.star_center(3)
    ev = QMouseEvent(
        QEvent.Type.MouseMove,
        pos,
        stars.mapToGlobal(pos),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(stars, ev)
    assert stars.hover_value() == 3
    assert stars.rating() == 0  # 只是预览，不写


def test_rapid_star_clicks_land_in_order(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    """连点几颗星：串行队列按顺序落盘，最后一次为准。"""
    _win, page = opened
    _open_detail(qtbot, page, SECOND)
    for n in (1, 5, 3):
        page.detail.stars.click_star(n)
    _settle(qtbot, page)
    assert _note(page, SECOND).paper.rating == 3
    assert page.detail.stars.rating() == 3


# ---- 标签 ----


def test_remove_tag_by_x(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    before = page.tag_list.tag_model.info("CO2RR")
    assert before is not None
    _open_detail(qtbot, page, FIRST)
    chip = next(c for c in page.detail.tag_chips() if c.name == "CO2RR")
    qtbot.mouseClick(chip, Qt.MouseButton.LeftButton, pos=chip.x_rect().center().toPoint())
    assert page.detail.tags() == ["单原子"]
    _settle(qtbot, page)
    assert _note(page, FIRST).paper.tags == ["单原子"]
    assert "CO2RR" not in _row(page, FIRST).tags
    qtbot.waitUntil(
        lambda: page.tag_list.tag_model.info("CO2RR").count == before.count - 1,  # type: ignore[union-attr]
        timeout=TIMEOUT,
    )


def test_picker_options() -> None:
    tags = [TagInfo("原位表征", 9, None), TagInfo("析氧", 20, None), TagInfo("配位化学", 3, None)]
    common = build_options(tags, ["析氧"], "")
    assert common[0].kind == "head" and [o.name for o in common[1:]] == ["原位表征", "配位化学"]
    hits = build_options(tags, [], "配位")
    assert [(o.kind, o.name) for o in hits] == [("tag", "配位化学"), ("new", "配位")]
    exact = build_options(tags, [], "析氧")
    assert [o.kind for o in exact] == ["tag"]  # 完全同名不给"新建"
    assert build_options(tags, ["析氧"], "析氧") == []  # 已有的不重复给


def test_tag_picker_add_existing_new_and_backspace(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    _open_detail(qtbot, page, FIRST)
    page.open_tag_picker()
    picker = page.picker
    assert picker is not None and page.detail.add_chip.is_on()
    # 输入即过滤；回车加入当前项，弹窗不关
    # QTest.keyClicks 逐键输入中文会让进程崩溃（Windows 上的测试工具问题），中文用 setText
    picker.edit.setText("原位")
    first = picker.current_option()
    assert first is not None and first.name == "原位表征" and first.kind == "tag"
    qtbot.keyClick(picker.edit, Qt.Key.Key_Return)
    assert page.detail.tags() == ["单原子", "CO2RR", "原位表征"]
    assert picker.edit.text() == "" and page.picker is picker
    # 新建标签：末项"新建标签'…'"，↓ 移到它再回车
    qtbot.keyClicks(picker.edit, "zzNewTag")
    opts = picker.options()
    assert opts[-1].kind == "new" and opts[-1].name == "zzNewTag"
    for _ in range(len(opts)):
        qtbot.keyClick(picker.edit, Qt.Key.Key_Down)
    qtbot.keyClick(picker.edit, Qt.Key.Key_Return)
    _settle(qtbot, page)
    tags = _note(page, FIRST).paper.tags
    assert tags == ["单原子", "CO2RR", "原位表征", "zzNewTag"]
    vocab = Vocab.load(page.session.ctx.library.root / "vocab")  # type: ignore[union-attr]
    entry = vocab.tag_entry("zzNewTag")
    assert entry is not None and entry.unreviewed
    # 输入为空时退格删最后一个
    qtbot.keyClick(picker.edit, Qt.Key.Key_Backspace)
    _settle(qtbot, page)
    assert _note(page, FIRST).paper.tags == ["单原子", "CO2RR", "原位表征"]
    assert set(_row(page, FIRST).tags) == {"单原子", "CO2RR", "原位表征"}
    qtbot.waitUntil(
        lambda: (i := page.tag_list.tag_model.info("zzNewTag")) is not None and i.count == 0,
        timeout=TIMEOUT,
    )
    # Esc 关闭
    qtbot.keyClick(picker.edit, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: page.picker is None, timeout=2000)
    assert not page.detail.add_chip.is_on()


def test_t_shortcut_opens_picker(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    """快捷键 T（不上屏的窗口不是活动窗口，收不到真实按键：找到快捷键对象触发它）。"""
    _win, page = opened
    sc = next(s for s in page.findChildren(QShortcut) if s.key() == QKeySequence(Qt.Key.Key_T))
    sc.activated.emit()
    assert page.picker is None  # 详情没打开时不弹
    _open_detail(qtbot, page, FIRST)
    sc.activated.emit()
    assert page.picker is not None


# ---- 研究笔记 ----


def test_note_save_with_ctrl_enter_and_demote_warning(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    _open_detail(qtbot, page, SECOND)
    note = page.detail.note
    assert note.placeholder.isVisibleTo(page.detail)
    note.start_edit()
    assert note.is_editing() and note.editor.isVisibleTo(page.detail)
    note.editor.setPlainText("第一条想法\n## 小标题\n第二行")
    qtbot.keyClick(note.editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    _settle(qtbot, page)
    qtbot.waitUntil(lambda: not note.is_editing(), timeout=TIMEOUT)
    saved = research_note_text(_note(page, SECOND))
    assert "第一条想法" in saved and "### 小标题" in saved and "\n## 小标题" not in saved
    assert "降为三级标题" in note.warning.text() and note.warning.isVisibleTo(page.detail)
    assert _row(page, SECOND).has_research_note
    meta = page.session.ctx.state.research_meta()  # type: ignore[union-attr]
    assert SECOND in meta
    qtbot.waitUntil(
        lambda: page.model.row_data(page.model.row_of(SECOND)).note.startswith("第一条想法"),  # type: ignore[union-attr]
        timeout=TIMEOUT,
    )


def test_note_escape_discards(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    _open_detail(qtbot, page, FIRST)
    before = research_note_text(_note(page, FIRST))
    note = page.detail.note
    note.start_edit()
    note.editor.setPlainText("改了但不要")
    qtbot.keyClick(note.editor, Qt.Key.Key_Escape)
    assert not note.is_editing()
    assert page.detail_open  # Esc 只收起编辑器，不关详情
    _settle(qtbot, page)
    assert research_note_text(_note(page, FIRST)) == before


def test_note_unsaved_prompt_on_switch(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    _open_detail(qtbot, page, SECOND)
    asked: list[bool] = []

    def ask() -> bool:
        asked.append(True)
        return True

    monkeypatch.setattr(page, "ask_save_note", ask)
    page.detail.note.start_edit()
    page.detail.note.editor.setPlainText("切走前保存")
    _open_detail(qtbot, page, FIRST)
    _settle(qtbot, page)
    assert asked == [True]
    assert research_note_text(_note(page, SECOND)) == "切走前保存"
    assert not page.detail.note.is_editing()


# ---- 按钮行与"更多" ----


def test_buttons_open_copy_and_disabled(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    ctx = page.session.ctx  # type: ignore[union-attr]
    opened_paths: list[Path] = []
    ctx.opener = opened_paths.append
    _open_detail(qtbot, page, FIRST)
    d = page.detail
    assert d.btn_pdf.isEnabled() and d.btn_pdf.text() == "打开 PDF"
    assert not d.btn_si.isEnabled()  # 样例库没有 SI
    d.btn_pdf.click()
    qtbot.waitUntil(lambda: bool(opened_paths), timeout=TIMEOUT)
    assert opened_paths[0] == ctx.library.main_file(FIRST)
    d.btn_copy.click()
    assert QApplication.clipboard().text() == FIRST
    assert d.btn_copy.text() == "已复制"
    _open_detail(qtbot, page, SECOND)
    assert not page.detail.btn_pdf.isEnabled()  # 没有 PDF


def test_more_menu_actions(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    ctx = page.session.ctx  # type: ignore[union-attr]
    opened_paths: list[Path] = []
    ctx.opener = opened_paths.append
    _open_detail(qtbot, page, FIRST)
    menu = page.build_more_menu(FIRST)
    acts = {a.text(): a for a in menu.actions() if a.text()}
    assert list(acts) == [
        "在资源管理器中显示",
        "复制引用",
        "重新生成笔记…",
        "相关文献（无）",
        "移到回收区…",
    ]
    assert not acts["相关文献（无）"].isEnabled()
    acts["在资源管理器中显示"].trigger()
    qtbot.waitUntil(lambda: bool(opened_paths), timeout=TIMEOUT)
    assert opened_paths[0] == ctx.library.main_file(FIRST).parent  # type: ignore[union-attr]
    QApplication.clipboard().clear()
    acts["复制引用"].trigger()
    # 默认样式 ACS 会把标题改成词首大写
    qtbot.waitUntil(
        lambda: "ni single-atom" in QApplication.clipboard().text().lower(), timeout=TIMEOUT
    )
    assert not QApplication.clipboard().text().startswith("[")
    # 重新生成：预览 → 确认 → 提交 regenerate 任务（替换 submit，不真跑）
    submitted: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(page, "confirm_regenerate", lambda _ck, _p: True)
    monkeypatch.setattr(
        page.session.runner,  # type: ignore[union-attr]
        "submit",
        lambda kind, params: submitted.append((kind, params)) or "job-1",
    )
    acts["重新生成笔记…"].trigger()
    qtbot.waitUntil(lambda: bool(submitted), timeout=TIMEOUT)
    kind, params = submitted[0]
    assert kind == "regenerate"
    assert params["selection"]["citekeys"] == [FIRST]  # type: ignore[index]
    assert params["include_read"] is True and params["force"] is True


def test_related_menu_locates(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    ctx = page.session.ctx  # type: ignore[union-attr]
    path = ctx.library.note_path(FIRST)
    text = path.read_text(encoding="utf-8").replace("related: []", f"related:\n- {SECOND}", 1)
    path.write_bytes(text.encode("utf-8"))
    _open_detail(qtbot, page, FIRST)
    assert page.detail.data is not None and page.detail.data.related == [SECOND]
    menu = page.build_more_menu(FIRST)
    sub = next(a.menu() for a in menu.actions() if a.text() == "相关文献")
    sub.actions()[0].trigger()  # type: ignore[union-attr]
    qtbot.waitUntil(
        lambda: page.detail.data is not None and page.detail.data.citekey == SECOND,
        timeout=TIMEOUT,
    )


def test_trash_moves_to_recycle(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    win, page = opened
    ctx = page.session.ctx  # type: ignore[union-attr]
    total = page.result.library_total  # type: ignore[union-attr]
    _open_detail(qtbot, page, SECOND)
    plans: list[object] = []
    monkeypatch.setattr(page, "confirm_trash", lambda plan: plans.append(plan) or True)
    page.trash(SECOND)
    qtbot.waitUntil(lambda: not page.detail_open, timeout=TIMEOUT)
    _wait_list(qtbot, page)
    qtbot.waitUntil(
        lambda: page.result is not None and page.result.library_total == total - 1,
        timeout=TIMEOUT,
    )
    assert plans and not ctx.library.note_path(SECOND).exists()
    assert ctx.index.get(SECOND) is None
    assert page.model.row_of(SECOND) < 0
    assert "回收区" in win.message_bar.message() and win.message_bar.is_info()


def test_trash_cancel_keeps(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    ctx = page.session.ctx  # type: ignore[union-attr]
    _open_detail(qtbot, page, SECOND)
    seen: list[object] = []
    monkeypatch.setattr(page, "confirm_trash", lambda plan: seen.append(plan) or False)
    page.trash(SECOND)
    qtbot.waitUntil(lambda: bool(seen), timeout=TIMEOUT)
    assert ctx.library.note_path(SECOND).exists() and page.detail_open


def test_insert_to_word_with_fake(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    doc = FakeDoc("论文", ["正文第一段。"])
    fake = FakeWord([doc])
    page.session.ctx.word = lambda: fake  # type: ignore[union-attr]
    _open_detail(qtbot, page, FIRST)
    page.detail.btn_word.click()
    qtbot.waitUntil(lambda: page.detail.btn_word.text() == "已插入", timeout=TIMEOUT)
    cites = [c for c in doc.controls() if c.tag.startswith(CITE_PREFIX)]
    assert len(cites) == 1
    assert "PaperNest：插入引用" in doc.undo_records
    keys = page.session.ctx.state.get_word_cite(cites[0].tag[len(CITE_PREFIX) :])  # type: ignore[union-attr]
    assert keys == [FIRST]


def test_insert_to_word_unavailable_shows_message(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    win, page = opened
    page.session.ctx.word = lambda: FakeWord([])  # type: ignore[union-attr]  # 没有打开的文档
    _open_detail(qtbot, page, FIRST)
    page.detail.btn_word.click()
    qtbot.waitUntil(lambda: bool(win.message_bar.message()), timeout=TIMEOUT)
    assert not win.message_bar.is_info()


def test_detail_popup_point(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    """候选弹窗出现在"+ 标签"下方。"""
    _win, page = opened
    _open_detail(qtbot, page, FIRST)
    page.open_tag_picker()
    picker = page.picker
    assert picker is not None
    chip = page.detail.add_chip
    below = chip.mapToGlobal(QPoint(0, chip.height()))
    assert picker.geometry().top() >= below.y() - 8
