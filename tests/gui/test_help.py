"""使用说明（10c 第 7 段验收时用户要求）：章节读取、窗口切章、侧栏入口与 F1、首次启动只弹一次。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings, Qt

from papernest.interfaces.gui import help_data
from papernest.interfaces.gui.dialogs.help import HelpWindow
from papernest.interfaces.gui.main_window import MainWindow
from tests.gui.test_shell import window  # noqa: F401  夹具


def _write(folder: Path) -> Path:
    folder.mkdir()
    (folder / "01-quickstart.md").write_text("# 快速上手\n\n第一步 <!-- 待核 -->\n", "utf-8")
    (folder / "03-library.md").write_text("# 文献页\n\n## 搜索\n\n正文\n", "utf-8")
    (folder / "notes.txt").write_text("不是章节", "utf-8")
    return folder


def test_load_chapters_strips_title_and_comments(tmp_path: Path) -> None:
    chs = help_data.load_chapters(_write(tmp_path / "h"))
    assert [(c.key, c.title) for c in chs] == [("quickstart", "快速上手"), ("library", "文献页")]
    assert chs[0].text == "第一步"
    assert help_data.chapter_for_page("inbox") == "inbox"
    assert help_data.chapter_for_page("??") == help_data.QUICKSTART


def test_window_switches_chapter(qtbot, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    w = HelpWindow(chapters=help_data.load_chapters(_write(tmp_path / "h")))
    qtbot.addWidget(w)
    assert w.current == "quickstart" and w.heading.text() == "快速上手"
    w.toc.clicked.emit("library")
    assert w.current == "library" and w.heading.text() == "文献页"
    assert "搜索" in w.view.toPlainText()
    w.open_chapter("nope")  # 不存在的章：回到第一章
    assert w.current == "quickstart"


def test_real_chapters_cover_every_page() -> None:
    keys = {c.key for c in help_data.load_chapters()}
    assert help_data.QUICKSTART in keys
    assert set(help_data.PAGE_CHAPTER.values()) <= keys
    for c in help_data.load_chapters():
        assert c.title and len(c.text) > 200, c.key
        assert "<!--" not in c.text


def test_sidebar_link_and_f1_open_current_page_chapter(qtbot, window: MainWindow) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    window.show_page("inbox")
    qtbot.mouseClick(window.sidebar.help_link, Qt.MouseButton.LeftButton)
    h = window._help
    assert h is not None and h.isVisible() and h.current == "inbox"
    window.show_page("settings")
    assert window.open_help() is h and h.current == "settings"  # 同一个窗口


def test_first_help_only_once(qtbot, window: MainWindow) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    s = window.settings
    assert isinstance(s, QSettings)
    s.remove("help/seen")
    assert window.maybe_first_help()
    assert window._help is not None and window._help.current == help_data.QUICKSTART
    assert not window.maybe_first_help()


def test_manage_link_goes_to_tag_vocab(qtbot, window: MainWindow) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    lib = window.pages["library"]
    qtbot.mouseClick(lib.manage_link, Qt.MouseButton.LeftButton)  # type: ignore[attr-defined]
    page = window.pages["settings"]
    assert window.current_page() == "settings"
    assert page.section == "vocab"  # type: ignore[attr-defined]
    assert page.panels["vocab"].name == "tags"  # type: ignore[attr-defined]


def test_chapter_images_exist_and_fit(qtbot) -> None:  # type: ignore[no-untyped-def]
    import re

    from PySide6.QtGui import QTextCursor

    names = set()
    for c in help_data.load_chapters():
        names |= set(re.findall(r"\]\((img/[^)]+)\)", c.text))
    assert names, "使用说明应当有配图"
    for n in names:
        assert (help_data.help_dir() / n).is_file(), n

    w = HelpWindow()
    qtbot.addWidget(w)
    w.resize(900, 700)
    w.show()
    w.open_chapter("inbox")
    doc = w.view.document()
    cur = QTextCursor(doc)
    widths = []
    for i, ch in enumerate(doc.toPlainText()):
        if ch == "￼":
            cur.setPosition(i)
            cur.setPosition(i + 1, QTextCursor.MoveMode.KeepAnchor)
            widths.append(cur.charFormat().toImageFormat().width())
    assert widths and all(0 < x <= w.view.viewport().width() for x in widths)


def test_esc_closes_help(qtbot, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    w = HelpWindow(chapters=help_data.load_chapters(_write(tmp_path / "h")))
    qtbot.addWidget(w)
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    w.show()
    assert w.isVisible()
    qtbot.keyClick(w, Qt.Key.Key_Escape)
    assert not w.isVisible()
