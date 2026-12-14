"""主窗口：左侧栏 + 四页（QStackedWidget），Ctrl+1..4 切换。"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QSettings, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QMessageBox, QStackedWidget, QVBoxLayout

from papernest.core.errors import PaperNestError
from papernest.interfaces.gui import hotkey, theme
from papernest.interfaces.gui.dialogs.help import HelpWindow
from papernest.interfaces.gui.dialogs.jobs_dialog import JobsDialog
from papernest.interfaces.gui.dialogs.selcite import SelCiteController
from papernest.interfaces.gui.help_data import QUICKSTART, chapter_for_page
from papernest.interfaces.gui.jobs_bridge import JobsBridge, JobsSnapshot
from papernest.interfaces.gui.pages.base import Page
from papernest.interfaces.gui.pages.inbox import InboxPage
from papernest.interfaces.gui.pages.library import LibraryPage
from papernest.interfaces.gui.pages.settings import SettingsPage
from papernest.interfaces.gui.pages.writing import WritingPage
from papernest.interfaces.gui.session import GuiSession
from papernest.interfaces.gui.text import APP_NAME, PAGES
from papernest.interfaces.gui.widgets.common import (
    CornerMask,
    DottedBackground,
    MessageBar,
    RoundedCard,
)
from papernest.interfaces.gui.widgets.icons import app_icon
from papernest.interfaces.gui.widgets.sidebar import Sidebar
from papernest.interfaces.gui.worker import run_in_thread
from papernest.services import inbox_feed, jobs

DEFAULT_SIZE = (1240, 800)
MIN_SIZE = (1024, 680)
INBOX_REFRESH_MS = 30_000


class MainWindow(DottedBackground):
    # 新库已打开（工作线程里建好的 GuiSession）：由 Launcher 用它重建主窗口
    library_switched = Signal(object)

    def __init__(self, session: GuiSession, settings: QSettings | None = None) -> None:
        super().__init__()
        self.session: GuiSession | None = session
        self.settings = settings
        self.setWindowIcon(app_icon())
        self.setMinimumSize(*MIN_SIZE)
        self.resize(*DEFAULT_SIZE)

        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)
        self.sidebar = Sidebar()
        root.addWidget(self.sidebar)

        self.board = RoundedCard(radius=theme.R_BIG)
        board_lay = QVBoxLayout(self.board)
        board_lay.setContentsMargins(1, 1, 1, 1)
        board_lay.setSpacing(0)
        self.message_bar = MessageBar()
        board_lay.addWidget(self.message_bar)
        self.stack = QStackedWidget()
        board_lay.addWidget(self.stack, 1)
        root.addWidget(self.board, 1)

        self.pages: dict[str, Page] = {}
        for page in (LibraryPage(), InboxPage(), WritingPage(), SettingsPage()):
            self.pages[page.key] = page
            self.stack.addWidget(page)
            self.sidebar.add_category(page.side_widget())
            page.set_settings(settings)
        self.corners = CornerMask(self.board, radius=theme.R_BIG)
        library = self.pages["library"]
        assert isinstance(library, LibraryPage)
        library.navigate.connect(self.navigate_to)
        inbox = self.pages["inbox"]
        assert isinstance(inbox, InboxPage)
        inbox.navigate.connect(self.navigate_to)
        library.open_review.connect(self.open_review_in_inbox)
        library.library_count.connect(
            lambda n: self.sidebar.brand.set_library(session.library_name, n)
        )
        inbox = self.pages["inbox"]
        assert isinstance(inbox, InboxPage)
        inbox.counts_changed.connect(self._on_inbox_counts)
        inbox.open_in_library.connect(self.open_paper)
        writing = self.pages["writing"]
        assert isinstance(writing, WritingPage)
        writing.open_paper.connect(self.open_paper)
        settings_page = self.pages["settings"]
        assert isinstance(settings_page, SettingsPage)
        settings_page.switch_library.connect(self.switch_library)
        settings_page.library_changed.connect(self.after_jobs)
        self.switching = False
        # 全局快捷键（10g）：单例跨窗口重建保持注册，窗口只接/断自己的槽
        self.selcite = SelCiteController(self)
        self._hotkey = hotkey.shared()
        self._hotkey.triggered.connect(self.selcite.trigger)
        self.hotkey_status = self._hotkey.set_key(hotkey.configured_hotkey(settings))

        self.sidebar.page_requested.connect(self.show_page)
        for i, (key, _label) in enumerate(PAGES):
            sc = QShortcut(QKeySequence(f"Ctrl+{i + 1}"), self)
            sc.activated.connect(lambda k=key: self.show_page(k))

        self.bridge = JobsBridge(lambda: self.session.ctx if self.session else None, self)
        self.bridge.updated.connect(self._on_jobs)
        self.sidebar.job_card.clicked.connect(self.open_jobs_dialog)
        self._help: HelpWindow | None = None
        self.sidebar.help_link.clicked.connect(self.open_help)
        QShortcut(QKeySequence(Qt.Key.Key_F1), self).activated.connect(self.open_help)
        self._jobs_dialog: JobsDialog | None = None
        self._had_active = False

        self._inbox_timer = QTimer(self)
        self._inbox_timer.timeout.connect(self.refresh_inbox_counts)
        self._inbox_timer.start(INBOX_REFRESH_MS)

        self.sidebar.brand.set_library(session.library_name, session.paper_count)
        for page in self.pages.values():
            page.set_session(session)
        self.show_page(PAGES[0][0])
        self._restore_geometry()
        self.bridge.start()
        self.refresh_inbox_counts()

    # ---- 页面 ----

    def current_page(self) -> str:
        w = self.stack.currentWidget()
        return w.key if isinstance(w, Page) else ""

    def show_page(self, key: str) -> None:
        page = self.pages[key]
        cur = self.stack.currentWidget()
        if isinstance(cur, Page) and cur is not page and not cur.can_leave():
            return  # 有未保存修改、用户选了"取消"
        self.stack.setCurrentWidget(page)
        self.sidebar.set_current(key, page.side_widget())
        self.setWindowTitle(f"{APP_NAME} — {page.title}")

    def navigate_to(self, target: str) -> None:
        """`页` 或 `settings/节[/词表]`：如文献页"管理"→ 设置 → 词表 → 标签。"""
        page, _, rest = target.partition("/")
        self.show_page(page)
        if page != "settings" or not rest or self.current_page() != "settings":
            return
        section, _, sub = rest.partition("/")
        settings_page = self.pages["settings"]
        assert isinstance(settings_page, SettingsPage)
        settings_page.request_section(section)
        panel = settings_page.panels.get(section)
        request_vocab = getattr(panel, "request_vocab", None)
        if sub and settings_page.section == section and callable(request_vocab):
            request_vocab(sub)

    # ---- 全局快捷键与选中文字引文献（10g） ----

    def word_pool(self) -> QThreadPool:
        """Word 的 COM 调用只走写作页那个单线程池。"""
        writing = self.pages["writing"]
        assert isinstance(writing, WritingPage)
        return writing.word_pool

    def apply_hotkey(self, text: str) -> hotkey.HotkeyStatus:
        """设置页改键位：注册新的、存进 `gui.ini`（空 = 关）。写不进的键位（被占用）也保存，
        用户看到红字后可改；解析不了的不保存。"""
        status = self._hotkey.set_key(text)
        self.hotkey_status = status
        if self.settings is not None and status.state != "invalid":
            hotkey.save_shortcut(self.settings, status.text)
        return status

    def open_selcite_job(self, job_id: str) -> None:
        """小窗"在写作页打开"：切到写作页引文献卡，展开那条结果，并把主窗口带到前面。"""
        writing = self.pages["writing"]
        assert isinstance(writing, WritingPage)
        self.show_page("writing")
        writing.set_section("cite")
        writing.cite.open_job(job_id)
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    # ---- 使用说明 ----

    def open_help(self, chapter: str | None = None) -> HelpWindow:
        """打开（或带到前面）使用说明，停在当前页对应的一章。"""
        if self._help is None:
            self._help = HelpWindow(self)
            self._help.setAttribute(
                Qt.WidgetAttribute.WA_DontShowOnScreen,
                self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen),
            )
        self._help.open_chapter(chapter or chapter_for_page(self.current_page()))
        self._help.show()
        self._help.raise_()
        self._help.activateWindow()
        return self._help

    def maybe_first_help(self) -> bool:
        """第一次启动时自动打开"快速上手"；记在 QSettings `help/seen`。"""
        if self.settings is None or self.settings.value("help/seen", False, type=bool):
            return False
        self.settings.setValue("help/seen", True)
        self.open_help(QUICKSTART)
        return True

    # ---- 任务与收件计数 ----

    def _on_jobs(self, snap: object) -> None:
        assert isinstance(snap, JobsSnapshot)
        self.sidebar.job_card.set_jobs(snap.active)
        inbox = self.pages["inbox"]
        assert isinstance(inbox, InboxPage)
        inbox.on_jobs(snap.active)
        if self._had_active and not snap.active:
            self.after_jobs()
        self._had_active = bool(snap.active)

    def after_jobs(self) -> None:
        """任务从有到无（入库、重新生成、查新…刚结束）：各页重读（第 3 段待决 3 的裁决）。"""
        self.refresh_inbox_counts()
        library = self.pages["library"]
        assert isinstance(library, LibraryPage)
        library.refresh_after_jobs()
        inbox = self.pages["inbox"]
        assert isinstance(inbox, InboxPage)
        inbox.reload()
        writing = self.pages["writing"]
        assert isinstance(writing, WritingPage)
        writing.after_jobs()

    def open_paper(self, citekey: str) -> None:
        """收件里点了 [[citekey]] 或"相关文献"：切到文献页打开那篇。"""
        self.show_page("library")
        library = self.pages["library"]
        assert isinstance(library, LibraryPage)
        library.locate(citekey)

    def _on_inbox_counts(self, counts: object) -> None:
        assert isinstance(counts, inbox_feed.InboxCounts)
        self.sidebar.nav["inbox"].set_dot(counts.total > 0)

    def _open_from_jobs(self, citekey: str) -> None:
        self.open_paper(citekey)
        if self._jobs_dialog is not None:
            self._jobs_dialog.hide()

    def open_review_in_inbox(self, review_id: str) -> None:
        """文献页"按全文重写笔记"：切到收件页并选中那条 fulltext_rewrite 审核。"""
        self.show_page("inbox")
        inbox = self.pages["inbox"]
        assert isinstance(inbox, InboxPage)
        inbox.select_review(review_id)

    def open_jobs_dialog(self) -> None:
        if self.session is None:
            return
        if self._jobs_dialog is None:
            self._jobs_dialog = JobsDialog(self.session, self.bridge, self)
            self._jobs_dialog.open_paper.connect(self._open_from_jobs)
        self._jobs_dialog.show()
        self._jobs_dialog.raise_()
        self._jobs_dialog.activateWindow()

    def refresh_inbox_counts(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx

        def done(counts: object) -> None:
            assert isinstance(counts, inbox_feed.InboxCounts)
            self.sidebar.nav["inbox"].set_dot(counts.total > 0)

        run_in_thread(lambda: inbox_feed.inbox_counts(ctx), done, self.show_error)

    # ---- 切换文献库（第 6 段约定） ----

    def switch_library(self, path: object, force: bool = False) -> None:
        """先问各页能否离开、有任务时问；新库在工作线程里打开，成功后发 library_switched。"""
        assert isinstance(path, Path)
        old = self.session
        if old is None or self.switching:
            return
        if os.path.normcase(str(path.resolve())) == os.path.normcase(str(old.path.resolve())):
            self.show_notice("已经是当前库")
            return
        if not all(p.can_leave() for p in self.pages.values()):
            return
        self.switching = True
        adapters = old.adapters

        def work() -> tuple[str, object]:
            if not force:
                active = jobs.active_jobs(old.ctx)
                if active:
                    return "busy", len(active)
            return "ok", GuiSession.open(path, adapters=adapters)

        def done(r: object) -> None:
            self.switching = False
            assert isinstance(r, tuple)
            status, value = r
            if status == "busy":
                assert isinstance(value, int)
                if self.ask_force_switch(value):
                    self.switch_library(path, True)
                return
            self.library_switched.emit(value)

        def fail(e: BaseException) -> None:
            self.switching = False
            self.show_error(e)

        run_in_thread(work, done, fail)

    def ask_force_switch(self, n: int) -> bool:
        """有任务在运行：强制切换会中断它们。测试里替换。"""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("有任务在运行")
        box.setText(f"有 {n} 个任务在运行，强制切换会中断它们（下次打开这个库时可续跑）。")
        force = box.addButton("强制切换", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() is force

    # ---- 错误 ----

    def show_notice(self, text: str) -> None:
        """一般提示（不是错误）：浅蓝提示条。"""
        self.message_bar.show_message(text, info=True)

    def show_error(self, e: BaseException) -> None:
        if isinstance(e, PaperNestError):
            self.message_bar.show_message(e.message)
        else:
            from papernest.interfaces.gui.app import report_unexpected

            report_unexpected(e, self)

    # ---- 窗口状态 ----

    def _restore_geometry(self) -> None:
        if self.settings is None:
            return
        geo = self.settings.value("main/geometry")
        if isinstance(geo, QByteArray):
            self.restoreGeometry(geo)

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            writing = self.pages.get("writing")
            if isinstance(writing, WritingPage):
                writing.window_activated()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if not all(p.can_leave() for p in self.pages.values()):
            event.ignore()
            return
        if self.settings is not None:
            self.settings.setValue("main/geometry", self.saveGeometry())
        self.bridge.stop()
        self._inbox_timer.stop()
        self.selcite.close()
        with contextlib.suppress(RuntimeError, TypeError):
            self._hotkey.triggered.disconnect(self.selcite.trigger)
        super().closeEvent(event)
