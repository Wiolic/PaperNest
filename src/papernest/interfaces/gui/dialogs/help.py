"""使用说明窗口（10c 第 7 段验收时用户要求）：非模态，左目录右正文，可边看边操作。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QKeyEvent
from PySide6.QtWidgets import QFrame, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.help_data import QUICKSTART, Chapter, help_dir, load_chapters
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.markdown import MarkdownView
from papernest.interfaces.gui.widgets.writing import SideItem, SideRows

TITLE = "PaperNest 使用说明"
TOC_H = 42


class HelpToc(SideRows):
    """章节目录：比侧栏行高、字大（用户验收时嫌小）。"""

    @staticmethod
    def _h(it: SideItem) -> int:
        return TOC_H

    def _font(self, it: SideItem, active: bool) -> QFont:
        w = QFont.Weight.DemiBold if active else QFont.Weight.Normal
        return theme.font(15.5, weight=w)


class HelpWindow(QWidget):
    def __init__(
        self, parent: QWidget | None = None, chapters: list[Chapter] | None = None
    ) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle(TITLE)
        self.resize(1180, 840)
        self.setStyleSheet(f"HelpWindow {{ background: {theme.CARD}; }}")
        self.chapters = chapters if chapters is not None else load_chapters()
        self.current = ""

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        side = QWidget()
        side.setObjectName("help-side")
        side.setFixedWidth(250)
        side.setStyleSheet(
            f"#help-side {{ background: {theme.PANEL_2}; border-right: 1px solid {theme.LINE_2}; }}"
        )
        sl = QVBoxLayout(side)
        sl.setContentsMargins(10, 18, 10, 12)
        sl.setSpacing(10)
        bold = QFont.Weight.DemiBold
        sl.addWidget(TextLine("使用说明", theme.font(18, weight=bold), theme.INK, height=28))
        self.toc = HelpToc()
        self.toc.set_items([SideItem(c.key, c.title) for c in self.chapters])
        self.toc.clicked.connect(self.open_chapter)
        sl.addWidget(self.toc)
        sl.addStretch(1)
        sl.addWidget(TextLine("F1 打开 · Esc 关闭", theme.font(13), theme.INK_3, height=20))
        row.addWidget(side)

        self.body_scroll = QScrollArea()
        self.body_scroll.setWidgetResizable(True)
        self.body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        body.setObjectName("help-body")
        body.setStyleSheet(f"#help-body {{ background: {theme.CARD}; }}")
        bl = QVBoxLayout(body)
        bl.setContentsMargins(40, 28, 40, 40)
        bl.setSpacing(14)
        self.heading = TextLine(
            "", theme.font(24, weight=QFont.Weight.DemiBold), theme.INK, height=38
        )
        bl.addWidget(self.heading)
        self.view = MarkdownView(
            size=15,
            line_height=175,
            heading_sizes={1: 20, 2: 18, 3: 16},
            image_root=help_dir(),
            tidy_lists=True,
        )
        bl.addWidget(self.view)
        bl.addStretch(1)
        self.body_scroll.setWidget(body)
        row.addWidget(self.body_scroll, 1)
        if self.chapters:
            self.open_chapter(QUICKSTART)

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        if e.key() == Qt.Key.Key_Escape:  # Esc 关掉说明窗口（用户验收时要求）
            self.close()
            return
        super().keyPressEvent(e)

    def open_chapter(self, key: str) -> None:
        ch = next((c for c in self.chapters if c.key == key), None) or (
            self.chapters[0] if self.chapters else None
        )
        if ch is None:
            return
        self.current = ch.key
        self.toc.set_active(ch.key)
        self.heading.set_text(ch.title)
        self.view.set_markdown(ch.text)
        self.body_scroll.verticalScrollBar().setValue(0)
