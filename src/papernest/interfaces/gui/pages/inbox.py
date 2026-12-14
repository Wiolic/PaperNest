"""收件页 A（规格 10c 第 5.3 节，第 4 段约定）：一个收件箱。

左：添加文献条、计数行、收件列表（五种 kind 混排，按时间倒序）；右：按 kind 的详情。
侧栏：全部 / 新入库 / 待审核 / 查新 / 待下载 / 入库失败（带计数），"查新"的"⋯"菜单。

读库与所有写操作都在工作线程里做，写操作先 plan 再 apply（预览对话框确认后才执行）；
长任务（入库、网页入库、查新、协助下载、开放获取下载）交给会话的 JobRunner。
新入库的详情与编辑复用文献页的那一套（`PaperDetailPage`）。
"""

from __future__ import annotations

import re
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QMenu,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from papernest.core.errors import PaperNestError
from papernest.core.state import DiscoveryHit, JobRecord
from papernest.interfaces.gui import meta_data, theme
from papernest.interfaces.gui.dialogs.discover import DiscoverDialog, RunsDialog
from papernest.interfaces.gui.dialogs.meta_import import DoiAddChoice, MetaImportDialog
from papernest.interfaces.gui.dialogs.tags import PlanDialog, menu_stylesheet
from papernest.interfaces.gui.inbox_data import (
    DIRECT_DECISIONS,
    KIND_LABEL,
    ErrorView,
    InboxRow,
    InboxSnapshot,
    ReviewView,
    WantView,
    hit_url,
    hits_by_run,
    load_error,
    load_hit,
    load_inbox,
    load_new,
    load_review,
    load_want,
    next_same_kind,
)
from papernest.interfaces.gui.library_data import DetailData, TagInfo, doi_in
from papernest.interfaces.gui.pages.paper_actions import PaperDetailPage
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.detail import CornerTools, DetailPanel
from papernest.interfaces.gui.widgets.inbox_batch import BatchPanel
from papernest.interfaces.gui.widgets.inbox_detail import (
    ErrorPanel,
    HitPanel,
    KindPanel,
    OkBar,
    ReviewPanel,
    WantPanel,
)
from papernest.interfaces.gui.widgets.inbox_list import (
    AddBar,
    CategoryRows,
    InboxListView,
    KindBadge,
)
from papernest.interfaces.gui.widgets.paper_list import EmptyState, SkeletonRows
from papernest.interfaces.gui.widgets.slide_detail import DetailSlider, SlideKeys, Splitter
from papernest.interfaces.gui.worker import run_in_thread
from papernest.services import (
    acquire,
    acquire_wanted,
    discovery,
    discovery_export,
    inbox_errors,
    ingest_meta,
    review,
    triage,
)
from papernest.services.acquire import AcquireParams, AcquirePlan
from papernest.services.acquire_assist import AssistParams, AssistPlan, plan_assist
from papernest.services.discovery import DiscoverParams
from papernest.services.ingest_plan import IngestParams, IngestPlan, plan_ingest
from papernest.services.ingest_web import UrlIngestPlan, apply_ingest_urls, plan_ingest_urls
from papernest.services.maintenance import DeleteResult
from papernest.services.review_preview import preview_resolve

LIST_W = 420  # 详情打开时列表栏的最小宽度
MULTI_HINT = "Ctrl/Shift 点选可多选 · Esc 取消"
# 详情的固定状态与两份宽度：收件页自己一套，不与文献页共用
SLIDE_KEYS = SlideKeys("inbox/pinned", "inbox/detail_w_pinned", "inbox/detail_w_popup")
FILE_FILTER = "文献 (*.pdf *.docx *.doc *.html *.htm *.md *.txt);;所有文件 (*)"
URL_ROUTE = {
    "pdf": "PDF，入库",
    "webpage": "网页，入库",
    "paper_landing": "论文落地页，加入待下载",
    "too_short": "正文太短，不入库",
    "failed": "抓取失败",
    "invalid": "网址无效",
    "duplicate": "已在库里",
}
_URL = re.compile(r"^https?://\S+$", re.I)
JOB_TEXT = "进度见左下角任务卡"


def split_paste(text: str) -> tuple[list[str], list[str]]:
    """粘贴的文字 → (DOI 列表, 网址列表)。doi.org 链接算 DOI；去重、保序。"""
    dois: list[str] = []
    urls: list[str] = []
    for tok in text.split():
        tok = tok.strip().strip("<>\"'，。；;,")
        if not tok:
            continue
        doi = doi_in(tok)
        if doi:
            if doi not in dois:
                dois.append(doi)
        elif _URL.match(tok) and tok not in urls:
            urls.append(tok)
    return dois, urls


