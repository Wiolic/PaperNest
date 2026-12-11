"""页面基类：主区内容 + 侧栏分类区；拿到会话后各页自己在工作线程里加载数据。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QVBoxLayout, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.widgets.common import TextLine

if TYPE_CHECKING:
    from papernest.interfaces.gui.session import GuiSession


class Page(QWidget):
    key = ""
    title = ""
    # 设计稿还没画到/本段未实现时主区显示的一句话
    placeholder = ""
    side_heading = ""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session: GuiSession | None = None
        self.setObjectName(f"page-{self.key}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)
        self.title_line = TextLine(
            self.title,
            theme.font(theme.FS_PAGE_TITLE, weight=QFont.Weight.Bold),
            theme.INK,
            height=30,
        )
        lay.addWidget(self.title_line)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.body, 1)
        if self.placeholder:
            hint = TextLine(
                self.placeholder,
                theme.font(13),
                theme.INK_3,
                height=40,
                align=Qt.AlignmentFlag.AlignHCenter,
            )
            self.body_layout.addStretch(1)
            self.body_layout.addWidget(hint)
            self.body_layout.addStretch(2)
        self._side = self.build_side()

    def build_side(self) -> QWidget:
        """侧栏里本页的分类区；子类覆盖。"""
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(2, 12, 2, 0)
        lay.setSpacing(4)
        if self.side_heading:
            lay.addWidget(
                TextLine(
                    self.side_heading,
                    theme.font(12, weight=QFont.Weight.DemiBold),
                    theme.INK_3,
                    height=22,
                )
            )
        lay.addStretch(1)
        return w

    def side_widget(self) -> QWidget:
        return self._side

    def set_settings(self, settings: QSettings | None) -> None:
        """界面状态（列宽、分隔条…）存在这里；默认不用。"""

    def set_session(self, session: GuiSession | None) -> None:
        self.session = session

    def can_leave(self) -> bool:
        """切到别的页或关窗前：有未保存修改时问用户；返回 False 就留在本页。"""
        return True
