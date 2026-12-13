"""文献页（规格 10c 第 5.2 节）：列表、筛选、侧栏标签管理（第 2 段），详情里的编辑（第 3 段）。

左：标题与搜索、筛选胶囊、计数行、列表（全宽表格 / 紧凑列表）；右：详情（QSplitter，
弹出 150ms 滑入，可固定）。读库一律在工作线程里做，结果按"代号"丢弃过期的。

编辑（打星、标签、研究笔记）排进一条串行队列，每件先 plan 再 apply；界面先乐观更新，
队列空了再重读列表、侧栏篇数与详情。
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from datetime import date
from typing import Any

from PySide6.QtCore import (
    QEasingCurve,
    QModelIndex,
    QPoint,
    QRectF,
    QSettings,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QPaintEvent, QPen, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
    QMenu,
    QMessageBox,
    QSplitter,
    QSplitterHandle,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from papernest.core.errors import PaperNestError
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.dialogs.tags import NameDialog, PlanDialog, TagMenu, menu_stylesheet
from papernest.interfaces.gui.library_data import (
    DetailData,
    ListFilter,
    ListResult,
    TagInfo,
    doi_in,
    load_detail,
    load_rows,
    load_tags,
)
from papernest.interfaces.gui.pages.paper_actions import PaperDetailPage
from papernest.interfaces.gui.widgets.chips import FilterChip
from papernest.interfaces.gui.widgets.common import LinkLine, TextLine
from papernest.interfaces.gui.widgets.detail import DetailPanel, FlowLayout
from papernest.interfaces.gui.widgets.paper_list import (
    CompactHeader,
    CompactList,
    EmptyState,
    PaperListModel,
    PaperTable,
    SkeletonRows,
)
from papernest.interfaces.gui.widgets.tag_list import TagListView
from papernest.services import tag_manage
from papernest.services.maintenance import DeleteResult
from papernest.services.tag_manage import TagPlan, TagResult

SLIDE_MS = 150
SEARCH_DELAY_MS = 250
DEFAULT_DETAIL_W = 560
MIN_LIST_W = 340
YEAR_PRESETS: tuple[tuple[str, int | None], ...] = (
    ("今年", 0),
    ("近 3 年", 2),
    ("近 5 年", 4),
    ("近 10 年", 9),
)

# QSettings 键
K_WIDTHS = "library/col_widths"
K_SORT = "library/sort_key"
K_DESC = "library/sort_desc"
K_PINNED = "library/pinned"
K_W_PINNED = "library/detail_w_pinned"
K_W_POPUP = "library/detail_w_popup"

GRIP_W = 10


class GripHandle(QSplitterHandle):
    """列表与详情之间的分隔条：2px 浅蓝线 + 中间一个小把手（设计稿 .grip）。"""

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(theme.CARD))
        p.fillRect(4, 0, 2, self.height(), QColor(theme.PRIMARY))
        mid = self.height() / 2
        p.setBrush(QColor(theme.CARD))
        p.setPen(QPen(QColor(theme.PRIMARY), 1.5))
        p.drawRoundedRect(QRectF(1.75, mid - 17.25, 6.5, 34.5), 3.5, 3.5)
        p.end()


class Splitter(QSplitter):
    def createHandle(self) -> QSplitterHandle:  # noqa: N802
        h = GripHandle(self.orientation(), self)
        h.setToolTip("拖动调整列表与详情的宽度")
        return h


class SearchBox(QLineEdit):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setPlaceholderText("搜索标题、作者、研究笔记，或粘贴 DOI")
        self.setFixedHeight(34)
        self.setClearButtonEnabled(True)
        self.setStyleSheet(
            f"QLineEdit {{ background: {theme.PANEL}; border: 1px solid {theme.LINE};"
            f" border-radius: 12px; padding: 0 12px; font-size: 13px; }}"
            f"QLineEdit:focus {{ border-color: {theme.PRIMARY}; background: {theme.CARD}; }}"
        )


def _year_range(offset: int | None, today: date | None = None) -> tuple[int | None, int | None]:
    if offset is None:
        return None, None
    y = (today or date.today()).year
    return y - offset, None


class LibraryPage(PaperDetailPage):
    key = "library"
    title = "文献"
    side_heading = "标签"
    navigate = Signal(str)
    library_count = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings: QSettings | None = None
        self.flt = ListFilter()
        self.result: ListResult | None = None
        self.detail_open = False
        self._gen = 0  # 列表读取的代号：只认最新一次的结果
        self._detail_gen = 0
        self._tags_gen = 0
        self._anim: QVariantAnimation | None = None
        self._restoring = False
        self.loading = False
        self.error: str | None = None

        # 不用基类的标题行：标题与搜索框在同一行，详情要贴着卡片右边
        self.title_line.setVisible(False)
        outer = self.layout()
        assert outer is not None
        outer.setContentsMargins(0, 0, 0, 0)

        self.model = PaperListModel(self)
        self.model.sort_changed.connect(self._save_sort)

        self.splitter = Splitter(Qt.Orientation.Horizontal)
        self.splitter.setHandleWidth(GRIP_W)
        self.splitter.setChildrenCollapsible(False)
        self.body_layout.addWidget(self.splitter)

        # ---- 左：列表栏 ----
        self.list_col = QWidget()
        lc = QVBoxLayout(self.list_col)
        self._list_margins = lc
        lc.setContentsMargins(22, 18, 22, 0)
        lc.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(12)
        self.heading = TextLine(
            "文献", theme.font(theme.FS_PAGE_TITLE, weight=QFont.Weight.Bold), theme.INK, height=34
        )
        self.heading.setFixedWidth(52)
        head.addWidget(self.heading)
        self.search = SearchBox()
        head.addWidget(self.search, 1)
        lc.addLayout(head)

        # 筛选按钮多了，窄栏（详情打开时）一行放不下：用流式布局自动换行，不重叠
        self.chips_box = QWidget()
        chips = FlowLayout(self.chips_box, spacing=5)
        self.chip_all = FilterChip("全部", checked=True)
        self.chip_star = FilterChip("★4 以上")
        self.chip_note = FilterChip("有研究笔记")
        self.chip_top = FilterChip("仅顶刊")
        self.chip_pdf = FilterChip("有 PDF")
        self.chip_basis = FilterChip("仅题录")
        self.chip_basis.setToolTip("只看题录条目（没有 PDF 或笔记仅据摘要）；与“有 PDF”互斥")
        self.chip_year = FilterChip("年份 ▾")
        for c in (
            self.chip_all,
            self.chip_star,
            self.chip_note,
            self.chip_top,
            self.chip_pdf,
            self.chip_basis,
            self.chip_year,
        ):
            chips.addWidget(c)
        lc.addWidget(self.chips_box)
        self.count_line = TextLine("", theme.font(12), theme.INK_2, height=18)
        lc.addWidget(self.count_line)

        self.list_stack = QStackedWidget()
        # 全宽表格
        self.table = PaperTable(self.model)
        # 紧凑：列头 + 列表
        self.compact = QWidget()
        cl = QVBoxLayout(self.compact)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(6)
        self.compact_header = CompactHeader(self.model)
        self.compact_list = CompactList(self.model)
        cl.addWidget(self.compact_header)
        cl.addWidget(self.compact_list, 1)
        self.skeleton = SkeletonRows()
        self.empty = EmptyState()
        for w in (self.table, self.compact, self.skeleton, self.empty):
            self.list_stack.addWidget(w)
        lc.addWidget(self.list_stack, 1)
        self.splitter.addWidget(self.list_col)

        # ---- 右：详情 ----
        self.detail = DetailPanel()
        self.splitter.addWidget(self.detail)
        self.splitter.setCollapsible(0, False)
        self.splitter.setCollapsible(1, True)
        self.detail.setVisible(False)
        self.list_col.setMinimumWidth(MIN_LIST_W)

        # ---- 信号 ----
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DELAY_MS)
        self._search_timer.timeout.connect(self._apply_search)
        self.search.textChanged.connect(lambda _t: self._search_timer.start())
        self.search.returnPressed.connect(self._apply_search)
        self.chip_all.clicked.connect(self._clear_chips)
        self.chip_star.clicked.connect(lambda: self._toggle("min_rating"))
        self.chip_note.clicked.connect(lambda: self._toggle("has_note"))
        self.chip_top.clicked.connect(lambda: self._toggle("top_only"))
        self.chip_pdf.clicked.connect(lambda: self._toggle("has_pdf"))
        self.chip_basis.clicked.connect(lambda: self._toggle("basis_only"))
        self.chip_year.clicked.connect(self._year_menu)
        self.table.activated_row.connect(self._open_row)
        self.table.widths_changed.connect(self._save_widths)
        sel = self.compact_list.selectionModel()
        sel.currentChanged.connect(self._compact_current)
        self.detail.close_requested.connect(self.close_detail)
        self.detail.pin_toggled.connect(self._pin_toggled)
        self.connect_detail()
        self.splitter.splitterMoved.connect(lambda *_: self._save_detail_width())

        esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        esc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        esc.activated.connect(self._on_escape)
        for key, step in ((Qt.Key.Key_Up, -1), (Qt.Key.Key_Down, 1)):
            sc = QShortcut(QKeySequence(key), self.detail)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(lambda s=step: self.step(s))
        tag_key = QShortcut(QKeySequence(Qt.Key.Key_T), self)
        tag_key.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        tag_key.activated.connect(self.open_tag_picker)
        self._show_list_state()

    # ---- 侧栏分类区 ----

    def build_side(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 12, 0, 6)
        lay.setSpacing(0)
        self.tag_filter = QLineEdit()
        self.tag_filter.setPlaceholderText("筛选标签…")
        self.tag_filter.setFixedHeight(30)
        self.tag_filter.setStyleSheet(
            f"QLineEdit {{ background: {theme.CARD}; border: 1px solid {theme.LINE_2};"
            f" border-radius: 9px; padding: 0 10px; font-size: 12px; }}"
            f"QLineEdit:focus {{ border-color: {theme.PRIMARY}; }}"
        )
        fl = QHBoxLayout()
        fl.setContentsMargins(6, 0, 6, 0)
        fl.addWidget(self.tag_filter)
        lay.addLayout(fl)
        lay.addSpacing(16)
        hd = QHBoxLayout()
        hd.setContentsMargins(10, 0, 10, 0)
        hd.addWidget(
            TextLine("标签", theme.font(12, weight=QFont.Weight.DemiBold), theme.INK_3, height=18),
            1,
        )
        self.manage_link = LinkLine("管理")
        self.manage_link.setToolTip("设置 → 词表 → 标签")
        self.manage_link.clicked.connect(lambda: self.navigate.emit("settings/vocab/tags"))
        hd.addWidget(self.manage_link)
        lay.addLayout(hd)
        lay.addSpacing(6)
        self.tag_list = TagListView()
        lay.addWidget(self.tag_list, 1)
        self.tag_filter.textChanged.connect(self.tag_list.tag_model.set_filter)
        self.tag_list.tag_clicked.connect(self._tag_clicked)
        self.tag_list.menu_requested.connect(self._tag_menu)
        return w

    # ---- 会话与设置 ----

    def set_settings(self, settings: QSettings | None) -> None:
        self.settings = settings
        if settings is None:
            return
        self._restoring = True
        try:
            raw = settings.value(K_WIDTHS)
            if isinstance(raw, str) and raw:
                with contextlib.suppress(ValueError):
                    self.table.set_column_widths([int(x) for x in raw.split(",")])
            key = settings.value(K_SORT)
            desc = settings.value(K_DESC)
            if isinstance(key, str) and key:
                self.model.set_sort(key, str(desc).lower() in ("true", "1"))
            self.detail.set_pinned(str(settings.value(K_PINNED, "false")).lower() == "true")
        finally:
            self._restoring = False

    def set_session(self, session: Any) -> None:
        super().set_session(session)
        if session is not None:
            self.reload()

    # ---- 共用详情的钩子 ----

    def detail_is_open(self) -> bool:
        return self.detail_open

    def tag_infos(self) -> list[TagInfo]:
        return self.tag_list.tag_model.tags()

    def tag_lookup(self) -> theme.TagStyleLookup:
        return self.tag_list.tag_model.styler

    def after_edits(self, citekey: str, tags_dirty: bool) -> None:
        if tags_dirty:
            self.reload_tags()
        self.reload_list()
        if self.detail_open and self.detail.citekey == citekey:
            self.load_detail(citekey, keep_scroll=True)

    def after_trash(self, res: DeleteResult) -> None:
        self.detail.set_pinned(False)
        self.close_detail()
        self.reload()

    def refresh_after_jobs(self) -> None:
        """任务刚结束（重新生成、入库…）：重读列表与当前详情，保持滚动位置。"""
        if self.session is None:
            return
        self.reload()
        if self.detail_open and self.detail.citekey:
            self.load_detail(self.detail.citekey, keep_scroll=True)

    # ---- 读库 ----

    def reload(self) -> None:
        """重读标签与列表（筛选不变）。"""
        self.reload_tags()
        self.reload_list()

    def reload_tags(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        self._tags_gen += 1
        gen = self._tags_gen

        def done(tags: object) -> None:
            if gen != self._tags_gen:
                return
            assert isinstance(tags, list)
            self._set_tags(tags)

        self._run(lambda: load_tags(ctx), done)

    def _set_tags(self, tags: list[TagInfo]) -> None:
        self.tag_list.tag_model.set_tags(tags)
        colors = self.tag_list.tag_model.colors()
        self.model.set_tag_colors(colors)
        self.detail.set_tag_colors(colors)
        if self.flt.tag and self.tag_list.tag_model.info(self.flt.tag) is None:
            self._set_filter(tag=None)

    def reload_list(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        flt = self.flt
        self._gen += 1
        gen = self._gen
        self.loading = True
        self.error = None
        if self.result is None:
            self._show_list_state()

        def done(res: object) -> None:
            if gen != self._gen:
                return
            assert isinstance(res, ListResult)
            self.loading = False
            self._set_result(res)

        def fail(e: BaseException) -> None:
            if gen != self._gen:
                return
            self.loading = False
            self.error = e.message if isinstance(e, PaperNestError) else str(e)
            self._show_list_state()
            self.report_error(e)

        self._run(lambda: load_rows(ctx, flt), done, fail)

    def _set_result(self, res: ListResult) -> None:
        self.result = res
        keep = self.detail.citekey if self.detail_open else None
        self.model.set_rows(res.rows, res.note_times)
        self.library_count.emit(res.library_total)
        self._update_count()
        self._show_list_state()
        if res.doi_hit:
            self.open_paper(res.doi_hit)
        elif keep:
            self._select_compact(keep)

    def _show_list_state(self) -> None:
        res = self.result
        if self.error is not None:
            self.empty.set_text("读取失败", self.error, danger=True)
            self.list_stack.setCurrentWidget(self.empty)
        elif res is None:
            self.list_stack.setCurrentWidget(self.skeleton)
        elif res.library_total == 0:
            self.empty.set_text("库里还没有文献", "到收件页添加 PDF、DOI 或网址")
            self.list_stack.setCurrentWidget(self.empty)
        elif not res.rows:
            if _is_doi(self.flt):
                self.empty.set_text("库里没有这个 DOI", "可以到收件页按 DOI 入库")
            else:
                self.empty.set_text("没有符合条件的文献", "换个关键词，或点“全部”清除筛选")
            self.list_stack.setCurrentWidget(self.empty)
        else:
            self.list_stack.setCurrentWidget(self.compact if self.detail_open else self.table)

    def _update_count(self) -> None:
        res = self.result
        if res is None:
            self.count_line.set_text("")
            return
        if self.flt.tag:
            text = f"标签：{self.flt.tag} · {res.total} / {res.library_total} 篇"
        elif _has_filter(self.flt):
            text = f"{res.total} / {res.library_total} 篇"
        else:
            text = f"共 {res.library_total} 篇"
        self.count_line.set_text(text)

    # ---- 筛选 ----

    def _set_filter(self, **changes: Any) -> None:
        d = {**self.flt.__dict__, **changes}
        self.flt = ListFilter(**d)
        self._sync_chips()
        self.tag_list.set_active(self.flt.tag)
        self.reload_list()

    def _sync_chips(self) -> None:
        f = self.flt
        self.chip_star.set_checked(f.min_rating is not None)
        self.chip_note.set_checked(f.has_note)
        self.chip_top.set_checked(f.top_only)
        self.chip_pdf.set_checked(f.has_pdf)
        self.chip_basis.set_checked(f.basis_only)
        # 互斥：选了一个，另一个置灰（点灰的不响应）
        self.chip_pdf.setEnabled(not f.basis_only)
        self.chip_basis.setEnabled(not f.has_pdf)
        self.chip_year.set_checked(f.year_from is not None or f.year_to is not None)
        self.chip_all.set_checked(not _chips_on(f))

    def _apply_search(self) -> None:
        self._search_timer.stop()
        text = self.search.text()
        if text != self.flt.text:
            self._set_filter(text=text)

    def _clear_chips(self) -> None:
        self._set_filter(
            min_rating=None,
            has_note=False,
            top_only=False,
            has_pdf=False,
            basis_only=False,
            year_from=None,
            year_to=None,
        )

    def _toggle(self, name: str) -> None:
        if name == "min_rating":
            self._set_filter(min_rating=None if self.flt.min_rating else 4)
        else:
            self._set_filter(**{name: not getattr(self.flt, name)})

    def _year_menu(self) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(menu_stylesheet())
        menu.addAction("不限年份").triggered.connect(lambda: self.set_year(None, "年份"))
        menu.addSeparator()
        for label, off in YEAR_PRESETS:
            menu.addAction(label).triggered.connect(
                lambda _c=False, o=off, lab=label: self.set_year(o, lab)
            )
        y = date.today().year
        menu.addAction("更早（10 年前）").triggered.connect(
            lambda: self._set_year_range(None, y - 10, "10 年前")
        )
        menu.exec(self.chip_year.mapToGlobal(QPoint(0, self.chip_year.height() + 4)))

    def set_year(self, offset: int | None, label: str) -> None:
        lo, hi = _year_range(offset)
        self._set_year_range(lo, hi, label)

    def _set_year_range(self, lo: int | None, hi: int | None, label: str) -> None:
        self.chip_year.set_text(f"{label} ▾")
        self._set_filter(year_from=lo, year_to=hi)

    def _tag_clicked(self, name: str) -> None:
        self._set_filter(tag=None if self.flt.tag == name else name)

    def set_tag(self, name: str | None) -> None:
        self._set_filter(tag=name)

    # ---- 排序与列宽记忆 ----

    def _save_sort(self, key: str, desc: bool) -> None:
        if self.settings is not None and not self._restoring:
            self.settings.setValue(K_SORT, key)
            self.settings.setValue(K_DESC, "true" if desc else "false")

    def _save_widths(self) -> None:
        if self.settings is not None and not self._restoring:
            self.settings.setValue(K_WIDTHS, ",".join(str(w) for w in self.table.column_widths()))

    # ---- 详情 ----

    def _width_setting(self) -> str:
        return K_W_PINNED if self.detail.is_pinned() else K_W_POPUP

    def detail_width_setting(self) -> int:
        if self.settings is None:
            return DEFAULT_DETAIL_W
        try:
            return int(str(self.settings.value(self._width_setting(), DEFAULT_DETAIL_W)))
        except (TypeError, ValueError):
            return DEFAULT_DETAIL_W

    def _save_detail_width(self) -> None:
        if self.settings is None or not self.detail_open or self._anim is not None:
            return
        w = self.splitter.sizes()[1]
        if w > 0:
            self.settings.setValue(self._width_setting(), w)

    def _pin_toggled(self, on: bool) -> None:
        if self.settings is not None:
            self.settings.setValue(K_PINNED, "true" if on else "false")
        # 两种状态宽度分别记住：切换时换成另一份
        if self.detail_open:
            self._apply_detail_width(self.detail_width_setting())

    def _apply_detail_width(self, w: int) -> None:
        total = sum(self.splitter.sizes())
        w = max(360, min(w, total - MIN_LIST_W))
        self.splitter.setSizes([total - w, w])

    def _open_row(self, row: int) -> None:
        r = self.model.row_data(row)
        if r is not None:
            self.open_paper(r.citekey)

    def open_paper(self, citekey: str) -> None:
        """打开详情并显示这一篇（列表切到紧凑行并选中它）。"""
        was_open = self.detail_open
        self.detail_open = True
        self._show_list_state()
        self._list_margins.setContentsMargins(14, 18, 14, 0)
        self._select_compact(citekey)
        self.load_detail(citekey)
        if not was_open:
            self._slide_in()

    def _select_compact(self, citekey: str) -> None:
        row = self.model.row_of(citekey)
        if row < 0:
            return
        idx = self.model.index(row, 0)
        sel = self.compact_list.selectionModel()
        if self.compact_list.currentIndex() != idx:
            sel.setCurrentIndex(idx, sel.SelectionFlag.ClearAndSelect)
        self.compact_list.scrollTo(idx)

    def _compact_current(self, cur: QModelIndex, _prev: QModelIndex) -> None:
        r = self.model.row_data(cur.row())
        if r is not None and self.detail_open and r.citekey != self.detail.citekey:
            self.load_detail(r.citekey)

    def step(self, delta: int) -> None:
        """↑↓：详情打开时切换上一篇/下一篇。"""
        if not self.detail_open or self.model.rowCount() == 0:
            return
        cur = self.model.row_of(self.detail.citekey or "")
        row = max(0, min(self.model.rowCount() - 1, (cur if cur >= 0 else -1) + delta))
        r = self.model.row_data(row)
        if r is not None:
            self._select_compact(r.citekey)

    def load_detail(self, citekey: str, *, keep_scroll: bool = False) -> None:
        if self.session is None:
            return
        if citekey != self.detail.citekey:
            self._leave_note()
            if self.picker is not None:
                self.picker.close()
        ctx = self.session.ctx
        self._detail_gen += 1
        gen = self._detail_gen
        self.detail.show_loading(citekey)

        def done(d: object) -> None:
            if gen != self._detail_gen:
                return
            assert isinstance(d, DetailData)
            self.detail.set_data(d, keep_scroll=keep_scroll and d.citekey == self.detail.citekey)

        def fail(e: BaseException) -> None:
            if gen != self._detail_gen:
                return
            self.detail.show_error(citekey, e.message if isinstance(e, PaperNestError) else str(e))

        self._run(lambda: load_detail(ctx, citekey), done, fail)

    def locate(self, citekey: str) -> None:
        """笔记里的 [[citekey]] 链接：在列表里找到并打开；不在当前筛选里就先清筛选。"""
        if self.model.row_of(citekey) < 0 and (self.flt != ListFilter()):
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
            self.chip_year.set_text("年份 ▾")
            self.flt = ListFilter()
            self._sync_chips()
            self.tag_list.set_active(None)
            self.reload_list()
        self.open_paper(citekey)

    def _slide_in(self) -> None:
        target = self.detail_width_setting()
        total = sum(self.splitter.sizes()) or self.splitter.width()
        target = max(360, min(target, total - MIN_LIST_W - GRIP_W))
        self.detail.setMinimumWidth(0)
        self.detail.setVisible(True)
        self.splitter.setSizes([total, 0])
        self._animate(0, target, done=lambda: self.detail.setMinimumWidth(360))

    def close_detail(self) -> None:
        if not self.detail_open:
            return
        self._leave_note()
        if self.picker is not None:
            self.picker.close()
        self._save_detail_width()
        start = self.splitter.sizes()[1]
        self.detail.setMinimumWidth(0)

        def finished() -> None:
            self.detail_open = False
            self.detail.setVisible(False)
            self._list_margins.setContentsMargins(22, 18, 22, 0)
            self._show_list_state()
            self.table.setFocus()

        self._animate(start, 0, done=finished)

    def _animate(self, start: int, end: int, *, done: Callable[[], None]) -> None:
        if self._anim is not None:
            self._anim.stop()
        anim = QVariantAnimation(self)
        anim.setDuration(SLIDE_MS)
        anim.setStartValue(start)
        anim.setEndValue(end)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        total = sum(self.splitter.sizes())

        def step(v: object) -> None:
            w = int(v)  # type: ignore[call-overload]
            self.splitter.setSizes([max(0, total - w), w])

        def finished() -> None:
            self._anim = None
            done()

        anim.valueChanged.connect(step)
        anim.finished.connect(finished)
        self._anim = anim
        anim.start()

    def _on_escape(self) -> None:
        if self.detail.note.is_editing():
            self.detail.note.cancel_edit()
            return
        if self.detail_open and not self.detail.is_pinned():
            self.close_detail()

    # ---- 标签管理 ----

    def _tag_menu(self, name: str, pos: QPoint) -> None:
        info = self.tag_list.tag_model.info(name)
        if info is None:
            return
        dot = self.tag_list.tag_model.styler(name).dot
        menu = TagMenu(name, info.count, dot, self)
        menu.rename.connect(self.rename_tag)
        menu.merge.connect(self.merge_tag)
        menu.delete.connect(self.delete_tag)
        menu.only.connect(lambda n: self.set_tag(n))
        menu.color.connect(self.set_tag_color)
        menu.exec(pos)

    def _others(self, name: str) -> list[str]:
        return [t.name for t in self.tag_list.tag_model.tags() if t.name != name]

    def ask_name(
        self, title: str, prompt: str, initial: str = "", choices: list[str] | None = None
    ) -> str | None:
        """问一个标签名；取消返回 None。测试里替换。"""
        dlg = NameDialog(title, prompt, initial, choices=choices, parent=self)
        return dlg.value() if dlg.exec() == NameDialog.DialogCode.Accepted else None

    def rename_tag(self, old: str) -> None:
        new = self.ask_name("改名", f"把「{old}」改成：", old)
        if not new or new == old:
            return
        self._plan_and_apply(
            lambda ctx: tag_manage.plan_rename_tag(ctx, old, new),
            lambda ctx: tag_manage.apply_rename_tag(ctx, old, new),
            title="改名",
            ok_text="改名",
        )

    def merge_tag(self, src: str, dst: str | None = None) -> None:
        target = dst or self.ask_name("合并标签", f"把「{src}」合并到：", choices=self._others(src))
        if not target:
            return
        self._plan_and_apply(
            lambda ctx: tag_manage.plan_merge_tags(ctx, src, target),
            lambda ctx: tag_manage.apply_merge_tags(ctx, src, target),
            title="合并标签",
            ok_text="合并",
        )

    def delete_tag(self, name: str) -> None:
        self._plan_and_apply(
            lambda ctx: tag_manage.plan_delete_tag(ctx, name),
            lambda ctx: tag_manage.apply_delete_tag(ctx, name),
            title="删除标签",
            ok_text="删除",
            danger=True,
        )

    def set_tag_color(self, name: str, color: str) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        self._run(lambda: tag_manage.set_tag_color(ctx, name, color), lambda _r: self.reload_tags())

    def _plan_and_apply(
        self,
        plan_fn: Callable[[Any], TagPlan],
        apply_fn: Callable[[Any], TagResult],
        *,
        title: str,
        ok_text: str,
        danger: bool = False,
    ) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx

        def planned(plan: object) -> None:
            assert isinstance(plan, TagPlan)
            if not self.confirm_plan(plan, title=title, ok_text=ok_text, danger=danger):
                return
            self._run(lambda: apply_fn(ctx), self._applied)

        self._run(lambda: plan_fn(ctx), planned)

    def confirm_plan(self, plan: TagPlan, *, title: str, ok_text: str, danger: bool) -> bool:
        """弹预览对话框；测试里替换成直接返回 True/False。"""
        dlg = PlanDialog(
            title,
            plan_summary(plan),
            plan.citekeys,
            plan.affected,
            ok_text=ok_text,
            danger=danger,
            notes=plan_notes(plan),
            parent=self,
        )
        return dlg.exec() == PlanDialog.DialogCode.Accepted

    def _applied(self, res: object) -> None:
        assert isinstance(res, TagResult)
        if self.flt.tag == res.old:
            self.flt = ListFilter(**{**self.flt.__dict__, "tag": res.new})
            self.tag_list.set_active(res.new)
        self.reload()
        if self.detail_open and self.detail.citekey:
            self.load_detail(self.detail.citekey)
        if res.failed:
            self.show_tag_failure(res)

    def show_tag_failure(self, res: TagResult) -> None:
        """有笔记没写成：列出原因；改名半途失败时给"补完"按钮，走合并（规格裁决第 4 条）。"""
        can_finish = res.op == "rename" and bool(res.new)
        if self.ask_finish(res, can_finish) and can_finish and res.new:
            self.merge_tag(res.old, res.new)

    def ask_finish(self, res: TagResult, can_finish: bool) -> bool:
        """失败提示框；返回用户是否点了"补完"。测试里替换。"""
        lines = [f"{f.get('citekey', '')}：{f.get('reason', '')}" for f in res.failed[:10]]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("没有全部完成")
        box.setText(f"{len(res.written)} 篇已改，{len(res.failed)} 篇没改成。")
        box.setInformativeText(
            "\n".join(lines) + ("\n\n" + res.retry_hint if res.retry_hint else "")
        )
        finish = box.addButton("补完", QMessageBox.ButtonRole.AcceptRole) if can_finish else None
        box.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return finish is not None and box.clickedButton() is finish


def plan_summary(plan: TagPlan) -> str:
    if plan.op == "rename":
        return f"把标签「{plan.old}」改名为「{plan.new}」，将改动 {plan.affected} 篇笔记。"
    if plan.op == "merge":
        return f"把标签「{plan.old}」合并到「{plan.new}」，将改动 {plan.affected} 篇笔记。"
    return f"删除标签「{plan.old}」，将从 {plan.affected} 篇笔记里去掉它。"


def plan_notes(plan: TagPlan) -> list[str]:
    notes: list[str] = []
    if plan.affected == 0:
        notes.append("没有笔记用到它，只改词表。")
    if plan.color_moves:
        notes.append("颜色会跟着改到新名字上。")
    if plan.op == "delete" and plan.in_vocab:
        notes.append("词表里的这一条也会删除。")
    return notes


def _chips_on(f: ListFilter) -> bool:
    return bool(
        f.min_rating
        or f.has_note
        or f.top_only
        or f.has_pdf
        or f.basis_only
        or f.year_from is not None
        or f.year_to is not None
    )


def _has_filter(f: ListFilter) -> bool:
    return _chips_on(f) or bool(f.text.strip())


def _is_doi(f: ListFilter) -> bool:
    return doi_in(f.text) is not None
