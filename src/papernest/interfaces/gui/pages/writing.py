"""写作页（规格 10c 第 5.4 节，第 5 段约定）：Word / 引文献 / 综述 三块。

容器只管侧栏分类、三块切换与共用的东西（Word 单线程池、提示条、离开前的未保存确认）；
各块的内容在 `writing_word.py`、`writing_cite.py`、`writing_topics.py`。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QSettings, QThreadPool, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.pages.base import Page
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.writing import SideItem, SideRows
from papernest.interfaces.gui.worker import run_in_thread, serial_pool

SECTIONS = (("word", "Word", "word"), ("cite", "引文献", "cite"), ("topic", "综述", "topic"))
STYLE_PREF = "writing/style"  # 写作页所选样式；文献页"复制引用"读它（第 3 段待决 1）
SECTION_PREF = "writing/section"


class WritingPanel(QWidget):
    """三块的共同基类：拿会话、设置，在工作线程里调服务，经主窗口显示提示与错误。"""

    def __init__(self, page: WritingPage) -> None:
        super().__init__()
        self.page = page

    @property
    def session(self) -> Any:
        return self.page.session

    @property
    def settings(self) -> QSettings | None:
        return self.page.settings

    @property
    def word_pool(self) -> QThreadPool:
        return self.page.word_pool

    # 子类覆盖
    def on_session(self) -> None:
        """会话换了（或第一次拿到）。"""

    def on_shown(self) -> None:
        """切到本块或本页显示时。"""

    def on_hidden(self) -> None:
        """切走时。"""

    def on_window_activated(self) -> None:
        """主窗口重新获得焦点。"""

    def on_jobs_idle(self) -> None:
        """任务从有到无。"""

    def can_leave(self) -> bool:
        """切走前（有未保存修改时问用户）；返回 False 就留下。"""
        return True

    def side_widget(self) -> QWidget | None:
        """侧栏分类下面本块自己的一段（最近 / 主题）；没有就 None。"""
        return None

    # 工具
    def run(
        self,
        fn: Callable[[], Any],
        done: Callable[[Any], None],
        fail: Callable[[BaseException], None] | None = None,
        *,
        word: bool = False,
    ) -> None:
        """在工作线程里做；word=True 时排进 Word 单线程（COM 调用只走它）。"""
        run_in_thread(fn, done, fail or self.report_error, pool=self.word_pool if word else None)

    def report_error(self, e: BaseException) -> None:
        show = getattr(self.window(), "show_error", None)
        if callable(show):
            show(e)

    def notify(self, text: str) -> None:
        show = getattr(self.window(), "show_notice", None)
        if callable(show):
            show(text)

    def open_paper(self, citekey: str) -> None:
        self.page.open_paper.emit(citekey)


class WritingPage(Page):
    key = "writing"
    title = "写作"
    side_heading = "写作"
    open_paper = Signal(str)  # 在文献页打开那篇

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings: QSettings | None = None
        self.word_pool = serial_pool(self)
        self.title_line.setVisible(False)
        outer = self.layout()
        assert outer is not None
        outer.setContentsMargins(0, 0, 0, 0)
        # 放在这里 import：三块都要从本模块取 WritingPanel
        from papernest.interfaces.gui.pages.writing_cite import CitePanel
        from papernest.interfaces.gui.pages.writing_topics import TopicsPanel
        from papernest.interfaces.gui.pages.writing_word import WordPanel

        self.word = WordPanel(self)
        self.cite = CitePanel(self)
        self.topics = TopicsPanel(self)
        self.panels: dict[str, WritingPanel] = {
            "word": self.word,
            "cite": self.cite,
            "topic": self.topics,
        }
        self.stack = QStackedWidget()
        for p in self.panels.values():
            self.stack.addWidget(p)
            extra = p.side_widget()
            if extra is not None:
                self.side_extra.addWidget(extra)
            else:
                self.side_extra.addWidget(QWidget())
        self.body_layout.addWidget(self.stack, 1)
        self.section = ""
        self.set_section("word")

    # ---- 侧栏 ----

    def build_side(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 12, 0, 6)
        lay.setSpacing(6)
        lay.addWidget(
            TextLine("写作", theme.font(12, weight=QFont.Weight.DemiBold), theme.INK_3, height=22)
        )
        self.sections = SideRows()
        self.sections.set_items([SideItem(k, label, icon) for k, label, icon in SECTIONS])
        self.sections.clicked.connect(self.request_section)
        lay.addWidget(self.sections)
        self.side_extra = QStackedWidget()
        lay.addWidget(self.side_extra, 1)
        return w

    def request_section(self, key: str) -> None:
        if key == self.section:
            return
        cur = self.panels.get(self.section)
        if cur is not None and not cur.can_leave():
            return
        self.set_section(key)

    def set_section(self, key: str) -> None:
        old = self.panels.get(self.section)
        if old is not None and self.section != key:
            old.on_hidden()
        self.section = key
        self.sections.set_active(key)
        panel = self.panels[key]
        self.stack.setCurrentWidget(panel)
        self.side_extra.setCurrentIndex(list(self.panels).index(key))
        if self.settings is not None:
            self.settings.setValue(SECTION_PREF, key)
        if self.isVisible():
            panel.on_shown()

    def current_panel(self) -> WritingPanel:
        return self.panels[self.section]

    # ---- 会话与设置 ----

    def set_settings(self, settings: QSettings | None) -> None:
        self.settings = settings
        if settings is not None:
            key = str(settings.value(SECTION_PREF, "word"))
            if key in self.panels:
                self.set_section(key)

    def set_session(self, session: Any) -> None:
        super().set_session(session)
        for p in self.panels.values():
            p.on_session()

    def showEvent(self, e: Any) -> None:  # noqa: N802
        super().showEvent(e)
        if self.session is not None:
            self.current_panel().on_shown()

    def hideEvent(self, e: Any) -> None:  # noqa: N802
        super().hideEvent(e)
        self.current_panel().on_hidden()

    # ---- 主窗口的钩子 ----

    def can_leave(self) -> bool:
        return all(p.can_leave() for p in self.panels.values())

    def window_activated(self) -> None:
        if self.isVisible():
            self.current_panel().on_window_activated()

    def after_jobs(self) -> None:
        for p in self.panels.values():
            p.on_jobs_idle()
