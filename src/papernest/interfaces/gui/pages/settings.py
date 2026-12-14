"""设置页（规格 10c 第 5.5 节，第 6 段约定）：侧栏八节，主区各节一块。

容器只管侧栏、切节、离开前的未保存确认；各节在 `pages/settings_*.py`，都是 `SettingsPanel`。
读写库一律走服务，在工作线程里做；改库的先 plan 后 apply。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QMessageBox,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.pages.base import Page
from papernest.interfaces.gui.settings_data import SECTIONS
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.writing import SideItem, SideRows
from papernest.interfaces.gui.worker import run_in_thread

SECTION_PREF = "settings/section"


class SettingsPanel(QWidget):
    """各节的基类：首次显示时才读；工作线程、提示与错误经主窗口。"""

    def __init__(self, page: SettingsPage) -> None:
        super().__init__()
        self.page = page
        self.loaded = False

    @property
    def session(self) -> Any:
        return self.page.session

    # 子类覆盖
    def load(self) -> None:
        """（重新）读本节数据。"""

    def can_leave(self) -> bool:
        return True

    def on_shown(self) -> None:
        if not self.loaded and self.session is not None:
            self.loaded = True
            self.load()

    def on_session(self) -> None:
        self.loaded = False
        if self.isVisible():
            self.on_shown()

    # 外框：头部（标题、副标题、右侧按钮）+ 内容区（可滚动或不滚动）
    def build_frame(self, title: str, *, scroll: bool = True) -> QVBoxLayout:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(8)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.title_line = TextLine(
            title, theme.font(theme.FS_PAGE_TITLE, weight=QFont.Weight.Bold), theme.INK, height=30
        )
        self.sub_line = TextLine("", theme.font(12.5), theme.INK_3, height=18)
        titles.addWidget(self.title_line)
        titles.addWidget(self.sub_line)
        head.addLayout(titles, 1)
        self.head_buttons = QHBoxLayout()
        self.head_buttons.setSpacing(6)
        head.addLayout(self.head_buttons)
        outer.addLayout(head)
        if not scroll:
            body = QVBoxLayout()
            body.setSpacing(12)
            outer.addLayout(body, 1)
            return body
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setStyleSheet("QScrollArea { background: transparent; }")
        inner = QWidget()
        inner.setObjectName("settings-inner")
        inner.setStyleSheet("#settings-inner { background: transparent; }")
        body = QVBoxLayout(inner)
        body.setContentsMargins(0, 0, 8, 0)
        body.setSpacing(14)
        area.setWidget(inner)
        outer.addWidget(area, 1)
        self.scroll_area = area
        return body

    def add_head_button(self, button: QWidget) -> None:
        self.head_buttons.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)

    # 工具
    def run(
        self,
        fn: Callable[[], Any],
        done: Callable[[Any], None],
        fail: Callable[[BaseException], None] | None = None,
    ) -> None:
        run_in_thread(fn, done, fail or self.report_error)

    def report_error(self, e: BaseException) -> None:
        show = getattr(self.window(), "show_error", None)
        if callable(show):
            show(e)

    def notify(self, text: str) -> None:
        show = getattr(self.window(), "show_notice", None)
        if callable(show):
            show(text)

    def ask_discard(self) -> bool:
        """有未保存修改时离开：放弃修改返回 True。测试里替换。"""
        box = QMessageBox(self.window())
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("有未保存的修改")
        box.setText("这一节有未保存的修改。保存要先看改动，请留下来点“保存”；也可以放弃修改。")
        discard = box.addButton("放弃修改", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() is discard

    def confirm(self, title: str, text: str, ok: str = "确定") -> bool:
        """一般确认框；测试里替换。"""
        box = QMessageBox(self.window())
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(title)
        box.setText(text)
        yes = box.addButton(ok, QMessageBox.ButtonRole.AcceptRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() is yes


class SettingsPage(Page):
    key = "settings"
    title = "设置"
    side_heading = "设置"
    switch_library = Signal(object, bool)  # (Path, force)
    library_changed = Signal()  # 维护改了库：文献页等重读

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings: QSettings | None = None
        self.title_line.setVisible(False)
        outer = self.layout()
        assert outer is not None
        outer.setContentsMargins(0, 0, 0, 0)
        from papernest.interfaces.gui.pages.settings_config import ConfigPanel
        from papernest.interfaces.gui.pages.settings_ext import ExtensionPanel
        from papernest.interfaces.gui.pages.settings_library import LibraryPanel
        from papernest.interfaces.gui.pages.settings_maint import MaintenancePanel, UsagePanel
        from papernest.interfaces.gui.pages.settings_texts import KeyPanel, ProfilePanel, VocabPanel
        from papernest.interfaces.gui.pages.settings_writing import WritingPrefsPanel

        self.panels: dict[str, SettingsPanel] = {
            "library": LibraryPanel(self),
            "key": KeyPanel(self),
            "profile": ProfilePanel(self),
            "vocab": VocabPanel(self),
            "config": ConfigPanel(self),
            "writing": WritingPrefsPanel(self),
            "extension": ExtensionPanel(self),
            "maintenance": MaintenancePanel(self),
            "usage": UsagePanel(self),
        }
        self.stack = QStackedWidget()
        for p in self.panels.values():
            self.stack.addWidget(p)
        self.body_layout.addWidget(self.stack, 1)
        self.section = ""
        self.set_section("library")

    def panel(self, key: str) -> Any:
        return self.panels[key]

    def build_side(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 12, 0, 6)
        lay.setSpacing(6)
        lay.addWidget(
            TextLine("设置", theme.font(12, weight=QFont.Weight.DemiBold), theme.INK_3, height=22)
        )
        self.sections = SideRows()
        self.sections.set_items([SideItem(k, label, icon) for k, label, icon in SECTIONS])
        self.sections.clicked.connect(self.request_section)
        lay.addWidget(self.sections)
        lay.addStretch(1)
        return w

    def request_section(self, key: str) -> None:
        if key == self.section:
            return
        cur = self.panels.get(self.section)
        if cur is not None and not cur.can_leave():
            return
        self.set_section(key)

    def set_section(self, key: str) -> None:
        self.section = key
        self.sections.set_active(key)
        panel = self.panels[key]
        self.stack.setCurrentWidget(panel)
        if self.settings is not None:
            self.settings.setValue(SECTION_PREF, key)
        if self.isVisible():
            panel.on_shown()

    def set_settings(self, settings: QSettings | None) -> None:
        self.settings = settings
        if settings is not None:
            key = str(settings.value(SECTION_PREF, "library"))
            if key in self.panels:
                self.set_section(key)

    def set_session(self, session: Any) -> None:
        super().set_session(session)
        for p in self.panels.values():
            p.on_session()

    def showEvent(self, e: Any) -> None:  # noqa: N802
        super().showEvent(e)
        if self.session is not None:
            self.panels[self.section].on_shown()

    def can_leave(self) -> bool:
        return all(p.can_leave() for p in self.panels.values())

    def request_switch(self, path: Path, force: bool = False) -> None:
        self.switch_library.emit(path, force)