class InboxPage(PaperDetailPage):
    key = "inbox"
    title = "收件"
    side_heading = "收件"
    counts_changed = Signal(object)  # InboxCounts
    navigate = Signal(str)  # 如暂停横幅的"打开设置"：settings/extension
    open_in_library = Signal(str)  # citekey

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings: QSettings | None = None
        self.snapshot: InboxSnapshot | None = None
        self.category = "all"
        self.current: tuple[str, str] | None = None
        self._pending_select: tuple[str, str] | None = None
        self._finished_kind: str | None = None  # 刚处理完、这一类没有下一条了
        self.loading = False
        self.error: str | None = None
        self.busy = False
        self.doi_choice: DoiAddChoice | None = None
        self._gen = 0
        self._detail_gen = 0
        self.assist_live: dict[str, Any] | None = None
        self.assist_job: str | None = None
        self.review_view: ReviewView | None = None
        self.hit: DiscoveryHit | None = None
        self.want_view: WantView | None = None
        self.error_view: ErrorView | None = None
        # 详情同文献页（10e 验收改）：默认关、列表全宽；点一条从右侧滑出，可固定
        self.detail_open = False
        self._size_pending = False  # 启动时已固定：第一次显示后再按记住的宽度摆
        self._open_on_load = False  # select_review：读完列表后打开详情

        self.title_line.setVisible(False)
        outer = self.layout()
        assert outer is not None
        outer.setContentsMargins(0, 0, 0, 0)
        self.splitter = Splitter()
        self.body_layout.addWidget(self.splitter)

        # ---- 左：添加条 + 计数 + 列表 ----
        self.list_col = QWidget()
        lc = QVBoxLayout(self.list_col)
        lc.setContentsMargins(14, 18, 14, 0)
        lc.setSpacing(10)
        self.add_bar = AddBar()
        lc.addWidget(self.add_bar)
        cnt = QHBoxLayout()
        cnt.setContentsMargins(2, 0, 2, 0)
        self.count_line = TextLine("", theme.font(12), theme.INK_2, height=18)
        cnt.addWidget(self.count_line, 1)
        self.multi_hint = TextLine(
            MULTI_HINT,
            theme.font(12),
            theme.INK_3,
            height=18,
            align=Qt.AlignmentFlag.AlignRight,
        )
        cnt.addWidget(self.multi_hint)
        lc.addLayout(cnt)
        self.list_stack = QStackedWidget()
        self.list = InboxListView()
        self.skeleton = SkeletonRows()
        self.empty = EmptyState()
        for w in (self.list, self.skeleton, self.empty):
            self.list_stack.addWidget(w)
        lc.addWidget(self.list_stack, 1)
        self.splitter.addWidget(self.list_col)

        # ---- 右：详情（整块一组"固定"与 ×，不论当前是哪种面板）----
        self.detail_host = QWidget()
        host = QVBoxLayout(self.detail_host)
        host.setContentsMargins(0, 0, 0, 0)
        host.setSpacing(0)
        self.detail_stack = QStackedWidget()
        host.addWidget(self.detail_stack)
        self.placeholder = EmptyState()
        self.placeholder.set_text("从左边选一条")
        self.new_view = QWidget()
        nv = QVBoxLayout(self.new_view)
        nv.setContentsMargins(0, 0, 0, 0)
        nv.setSpacing(0)
        self.detail = DetailPanel(tools=False)
        self.detail.lead = lambda: [KindBadge.for_kind("new")]
        nv.addWidget(self.detail, 1)
        self.new_ok = OkBar()
        self.new_ok.set_buttons(
            [
                ("approve", "通过", "Enter", "go"),
                ("later", "稍后", "S", "normal"),
                ("delete", "删掉", "", "normal"),
            ]
        )
        for k, b in self.new_ok.buttons.items():
            b.clicked.connect(lambda k=k: self.act(k))
        nv.addWidget(self.new_ok)
        self.review_panel = ReviewPanel()
        self.hit_panel = HitPanel()
        self.want_panel = WantPanel()
        self.error_panel = ErrorPanel()
        self.batch_panel = BatchPanel()
        self.batch_panel.action.connect(self.batch_act)
        self.batch_panel.clear_requested.connect(self.clear_batch)
        self.batch_rows: list[InboxRow] = []
        self.panels: dict[str, KindPanel] = {
            "review": self.review_panel,
            "hit": self.hit_panel,
            "want": self.want_panel,
            "error": self.error_panel,
        }
        for w in (self.placeholder, self.new_view, *self.panels.values(), self.batch_panel):
            self.detail_stack.addWidget(w)
        for p in self.panels.values():
            p.action.connect(self.act)
        self.want_panel.assist.stop_requested.connect(self.stop_assist)
        self.want_panel.assist.open_settings.connect(
            lambda: self.navigate.emit("settings/extension")
        )
        self.corner = CornerTools(self.detail_host)  # 建在面板之后，盖在上面
        self.corner.close_requested.connect(self.close_detail)
        self.corner.pin_toggled.connect(self._pin_toggled)
        self.splitter.addWidget(self.detail_host)
        self.slider = DetailSlider(
            self.splitter,
            self.detail_host,
            SLIDE_KEYS,
            is_pinned=self.corner.is_pinned,
            is_open=lambda: self.detail_open,
            min_list=LIST_W,
        )
        self.connect_detail()

        # ---- 信号与快捷键 ----
        self.list.current_row_changed.connect(self._row_changed)
        self.list.selection_changed.connect(self._selection_changed)
        self.add_bar.files_dropped.connect(self.dropped_files)
        self.add_bar.text_dropped.connect(self.add_text)
        self.add_bar.choose_clicked.connect(self.choose_and_add)
        self.add_bar.refs_clicked.connect(self.choose_and_import_refs)
        # 作用于当前条的快捷键：详情关着时只打开详情，不替没看到的人做决定
        self._shortcut(Qt.Key.Key_Return, lambda: self.key_act("enter"))
        self._shortcut(Qt.Key.Key_Enter, lambda: self.key_act("enter"))
        self._shortcut(Qt.Key.Key_S, lambda: self.key_act("later"))
        self._shortcut(Qt.Key.Key_T, lambda: self.key_act("tag"))
        self._shortcut(QKeySequence.StandardKey.Paste, self.paste)
        # Esc：在编辑研究笔记时先放弃编辑；多选时取消多选；否则收起详情（未固定时）
        self._shortcut(Qt.Key.Key_Escape, self._on_escape)
        self.list.escape_pressed.connect(self.clear_batch)
        self.list.clicked.connect(lambda _i: self._list_clicked())
        self.batch_panel.escape_pressed.connect(self.clear_batch)
        for key, step in ((Qt.Key.Key_Up, -1), (Qt.Key.Key_Down, 1)):
            sc = QShortcut(QKeySequence(key), self.detail_stack)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(lambda s=step: self.step(s))
        self._show_state()

    def _shortcut(self, key: Any, fn: Callable[[], None]) -> QShortcut:
        sc = QShortcut(QKeySequence(key), self)
        sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        sc.activated.connect(fn)
        return sc

    # ---- 侧栏 ----

    def build_side(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 12, 0, 6)
        lay.setSpacing(6)
        lay.addWidget(
            TextLine("收件", theme.font(12, weight=QFont.Weight.DemiBold), theme.INK_3, height=22)
        )
        self.categories = CategoryRows()
        self.categories.category_clicked.connect(self.set_category)
        self.categories.menu_requested.connect(self._category_menu)
        lay.addWidget(self.categories)
        lay.addStretch(1)
        return w

    def _category_menu(self, _key: str, pos: QPoint) -> None:
        self.discover_menu().exec(pos)

    def discover_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.setStyleSheet(menu_stylesheet())
        menu.addAction("新查新…").triggered.connect(self.new_discover)
        menu.addAction("运行历史…").triggered.connect(self.show_runs)
        menu.addAction("导出最近一次（xlsx）…").triggered.connect(self.export_latest)
        menu.addAction("导出最近一次（RIS）…").triggered.connect(
            lambda: self.export_latest_refs("ris")
        )
        menu.addAction("导出最近一次（BibTeX）…").triggered.connect(
            lambda: self.export_latest_refs("bibtex")
        )
        return menu

    def set_category(self, key: str) -> None:
        self.category = key
        self.categories.set_active(key)
        self._apply_rows()

    # ---- 会话 ----

    def set_settings(self, settings: QSettings | None) -> None:
        self.settings = settings
        self.slider.settings = settings
        pinned = self.slider.stored_pinned()
        self.corner.set_pinned(pinned)
        if pinned and not self.detail_open:
            # 固定 = 常驻：一进来就开着（没有选中时显示"从左边选一条"）
            self.detail_open = True
            self.detail_host.setVisible(True)
            self._size_pending = True
            if self.isVisible():
                QTimer.singleShot(0, self._apply_pending_size)

    def set_session(self, session: Any) -> None:
        super().set_session(session)
        if session is not None:
            self.reload()

    def showEvent(self, e: Any) -> None:  # noqa: N802
        super().showEvent(e)
        if self._size_pending:
            QTimer.singleShot(0, self._apply_pending_size)
        if self.session is not None and not self.loading:
            self.reload()

    # ---- 读库 ----

    def reload(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        self._gen += 1
        gen = self._gen
        self.loading = True
        if self.snapshot is None:
            self._show_state()

        def done(snap: object) -> None:
            if gen != self._gen:
                return
            assert isinstance(snap, InboxSnapshot)
            self.loading = False
            self.error = None
            self.snapshot = snap
            self.list.inbox_model.styler = theme.tag_styler(
                {t.name: t.color for t in snap.tags if t.color}
            )
            self.categories.set_counts({"all": snap.counts.total, **snap.counts.by_kind})
            self.counts_changed.emit(snap.counts)
            self._apply_rows()

        def fail(e: BaseException) -> None:
            if gen != self._gen:
                return
            self.loading = False
            self.error = e.message if isinstance(e, PaperNestError) else str(e)
            self._show_state()
            self.report_error(e)

        run_in_thread(lambda: load_inbox(ctx), done, fail)

    def rows(self) -> list[InboxRow]:
        """当前分类下的行（列表里显示的）。"""
        if self.snapshot is None:
            return []
        return [r for r in self.snapshot.rows if self.category in ("all", r.kind)]

    def _apply_rows(self) -> None:
        rows = self.rows()
        want = self._pending_select or self.current
        self._pending_select = None
        self.list.blockSignals(True)
        self.list.inbox_model.set_rows(rows)
        found = self.list.select_ident(want)
        self.list.blockSignals(False)
        self._show_state()
        if not found and rows and self._finished_kind is None:
            # 没有要保持的选中（首次打开、换分类、原条目已不在）：选第一条，右边不空着
            self.list.blockSignals(True)
            found = self.list.select_ident(rows[0].ident)
            self.list.blockSignals(False)
        row = self.list.current_row()
        if found and row is not None and self._open_on_load:
            self.open_detail()  # 从别处跳来看某条审核；普通重读不自动打开关着的详情
        self._open_on_load = False
        if found and row is not None:
            self.show_row(row, keep_scroll=want == self.current)
        elif self._finished_kind is not None:
            self.current = None
            label = KIND_LABEL.get(self._finished_kind, "")
            self.placeholder.set_text(f"{label}都处理完了", "收件里的其他条目在左边列表")
            self.detail_stack.setCurrentWidget(self.placeholder)
        else:
            self.current = None
            self.placeholder.set_text("从左边选一条")
            self.detail_stack.setCurrentWidget(self.placeholder)
        self._finished_kind = None

    def _show_state(self) -> None:
        n = len(self.rows())
        self.count_line.set_text(f"{n} 项待处理" if self.snapshot is not None else "")
        if self.error is not None and self.snapshot is None:
            self.empty.set_text("读取失败", self.error, danger=True)
            self.list_stack.setCurrentWidget(self.empty)
        elif self.snapshot is None:
            self.list_stack.setCurrentWidget(self.skeleton)
        elif n == 0:
            if self.category == "all":
                self.empty.set_text("收件箱是空的", "把 PDF 拖到上面的添加条，或粘贴 DOI、网址")
            else:
                self.empty.set_text(f"没有{KIND_LABEL.get(self.category, '')}的条目")
            self.list_stack.setCurrentWidget(self.empty)
        else:
            self.list_stack.setCurrentWidget(self.list)

    # ---- 选中与详情 ----

    def _apply_pending_size(self) -> None:
        if self._size_pending and self.detail_open and self.splitter.width() > 0:
            self._size_pending = False
            self.slider.show_now()

    def open_detail(self) -> None:
        """详情从右侧滑出（已开着就不动）。"""
        if self.detail_open:
            return
        self.detail_open = True
        self._size_pending = False
        self.slider.slide_in()

    def close_detail(self) -> None:
        """× 与 Esc：收起详情，列表恢复全宽。"""
        if not self.detail_open:
            return
        self._leave_note()
        if self.picker is not None:
            self.picker.close()
        self.slider.slide_out(self.list.setFocus)  # 先存宽度（要求"开着"），再记成关
        self.detail_open = False

    def _pin_toggled(self, on: bool) -> None:
        self.slider.pin_changed(on)

    def _on_escape(self) -> None:
        if self.detail_open and self.detail.note.is_editing():
            self.detail.note.cancel_edit()
            return
        if self.batch_rows:
            self.clear_batch()
            return
        if self.detail_open and not self.corner.is_pinned():
            self.close_detail()

    def _list_clicked(self) -> None:
        # 点当前那条不会换行，current_row_changed 不发：在这里打开
        if self.list.current_row() is not None:
            self.open_detail()

    def key_act(self, key: str) -> None:
        """Enter / S / T：详情关着时只打开详情（有当前条或多选时），不执行。"""
        if not self.detail_open:
            if self.current_row() is not None or self.batch_rows:
                self.open_detail()
            return
        if key == "tag":
            self.open_tag_picker()
        else:
            self.act(key)

    def _row_changed(self, row: object) -> None:
        self.open_detail()  # 用户换了一条（点选或上下键）：滑出详情
        if len(self.list.selected_rows()) > 1:
            self._show_batch()
        elif isinstance(row, InboxRow):
            self.show_row(row)

    def _selection_changed(self) -> None:
        sel = self.list.selected_rows()
        if len(sel) > 1:
            self._show_batch()
        elif self.batch_rows:
            # 从多选回到一条：显示那一条
            self.batch_rows = []
            row = sel[0] if sel else self.list.current_row()
            if row is not None:
                self.current = None
                self.show_row(row)

    def _show_batch(self) -> None:
        self.open_detail()  # 多选时批量面板在详情里：关着就打开
        self._leave_note()
        # Ctrl+点选时 Qt 先改当前行（已发起读单条详情）再改选中集合；作废那次读取，
        # 否则它回来后会把批量面板换回单条面板，而单条按钮在多选时不响应（10e 验收发现）
        self._detail_gen += 1
        self.batch_rows = self.list.selected_rows()
        self.batch_panel.fill(self.batch_rows)
        self.batch_panel.set_busy(False)
        self.detail_stack.setCurrentWidget(self.batch_panel)

    def clear_batch(self) -> None:
        if not self.batch_rows:
            return
        row = self.list.current_row()
        self.list.clearSelection()
        if row is not None:
            self.list.select_ident(row.ident)

    def select(self, ident: tuple[str, str]) -> bool:
        return self.list.select_ident(ident)

    def step(self, delta: int) -> None:
        n = self.list.inbox_model.rowCount()
        if n == 0:
            return
        cur = self.list.currentIndex().row()
        row = max(0, min(n - 1, (cur if cur >= 0 else -1) + delta))
        self.list.setCurrentIndex(self.list.inbox_model.index(row, 0))

    def position_text(self, row: InboxRow, tail: str = "") -> str:
        same = [r for r in (self.snapshot.rows if self.snapshot else []) if r.kind == row.kind]
        i = next((k for k, r in enumerate(same) if r.ident == row.ident), 0) + 1
        text = f"{KIND_LABEL.get(row.kind, '')} {i} / {len(same)}"
        return f"{text} · {tail}" if tail else text

    def show_row(self, row: InboxRow, *, keep_scroll: bool = False) -> None:
        if self.session is None:
            return
        if row.ident != self.current:
            self._leave_note()
            if self.picker is not None:
                self.picker.close()
        same = row.ident == self.current
        self.current = row.ident
        ctx = self.session.ctx
        self._detail_gen += 1
        gen = self._detail_gen
        loaders: dict[str, Callable[[], Any]] = {
            "new": lambda: load_new(ctx, row.key),
            "review": lambda: load_review(ctx, row.key, row.when),
            "hit": lambda: load_hit(ctx, row.key),
            "want": lambda: load_want(ctx, row.key),
            "error": lambda: load_error(ctx, row.key),
        }
        if not same:
            self.placeholder.set_text("正在读取…")
            self.detail_stack.setCurrentWidget(self.placeholder)

        def done(data: object) -> None:
            if gen != self._detail_gen:
                return
            self._fill(row, data, keep_scroll=keep_scroll and same)

        def fail(e: BaseException) -> None:
            if gen != self._detail_gen:
                return
            text = e.message if isinstance(e, PaperNestError) else str(e)
            self.placeholder.set_text("读取失败", text, danger=True)
            self.detail_stack.setCurrentWidget(self.placeholder)

        run_in_thread(loaders[row.kind], done, fail)

    def _fill(self, row: InboxRow, data: object, *, keep_scroll: bool) -> None:
        self.busy = False
        if row.kind == "new":
            assert isinstance(data, DetailData)
            self.detail.set_tag_colors({t.name: t.color for t in self.tag_infos() if t.color})
            self.detail.set_data(data, keep_scroll=keep_scroll)
            self.new_ok.set_status(self.position_text(row, "通过后跳到下一篇"))
            self.new_ok.set_busy(False)
            self.detail_stack.setCurrentWidget(self.new_view)
            return
        pos = self.position_text(row)
        if row.kind == "review":
            assert isinstance(data, ReviewView)
            self.review_view = data
            self.review_panel.fill(data, pos)
        elif row.kind == "hit":
            assert isinstance(data, DiscoveryHit)
            self.hit = data
            self.hit_panel.fill(data, pos)
            self.hit_panel.ok.allow("open", hit_url(data) is not None)
        elif row.kind == "want":
            assert isinstance(data, WantView)
            self.want_view = data
            self.want_panel.fill(data, pos)
            self.want_panel.set_live(self.assist_live)
        elif row.kind == "error":
            assert isinstance(data, ErrorView)
            self.error_view = data
            self.error_panel.fill(data, pos)
        self.detail_stack.setCurrentWidget(self.panels[row.kind])

    def current_row(self) -> InboxRow | None:
        if self.current is None or self.snapshot is None:
            return None
        return next((r for r in self.snapshot.rows if r.ident == self.current), None)

    # ---- 共用详情的钩子（新入库） ----

    def detail_is_open(self) -> bool:
        return self.detail_open and self.current is not None and self.current[0] == "new"

    def tag_infos(self) -> list[TagInfo]:
        return self.snapshot.tags if self.snapshot is not None else []

    def tag_lookup(self) -> theme.TagStyleLookup:
        return self.list.inbox_model.styler

    def after_edits(self, citekey: str, tags_dirty: bool) -> None:
        self.reload()  # 列表行的标签、侧栏计数；详情由 _apply_rows 按原位重读

    def locate(self, citekey: str) -> None:
        self.open_in_library.emit(citekey)

    def after_trash(self, res: DeleteResult) -> None:
        self.done_and_next()

    # ---- 操作 ----

    def act(self, key: str) -> None:
        """操作条按钮（快捷键经 `key_act`）。Enter 是本类的主操作。"""
        row = self.current_row()
        if row is None or self.busy or self.batch_rows:
            return  # 多选时 Enter/S 不作用到某一条
        if key == "later":
            self.later()
            return
        if key == "enter":
            key = {
                "new": "approve",
                "review": self.review_panel.primary,
                "hit": "want",
                "want": "assist",
                "error": "retry",
            }[row.kind]
            panel_ok = self.new_ok if row.kind == "new" else self.panels[row.kind].ok
            b = panel_ok.buttons.get(key)
            if b is None or not b.isEnabled():
                return
        handler = getattr(self, f"_{row.kind}_{key}", None)
        if handler is not None:
            handler(row)

    def select_review(self, review_id: str) -> None:
        """选中某条审核（先切到"全部"，免得被分类过滤掉）。"""
        self.category = "all"
        self.categories.set_active("all")
        self._pending_select = ("review", review_id)
        self._open_on_load = True
        self.reload()

    def select_wanted(self, wanted_id: str) -> None:
        """选中某条待下载（切到"待下载"分类并打开详情，主按钮是"协助下载"）。"""
        self.category = "want"
        self.categories.set_active("want")
        self._pending_select = ("want", wanted_id)
        self._open_on_load = True
        self.reload()

    def later(self) -> None:
        row = self.current_row()
        if row is None or self.snapshot is None:
            return
        nxt = next_same_kind(self.rows(), row.ident)
        if nxt is not None and nxt.ident != row.ident:
            self.select(nxt.ident)

    def done_and_next(self, notice: str = "") -> None:
        """当前条处理完：跳到同类的下一条，重读列表。"""
        self.busy = False
        row = self.current_row()
        if row is not None:
            nxt = next_same_kind(self.rows(), row.ident)
            self._pending_select = nxt.ident if nxt is not None else None
            if nxt is None:
                self._finished_kind = row.kind
                self.current = None
        if notice:
            self.notify(notice)
        self.reload()

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        row = self.current_row()
        if row is None:
            return
        (self.new_ok if row.kind == "new" else self.panels[row.kind].ok).set_busy(busy)

    def _work(
        self,
        fn: Callable[[], Any],
        done: Callable[[Any], None],
        fail: Callable[[BaseException], None] | None = None,
    ) -> None:
        """写操作：标记忙（按钮灰），在工作线程里做；出错时提示并恢复。"""
        self._set_busy(True)

        def err(e: BaseException) -> None:
            self._set_busy(False)
            if fail is not None:
                fail(e)
            else:
                self.report_error(e)

        run_in_thread(fn, done, err)

    # 新入库

    def _new_approve(self, row: InboxRow) -> None:
        assert self.session is not None
        ctx = self.session.ctx
        if self.detail.note.is_editing():
            self._leave_note()
        self._work(lambda: triage.clear_triage(ctx, row.key), lambda _r: self.done_and_next())

    def _new_delete(self, row: InboxRow) -> None:
        self.trash(row.key)

    # 待审核

    def _review_submit(self, row: InboxRow) -> None:
        try:
            decision = self.review_panel.decision()
        except ValueError as e:
            self.review_panel.show_error(str(e))
            return
        self._review_decide(row, decision)

    # 题录核对与"按全文重写"：每个决定一个按钮（规格 10e 第 8 节）
    def _review_direct(self, row: InboxRow, key: str) -> None:
        self._review_decide(row, dict(DIRECT_DECISIONS[key]))

    def _review_ingest_found(self, row: InboxRow) -> None:
        self._review_direct(row, "ingest_found")

    def _review_ingest_candidate(self, row: InboxRow) -> None:
        self._review_direct(row, "ingest_candidate")

    def _review_ingest(self, row: InboxRow) -> None:
        self._review_direct(row, "ingest")

    def _review_skip(self, row: InboxRow) -> None:
        self._review_direct(row, "skip")

    def _review_rewrite(self, row: InboxRow) -> None:
        self._review_direct(row, "rewrite")

    def _review_keep(self, row: InboxRow) -> None:
        self._review_direct(row, "keep")

    def _review_decide(self, row: InboxRow, decision: dict[str, Any]) -> None:
        assert self.session is not None
        ctx = self.session.ctx
        runner = self.session.runner
        self.review_panel.show_error("")

        def work() -> review.ResolveResult:
            preview_resolve(ctx, row.key, decision)  # plan：校验决定与条目状态
            return review.resolve(ctx, row.key, decision, "user:gui", runner=runner)

        def done(res: object) -> None:
            assert isinstance(res, review.ResolveResult)
            if res.job_id:
                notes = ["已开始按全文重写笔记，进度见左下角任务卡"]
            else:
                notes = [f"已入库：{res.citekey}"] if res.citekey else ["已处理"]
            notes += res.warnings
            self.done_and_next("；".join(notes))

        def fail(e: BaseException) -> None:
            self.review_panel.show_error(e.message if isinstance(e, PaperNestError) else str(e))

        self._work(work, done, fail)

    # 查新

    def _hit_ids(self, row: InboxRow) -> tuple[str, str]:
        run_id, key = row.key.split("|", 1)
        return run_id, key

    def _hit_want(self, row: InboxRow) -> None:
        assert self.session is not None
        ctx = self.session.ctx
        run_id, key = self._hit_ids(row)

        def done(res: object) -> None:
            assert isinstance(res, acquire_wanted.WantedAddResult)
            if res.added:
                # 规格 10e 第 8 节（验收时用户确认）：加入后直接跳到待下载那条，给出"协助下载"
                self.busy = False
                self.notify("已加入待下载，可以协助下载了")
                self.select_wanted(res.added[0].id)
            else:
                why = "；".join(s.detail or s.reason for s in res.skipped) or "没有加入"
                self.done_and_next(f"没有加入待下载：{why}")

        self._work(lambda: acquire_wanted.wanted_from_hits(ctx, run_id, [key]), done)

    def _hit_dismiss(self, row: InboxRow) -> None:
        assert self.session is not None
        ctx = self.session.ctx
        run_id, key = self._hit_ids(row)
        self._work(
            lambda: acquire_wanted.dismiss_hits(ctx, run_id, [key]),
            lambda _r: self.done_and_next("已忽略"),
        )

    def _hit_open(self, _row: InboxRow) -> None:
        url = hit_url(self.hit) if self.hit is not None else None
        if url:
            self.open_url(url)

    def open_url(self, url: str) -> None:
        """按 DOI 拼的地址，不再确认（第 4 段约定）。测试里替换。"""
        webbrowser.open(url)

    # 待下载

    def _want_assist(self, row: InboxRow) -> None:
        self.start_assist([row.key])

    def _want_assist_all(self, _row: InboxRow) -> None:
        self.start_assist([])

    def start_assist(self, ids: list[str]) -> None:
        if self.session is None:
            return
        session = self.session
        ctx = session.ctx
        params = AssistParams(wanted_ids=ids)

        def planned(plan: object) -> None:
            self._set_busy(False)
            assert isinstance(plan, AssistPlan)
            if not plan.items:
                why = "；".join(plan.warnings + plan.skipped) or "没有可下载的条目"
                self.notify(f"不能协助下载：{why}")
                return
            ok, use_ext, use_login = self.confirm_assist(plan)
            if not ok:
                return
            payload = params.model_copy(
                update={"extension": use_ext, "autologin": use_ext and use_login}
            ).model_dump(mode="json")
            run_in_thread(
                lambda: session.runner.submit("acquire_assist", payload),
                lambda _id: self.notify(f"已开始协助下载 {len(plan.items)} 篇，{JOB_TEXT}"),
                self.report_error,
            )

        self._work(lambda: plan_assist(ctx, params), planned)

    def confirm_assist(self, plan: AssistPlan) -> tuple[bool, bool, bool]:
        """协助下载的预览与确认；返回 (确认, 使用扩展, 自动登录学校账号)。测试里替换。"""
        ext = {
            "ready": "扩展已配对，将自动取 PDF。",
            "unpaired": "扩展未配对：需要你在每个页面上手动点下载（设置 → 浏览器扩展 可配对）。",
            "disabled": "扩展未启用：需要你在每个页面上手动点下载。",
        }[plan.extension]
        minutes = len(plan.items) * plan.min_interval_seconds / 60
        notes = [
            ext,
            f"批上限 {plan.batch_limit} 篇，今日机构额度剩余 {plan.today_remaining}；"
            f"预计至少 {minutes:.0f} 分钟（每篇间隔 {plan.min_interval_seconds} 秒）。",
            "PaperNest 会在你的默认浏览器里逐个打开文献页面。请保持 Edge 已登录出版商"
            "（机构登录）。遇到人机验证或登录页时会暂停，请在该页面处理。",
            *plan.warnings,
        ]
        login_note = {
            "ready": "自动登录学校账号：已就绪，出版商要求机构登录时由扩展代你登录。",
            "off": "自动登录学校账号：未启用（设置 → 浏览器扩展 可配置）。",
            "incomplete": "自动登录学校账号：配置不完整（设置 → 浏览器扩展 补全）。",
        }[plan.autologin]
        notes.insert(1, login_note)
        box = QCheckBox("使用浏览器扩展")
        box.setChecked(plan.extension == "ready")
        box.setEnabled(plan.extension == "ready")
        login_box = QCheckBox("自动登录学校账号")
        login_ready = plan.extension == "ready" and plan.autologin == "ready"
        login_box.setChecked(login_ready)
        login_box.setEnabled(login_ready)
        box.toggled.connect(lambda on: login_box.setEnabled(on and plan.autologin == "ready"))
        extra = QWidget()
        extra_lay = QVBoxLayout(extra)
        extra_lay.setContentsMargins(0, 0, 0, 0)
        extra_lay.setSpacing(6)
        extra_lay.addWidget(box)
        extra_lay.addWidget(login_box)
        self.assist_login_box = login_box
        dlg = PlanDialog(
            "协助下载",
            f"在浏览器里打开 {len(plan.items)} 篇的落地页并接住下载的 PDF？",
            [it.title or it.doi for it in plan.items],
            len(plan.items),
            ok_text="开始",
            notes=notes,
            extra=extra,
            parent=self,
        )
        accepted = dlg.exec() == PlanDialog.DialogCode.Accepted
        return accepted, box.isChecked(), login_box.isChecked() and login_box.isEnabled()

    def _want_oa(self, row: InboxRow) -> None:
        if self.session is None:
            return
        session = self.session
        ctx = session.ctx
        params = AcquireParams(wanted_ids=[row.key], routes=["oa"])

        def planned(plan: object) -> None:
            self._set_busy(False)
            assert isinstance(plan, AcquirePlan)
            items = [it for it in plan.items if it.route == "oa"]
            if not items:
                why = "；".join(it.reason for it in plan.items) or "没有开放获取版本"
                self.notify(f"不能下载开放获取：{why}")
                return
            if not self.confirm_plan(
                "下载开放获取",
                f"下载 {len(items)} 篇的开放获取 PDF 并入库？",
                [it.title for it in items],
                notes=plan.warnings,
                ok_text="开始下载",
            ):
                return
            payload = params.model_dump(mode="json")
            run_in_thread(
                lambda: session.runner.submit("acquire", payload),
                lambda _id: self.notify(f"已开始下载，{JOB_TEXT}"),
                self.report_error,
            )

        self._work(lambda: acquire.plan_acquire(ctx, params), planned)

    def _want_dismiss(self, row: InboxRow) -> None:
        assert self.session is not None
        ctx = self.session.ctx
        self._work(
            lambda: acquire_wanted.dismiss(ctx, [row.key]),
            lambda _r: self.done_and_next("已忽略"),
        )

    def _want_reset(self, row: InboxRow) -> None:
        assert self.session is not None
        ctx = self.session.ctx

        def done(_r: object) -> None:
            self._set_busy(False)
            self.notify("已重置为想要")
            self.reload()

        self._work(lambda: acquire_wanted.reset(ctx, [row.key]), done)

    def stop_assist(self) -> None:
        if self.session is None or self.assist_job is None:
            return
        runner = self.session.runner
        job = self.assist_job
        run_in_thread(lambda: runner.cancel(job), lambda _r: None, self.report_error)

    def on_jobs(self, active: list[JobRecord]) -> None:
        """任务桥每次轮询：取运行中的协助下载的实时状态，显示在待下载详情上方。"""
        job = next((j for j in active if j.kind == "acquire_assist" and j.live), None)
        self.assist_job = job.id if job is not None else None
        self.assist_live = job.live if job is not None else None
        if self.current is not None and self.current[0] == "want":
            self.want_panel.set_live(self.assist_live)

    # 入库失败

    def _error_retry(self, row: InboxRow) -> None:
        if self.session is None:
            return
        session = self.session
        ctx = session.ctx

        def planned(plan: object) -> None:
            self._set_busy(False)
            assert isinstance(plan, IngestPlan)
            if self.confirm_ingest(plan, title="重试入库"):
                self.submit_ingest(plan)

        self._work(lambda: inbox_errors.plan_retry_error(ctx, row.key), planned)

    def _error_discard(self, row: InboxRow) -> None:
        assert self.session is not None
        ctx = self.session.ctx

        def planned(plan: object) -> None:
            self._set_busy(False)
            assert isinstance(plan, inbox_errors.DiscardErrorPlan)
            files = [plan.file] if plan.file else []
            notes = ["源文件移到库里的回收区，可在设置 → 维护里恢复。"] if files else []
            notes.append("这条失败记录会从收件里去掉；同一文件以后再放进来会重新入库。")
            if not self.confirm_plan(
                "移到回收区",
                f"把「{plan.original_name}」移到回收区？",
                files,
                notes=notes,
                ok_text="移到回收区",
                danger=True,
            ):
                return
            self._work(
                lambda: inbox_errors.apply_discard_error(ctx, row.key),
                lambda _r: self.done_and_next("已移到回收区"),
            )

        self._work(lambda: inbox_errors.plan_discard_error(ctx, row.key), planned)

    # ---- 多选批量 ----

    def batch_act(self, kind: str, key: str) -> None:
        if self.session is None or self.busy:
            return
        rows = [r for r in self.batch_rows if r.kind == kind]
        if not rows:
            return
        session = self.session
        ctx = session.ctx
        titles = [r.title for r in rows]
        label = KIND_LABEL.get(kind, "")
        if kind == "want" and key == "assist":
            self.start_assist([r.key for r in rows])
            return
        if kind == "error" and key == "discard":
            self._batch_discard(rows)
            return
        if kind == "hit" and key == "meta":
            by_run = hits_by_run(rows)
            if len(by_run) != 1:
                self.notify("只入题录一次只能处理同一次查新的结果，请分开选")
                return
            run_id, keys = next(iter(by_run.items()))
            self.start_meta_import(
                ingest_meta.HitSource(kind="hit", run_id=run_id, keys=list(keys)), write_notes=True
            )
            return
        if kind == "hit" and key == "export":
            by_run = hits_by_run(rows)
            run_id, keys = next(iter(by_run.items()))
            self.export_refs(
                run_id, [k for ks in by_run.values() for k in ks] if len(by_run) == 1 else keys
            )
            return
        specs: dict[tuple[str, str], tuple[str, str, Callable[[], str]]] = {
            ("new", "approve"): (
                "全部通过",
                f"把 {len(rows)} 篇新入库标为已过目？",
                lambda: self._each(rows, lambda r: triage.clear_triage(ctx, r.key), "已通过"),
            ),
            ("hit", "want"): (
                "加入待下载",
                f"把 {len(rows)} 条查新结果加入待下载？",
                lambda: _hits_want(ctx, rows),
            ),
            ("hit", "dismiss"): (
                "忽略",
                f"忽略 {len(rows)} 条查新结果？",
                lambda: _hits_dismiss(ctx, rows),
            ),
            ("want", "dismiss"): (
                "忽略",
                f"把 {len(rows)} 条待下载标为忽略？",
                lambda: _wants_dismiss(ctx, rows),
            ),
        }
        spec = specs.get((kind, key))
        if spec is None:
            return
        title, summary, work = spec
        if not self.confirm_plan(f"{label} · {title}", summary, titles, ok_text=title):
            return
        self._batch_work(work)

    def _each(self, rows: list[InboxRow], fn: Callable[[InboxRow], Any], verb: str) -> str:
        for r in rows:
            fn(r)
        return f"{verb} {len(rows)} 条"

    def _batch_work(self, work: Callable[[], str]) -> None:
        self.busy = True
        self.batch_panel.set_busy(True)

        def done(msg: object) -> None:
            self.busy = False
            self._after_batch(str(msg))

        def fail(e: BaseException) -> None:
            self.busy = False
            self.batch_panel.set_busy(False)
            self.report_error(e)
            self._after_batch("")  # 部分条目可能已处理：重读

        run_in_thread(work, done, fail)

    def _after_batch(self, notice: str) -> None:
        self.batch_rows = []
        self.current = None
        self._pending_select = None
        self.list.clearSelection()
        if notice:
            self.notify(notice)
        self.reload()

    def _batch_discard(self, rows: list[InboxRow]) -> None:
        assert self.session is not None
        ctx = self.session.ctx

        def plans() -> list[inbox_errors.DiscardErrorPlan]:
            return [inbox_errors.plan_discard_error(ctx, r.key) for r in rows]

        def planned(res: object) -> None:
            self.busy = False
            self.batch_panel.set_busy(False)
            assert isinstance(res, list)
            files = [pl.file for pl in res if pl.file]
            if not self.confirm_plan(
                "入库失败 · 移到回收区",
                f"把 {len(res)} 个入库失败的文件移到回收区？",
                files or [pl.original_name for pl in res],
                notes=[
                    "源文件移到库里的回收区，可在设置 → 维护里恢复。",
                    "这些失败记录会从收件里去掉；同一文件以后再放进来会重新入库。",
                ],
                ok_text="移到回收区",
                danger=True,
            ):
                return
            self._batch_work(
                lambda: self._each(
                    rows, lambda r: inbox_errors.apply_discard_error(ctx, r.key), "已移到回收区"
                )
            )

        self.busy = True
        self.batch_panel.set_busy(True)

        def fail(e: BaseException) -> None:
            self.busy = False
            self.batch_panel.set_busy(False)
            self.report_error(e)

        run_in_thread(plans, planned, fail)

    # ---- 确认（测试里替换） ----

    def confirm_plan(
        self,
        title: str,
        summary: str,
        items: list[str],
        *,
        notes: list[str] | None = None,
        ok_text: str = "确认",
        danger: bool = False,
        extra: QWidget | None = None,
    ) -> bool:
        dlg = PlanDialog(
            title,
            summary,
            items[:20],
            len(items),
            ok_text=ok_text,
            danger=danger,
            notes=notes,
            extra=extra,
            parent=self,
        )
        return dlg.exec() == PlanDialog.DialogCode.Accepted

    def choose_files(self) -> list[Path]:
        names, _f = QFileDialog.getOpenFileNames(self, "选择要入库的文件", "", FILE_FILTER)
        return [Path(n) for n in names]

    # ---- 添加文献 ----

    def choose_and_add(self) -> None:
        files = self.choose_files()
        if files:
            self.add_files(files)

    def dropped_files(self, files: list[Path]) -> None:
        """拖入：题录文件（.ris/.bib，或内容认得出的 .txt）走导入题录，其余照旧入库。"""
        if self.session is None or not files:
            return

        def work() -> tuple[list[Path], list[Path]]:
            return meta_data.classify_drop(list(files))

        def done(res: object) -> None:
            assert isinstance(res, tuple)
            refs, others = res
            if others:
                self.add_files(others)
            for f in refs:
                self.import_refs_file(f)

        run_in_thread(work, done, self.report_error)

    # ---- 导入题录（规格 10e 第 8 节） ----

    def choose_refs_file(self) -> Path | None:
        name, _f = QFileDialog.getOpenFileName(self, "选择题录文件", "", meta_data.REF_FILTER)
        return Path(name) if name else None

    def choose_and_import_refs(self) -> None:
        f = self.choose_refs_file()
        if f is not None:
            self.import_refs_file(f)

    def import_refs_file(self, path: Path) -> None:
        from papernest.services.ingest_meta import FileSource

        self.start_meta_import(
            FileSource(kind="file", path=str(path)), write_notes=False, name=path.name
        )

    def start_meta_import(self, source: Any, *, write_notes: bool, name: str = "") -> None:
        """题录来源 → plan（工作线程）→ 导入题录对话框 → apply（提交 ingest_meta 任务）。"""
        if self.session is None:
            return
        session = self.session
        ctx = session.ctx

        def planned(plan: object) -> None:
            assert isinstance(plan, ingest_meta.MetaPlan)
            if not plan.items and not plan.parse_errors:
                self.notify("没有读到任何题录")
                return
            dlg = self.make_meta_dialog(plan, name)
            if dlg.exec() != MetaImportDialog.DialogCode.Accepted:
                return
            selected, notes = dlg.selected_keys(), dlg.write_notes()
            confirm = False
            if dlg.needs_llm_confirm():
                if not self.confirm_plan(
                    "导入题录",
                    f"将调用 LLM 约 {dlg.llm_calls()} 次，确认继续？",
                    [],
                    ok_text="继续",
                ):
                    return
                confirm = True
            self.apply_meta(plan.plan_id, selected, notes, confirm)

        run_in_thread(
            lambda: ingest_meta.plan_ingest_meta(ctx, source, write_notes=write_notes),
            planned,
            self.report_error,
        )

    def make_meta_dialog(self, plan: Any, name: str) -> MetaImportDialog:
        """测试里替换成不弹窗的版本。"""
        return MetaImportDialog(plan, source_name=name, parent=self)

    def apply_meta(self, plan_id: str, selected: list[str], notes: bool, confirm: bool) -> None:
        if self.session is None:
            return
        session = self.session
        ctx = session.ctx

        def done(_rec: object) -> None:
            self.notify(f"已开始导入题录，{JOB_TEXT}")
            self.reload()

        run_in_thread(
            lambda: ingest_meta.apply_ingest_meta(
                ctx, plan_id, selected, write_notes=notes, confirm=confirm, runner=session.runner
            ),
            done,
            self.report_error,
        )

    def _hit_meta(self, row: InboxRow) -> None:
        run_id, key = self._hit_ids(row)
        self.start_meta_import(
            ingest_meta.HitSource(kind="hit", run_id=run_id, keys=[key]), write_notes=True
        )

    def add_files(self, files: list[Path]) -> None:
        """拖入或选择的文件：原地入库（库外文件不复制、入库后不动），先预览。"""
        if self.session is None or not files:
            return
        ctx = self.session.ctx
        params = IngestParams(sources=list(files))

        def planned(plan: object) -> None:
            assert isinstance(plan, IngestPlan)
            if self.confirm_ingest(plan):
                self.submit_ingest(plan)

        run_in_thread(lambda: plan_ingest(ctx, params), planned, self.report_error)

    def confirm_ingest(self, plan: IngestPlan, *, title: str = "入库") -> bool:
        mains = plan.pending_mains
        si = [f for f in plan.files if f.role != "main" and f.status == "pending"]
        skipped = [f for f in plan.files if f.status != "pending"]
        if not mains and not si:
            why = "、".join(sorted({_skip_text(f.status, f.reason) for f in skipped}))
            self.notify(f"没有需要入库的文件{('：' + why) if why else ''}")
            return False
        notes = [f"预计调用 LLM {plan.llm_calls_estimate} 次。"]
        if si:
            notes.append(f"另有 SI {len(si)} 个，随主文献处理。")
        if skipped:
            notes.append(f"跳过 {len(skipped)} 个（已入库、待审核或重复）。")
        return self.confirm_plan(
            title,
            f"入库 {len(mains)} 篇？",
            [f.name for f in mains],
            notes=notes,
            ok_text="开始入库",
        )

    def submit_ingest(self, plan: IngestPlan) -> None:
        if self.session is None:
            return
        runner = self.session.runner
        sources = sorted({str(f.path) for f in plan.files if f.status == "pending"})
        payload = IngestParams(sources=[Path(s) for s in sources]).model_dump(mode="json")
        run_in_thread(
            lambda: runner.submit("ingest", payload),
            lambda _id: self.notify(f"已开始入库，{JOB_TEXT}"),
            self.report_error,
        )

    def paste(self) -> None:
        text = QApplication.clipboard().text()
        if text.strip():
            self.add_text(text)

    def add_text(self, text: str) -> None:
        """粘贴或拖入的文字：DOI 加入待下载，网址走网页入库（先抓取预览）。"""
        if self.session is None:
            return
        session = self.session
        ctx = session.ctx
        dois, urls = split_paste(text)
        if not dois and not urls:
            self.notify("没认出 DOI 或网址")
            return

        def work() -> UrlIngestPlan | None:
            return plan_ingest_urls(ctx, urls) if urls else None

        def planned(plan: object) -> None:
            assert plan is None or isinstance(plan, UrlIngestPlan)
            items = [f"DOI {d} → 加入待下载" for d in dois]
            notes: list[str] = []
            selectable = 0
            if plan is not None:
                for it in plan.items:
                    route = URL_ROUTE.get(it.route, it.route)
                    why = f"（{it.reason}）" if it.reason else ""
                    items.append(f"{it.url} → {route}{why}")
                    selectable += it.selectable
                notes.append(f"网页入库预计调用 LLM {plan.llm_calls} 次。")
                notes += plan.warnings
            if dois:
                notes.append("DOI 会先向 Crossref 核实题录；可选加入待下载，或只入题录。")
            if not dois and not selectable:
                self.notify("这些网址都不能入库：" + "；".join(items))
                return
            choice = DoiAddChoice(len(dois)) if dois else None
            # 选项随点随记：对话框关闭后 Qt 会连同这个部件一起销毁，之后不能再读它
            picked = {"meta": False, "notes": True}
            if choice is not None:
                self.doi_choice = choice  # 测试里取来改选项
                choice.meta_radio.toggled.connect(lambda on: picked.__setitem__("meta", on))
                choice.notes_box.toggled.connect(lambda on: picked.__setitem__("notes", on))
            if not self.confirm_plan(
                "添加文献",
                f"添加 {len(dois) + selectable} 项？",
                items,
                notes=notes,
                ok_text="添加",
                extra=choice,
            ):
                return
            meta_mode = choice is not None and picked["meta"]
            meta_notes = meta_mode and picked["notes"]

            def apply() -> str:
                parts: list[str] = []
                if dois and meta_mode:
                    mplan = ingest_meta.plan_ingest_meta(
                        ctx, ingest_meta.DoiSource(kind="doi", dois=dois), write_notes=meta_notes
                    )
                    ingest_meta.apply_ingest_meta(
                        ctx,
                        mplan.plan_id,
                        write_notes=meta_notes,
                        confirm=True,
                        runner=session.runner,
                    )
                    parts.append(f"已开始导入 {len(dois)} 个 DOI 的题录，{JOB_TEXT}")
                elif dois:
                    res = acquire_wanted.wanted_from_dois(ctx, dois)
                    parts.append(f"{len(res.added)} 个 DOI 已加入待下载")
                    if res.skipped:
                        parts.append(f"{len(res.skipped)} 个已在库或清单里")
                if plan is not None and selectable:
                    apply_ingest_urls(ctx, plan.plan_id, runner=session.runner)
                    parts.append(f"已开始网页入库，{JOB_TEXT}")
                return "；".join(parts)

            def applied(msg: object) -> None:
                self.notify(str(msg))
                self.reload()

            run_in_thread(apply, applied, self.report_error)

        run_in_thread(work, planned, self.report_error)

    # ---- 查新对话框 ----

    def new_discover(self) -> None:
        if self.session is None:
            return
        runner = self.session.runner

        def submit(params: DiscoverParams) -> None:
            payload = params.model_dump(mode="json")
            run_in_thread(
                lambda: runner.submit("discover", payload),
                lambda _id: self.notify(f"已开始查新，{JOB_TEXT}"),
                self.report_error,
            )

        DiscoverDialog(self.session.ctx, submit, self).exec()

    def show_runs(self) -> None:
        if self.session is None:
            return
        RunsDialog(self.session.ctx, self.export_run, self).exec()

    def export_latest(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx

        def done(runs: object) -> None:
            assert isinstance(runs, list)
            if not runs:
                self.notify("还没有查新运行")
                return
            self.export_run(runs[0].id)

        run_in_thread(lambda: discovery.list_runs(ctx, limit=1), done, self.report_error)

    def choose_save_path(self, fmt: str, default_name: str) -> Path | None:
        """导出 RIS/BibTeX 时选存放位置；测试里替换。"""
        flt = "RIS (*.ris)" if fmt == "ris" else "BibTeX (*.bib)"
        name, _f = QFileDialog.getSaveFileName(self, "导出题录", default_name, flt)
        return Path(name) if name else None

    def choose_format(self) -> str | None:
        """选 RIS 还是 BibTeX；测试里替换。"""
        box = QMessageBox(self)
        box.setWindowTitle("导出题录")
        box.setText("导出为哪种格式？")
        ris = box.addButton("RIS", QMessageBox.ButtonRole.AcceptRole)
        bib = box.addButton("BibTeX", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return (
            "ris"
            if box.clickedButton() is ris
            else "bibtex"
            if box.clickedButton() is bib
            else None
        )

    def export_refs(
        self, run_id: str, keys: list[str] | None = None, fmt: str | None = None
    ) -> None:
        """整次或选中的查新结果导出为 RIS/BibTeX：生成在库内导出目录，再复制到用户选的位置。"""
        if self.session is None:
            return
        ctx = self.session.ctx
        fmt = fmt or self.choose_format()
        if fmt not in ("ris", "bibtex"):
            return
        dest = self.choose_save_path(fmt, f"discovery.{'ris' if fmt == 'ris' else 'bib'}")
        if dest is None:
            return

        def work() -> Path:
            made = discovery_export.export_refs(ctx, run_id, fmt, keys)  # type: ignore[arg-type]
            return discovery_export.copy_export_to(ctx, made, dest)

        run_in_thread(
            work, lambda p: self.notify(f"已导出：{Path(str(p)).name}"), self.report_error
        )

    def export_latest_refs(self, fmt: str) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx

        def done(runs: object) -> None:
            assert isinstance(runs, list)
            if not runs:
                self.notify("还没有查新运行")
                return
            self.export_refs(runs[0].id, None, fmt)

        run_in_thread(lambda: discovery.list_runs(ctx, limit=1), done, self.report_error)

    def _hit_export(self, row: InboxRow) -> None:
        run_id, key = self._hit_ids(row)
        self.export_refs(run_id, [key])

    def export_run(self, run_id: str) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx

        def done(res: object) -> None:
            path = Path(res.xlsx_path)  # type: ignore[attr-defined]
            self.notify(f"已导出：{path.name}")
            self.reveal_folder(path.parent)

        run_in_thread(lambda: discovery.export_run(ctx, run_id), done, self.report_error)

    def reveal_folder(self, folder: Path) -> None:
        """导出目录在库内（`.papernest/exports` 一类）。测试里替换。"""
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


def _hits_want(ctx: Any, rows: list[InboxRow]) -> str:
    added = 0
    skipped: list[str] = []
    for run_id, keys in hits_by_run(rows).items():
        res = acquire_wanted.wanted_from_hits(ctx, run_id, keys)
        added += len(res.added)
        skipped += [s.detail or s.reason for s in res.skipped]
    msg = f"已加入待下载 {added} 条"
    return msg + (f"；{len(skipped)} 条没有加入" if skipped else "")


def _wants_dismiss(ctx: Any, rows: list[InboxRow]) -> str:
    acquire_wanted.dismiss(ctx, [r.key for r in rows])
    return f"已忽略 {len(rows)} 条"


def _hits_dismiss(ctx: Any, rows: list[InboxRow]) -> str:
    for run_id, keys in hits_by_run(rows).items():
        acquire_wanted.dismiss_hits(ctx, run_id, keys)
    return f"已忽略 {len(rows)} 条"


def _skip_text(status: str, reason: str) -> str:
    if status == "processed":
        return {
            "ingested": "已入库",
            "duplicate": "重复",
            "excluded": "已排除",
            "attached": "已挂到已有条目",
        }.get(reason, "已处理")
    return {
        "awaiting_review": "待审核",
        "claimed": "正在入库",
        "skipped": "同批重复" if reason == "same_batch_duplicate" else "超出本次上限",
    }.get(status, status)
