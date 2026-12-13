"""文献列表：模型 + 自绘列头 + 自绘行（规格 10c 第 5.2 节）。

全宽时是 QTableView（五列，列宽可拖，点列头排序）；详情打开时换成 QListView 的紧凑行，
上方一行紧凑列头。两种视图共用一个模型，几千行也只画看得见的那几行。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QRect,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QEnterEvent,
    QFont,
    QMouseEvent,
    QPainter,
    QPaintEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QListView,
    QMenu,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QWidget,
)

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.library_data import (
    DEFAULT_DESC,
    RowData,
    added_label,
    has_cjk,
    sort_rows,
)
from papernest.interfaces.gui.widgets.chips import (
    TAG_H,
    paint_stars,
    paint_tags,
    stars_width,
)
from papernest.interfaces.gui.widgets.inbox_list import BadgeStyle, badge_width, paint_badge
from papernest.interfaces.gui.widgets.text import draw_centered_text, text_width

# 只有题录的条目：标题前的灰色小标（规格 10e 第 8 节；abstract 与 metadata 同一个标）
BASIS_TAG = "题录"
BASIS_STYLE = BadgeStyle("#EFECE4", "#6B6A63")
BASIS_GAP = 6


def paint_basis_tag(p: QPainter, x: float, top: float, height: float) -> float:
    """在 (x, 行顶) 画"题录"小标，竖向在 height 内居中；返回标题文字该从哪里开始。"""
    w = badge_width(BASIS_TAG)
    y = math.floor(top + (height - 20) / 2)
    paint_badge(p, QRectF(x, y, w, 20), BASIS_TAG, BASIS_STYLE)
    return x + w + BASIS_GAP


ROW_ROLE = Qt.ItemDataRole.UserRole + 1
_Index = QModelIndex | QPersistentModelIndex

# (排序键, 列头文字)；文献列占满剩余宽度
COLUMNS: tuple[tuple[str, str], ...] = (
    ("title", "文献 · 标签 · 研究笔记"),
    ("journal", "期刊"),
    ("year", "年份"),
    ("rating", "星级"),
    ("added", "入库"),
)
# 窄列的初始宽度（设计稿 10c-directions.html 的 .th 网格）
DEFAULT_WIDTHS = (100, 52, 76, 60)
MIN_COL = 36
HEADER_H = 30
COMPACT_HEADER_H = 28
ROW_H = 62
ROW_LINE = "#F2EEE6"
ROW_HOVER = "#F3F8FD"
ROW_HOVER_BAR = "#CFE2F3"
CELL_INK = "#3A3934"
NOTE_PILL = "#FFF6EF"
PAD = 8
NOTE_SORT_LABEL = "研究笔记最近修改"


def title_font(text: str) -> QFont:
    """标题：英文用 Inter，含汉字的用雅黑打头。"""
    kind = "cjk" if has_cjk(text) else "latin"
    return theme.font(theme.FS_LIST_TITLE, weight=QFont.Weight.Medium, kind=kind)


def latin(size: float, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    return theme.font(size, weight=weight, kind="latin")


# ---- 模型 ----


class PaperListModel(QAbstractTableModel):
    sort_changed = Signal(str, bool)

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self._rows: list[RowData] = []
        self._note_times: dict[str, str] = {}
        self.sort_key = "added"
        self.sort_desc = True
        self._styler: theme.TagStyleLookup = theme.tag_styler({})

    # 标签颜色（颜色表变了换一个 styler）
    def tag_styler(self) -> theme.TagStyleLookup:
        return self._styler

    def set_tag_colors(self, colors: dict[str, str]) -> None:
        self._styler = theme.tag_styler(colors)
        if self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, 0))

    def rowCount(self, parent: _Index = QModelIndex()) -> int:  # noqa: N802, B008
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: _Index = QModelIndex()) -> int:  # noqa: N802, B008
        return 0 if parent.isValid() else len(COLUMNS)

    def data(self, index: _Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        r = self._rows[index.row()]
        if role == ROW_ROLE:
            return r
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            key = COLUMNS[index.column()][0]
            if key == "title":
                return r.title
            if key == "journal":
                return r.journal
            if key == "year":
                return str(r.year) if r.year else ""
            if key == "rating":
                return f"{r.rating} 星" if r.rating else ""
            return added_label(r.added)
        if role == Qt.ItemDataRole.ToolTipRole and index.column() == 0:
            return r.title
        return None

    def headerData(  # noqa: N802
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section][1]
        return None

    # ---- 行 ----

    def set_rows(self, rows: list[RowData], note_times: dict[str, str]) -> None:
        self.beginResetModel()
        self._note_times = dict(note_times)
        self._rows = sort_rows(rows, self.sort_key, self.sort_desc, self._note_times)
        self.endResetModel()

    def rows(self) -> list[RowData]:
        return list(self._rows)

    def row_data(self, row: int) -> RowData | None:
        return self._rows[row] if 0 <= row < len(self._rows) else None

    def row_of(self, citekey: str) -> int:
        for i, r in enumerate(self._rows):
            if r.citekey == citekey:
                return i
        return -1

    # ---- 排序 ----

    def click_sort(self, key: str) -> None:
        """点列头：换列按该列的默认方向，同列再点反向。"""
        if key == self.sort_key:
            self.set_sort(key, not self.sort_desc)
        else:
            self.set_sort(key, DEFAULT_DESC.get(key, False))

    def set_sort(self, key: str, desc: bool) -> None:
        self.sort_key, self.sort_desc = key, desc
        if self._rows:
            self.layoutAboutToBeChanged.emit()
            self._rows = sort_rows(self._rows, key, desc, self._note_times)
            self.layoutChanged.emit()
        self.sort_changed.emit(key, desc)


def sort_column_label(key: str, label: str, model: PaperListModel) -> tuple[str, bool]:
    """列头显示的字：当前排序列加箭头。返回 (文字, 是否当前排序列)。"""
    sorted_key = model.sort_key
    arrow = " ↓" if model.sort_desc else " ↑"
    if key == "title" and sorted_key == "note":
        return NOTE_SORT_LABEL + arrow, True
    if key == sorted_key:
        return label + arrow, True
    return label, False


def header_font(bold: bool) -> QFont:
    return theme.font(12, weight=QFont.Weight.Bold if bold else QFont.Weight.DemiBold)


def _sort_menu(parent: QWidget, model: PaperListModel, pos: QPoint) -> None:
    """列头右键：按研究笔记最近修改排序（没有对应的列，放在这里）。"""
    menu = QMenu(parent)
    act = menu.addAction(f"按{NOTE_SORT_LABEL}排序")
    act.triggered.connect(lambda: model.set_sort("note", True))
    menu.exec(pos)


# ---- 全宽列头 ----


class PaperHeader(QHeaderView):
    """列头：每格占满整列，分隔线是格子的右边框；悬停时格子内部铺浅蓝，不压分隔线；
    拖动分隔线时那条线变 2px 浅蓝。没有任何排序提示文字。"""

    def __init__(self, model: PaperListModel, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._model = model
        self.hover = -1
        self.resizing = -1
        self.labels = [label for _k, label in COLUMNS]
        self.setSectionsClickable(True)
        self.setHighlightSections(False)
        self.setMouseTracking(True)
        self.setFixedHeight(HEADER_H)
        self.setMinimumSectionSize(MIN_COL)
        self.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        model.sort_changed.connect(lambda *_: self.viewport().update())

    def _edge_at(self, x: int) -> int:
        """x 落在哪一列的右分隔线上（±4px），没有返回 -1。"""
        for i in range(self.count()):
            if self.isSectionHidden(i):
                continue
            right = self.sectionViewportPosition(i) + self.sectionSize(i)
            if abs(x - right) <= 4 and i < self.count() - 1:
                return i
        return -1

    def label_rect(self, logical: int) -> QRectF:
        x = self.sectionViewportPosition(logical)
        return QRectF(x + PAD, 0, self.sectionSize(logical) - PAD * 2, HEADER_H - 1)

    def paintSection(self, painter: QPainter, rect: QRect, logical: int) -> None:  # noqa: N802
        painter.save()
        last = logical == self.count() - 1
        r = QRectF(rect)
        painter.fillRect(r, QColor(theme.CARD))
        inner = r.adjusted(0, 0, 0 if last else -1, -1)
        if logical == self.hover and self.resizing < 0:
            painter.fillRect(inner, QColor(theme.SEL_BG))
        if not last:
            if logical == self.resizing:
                painter.fillRect(
                    QRectF(r.right() - 1, r.top(), 2, r.height()), QColor(theme.PRIMARY)
                )
            else:
                painter.fillRect(QRectF(r.right(), r.top(), 1, r.height()), QColor(theme.COL_RULE))
        painter.fillRect(QRectF(r.left(), r.bottom(), r.width(), 1), QColor(theme.LINE_2))
        key, label = COLUMNS[logical][0], self.labels[logical]
        text, on = sort_column_label(key, label, self._model)
        color = theme.DEEP_BLUE if logical == self.hover else (theme.INK if on else theme.INK_3)
        draw_centered_text(
            painter,
            QRectF(r.left() + PAD, r.top(), r.width() - PAD * 2, r.height() - 1),
            text,
            header_font(on),
            color,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        painter.restore()

    def sizeHint(self) -> QSize:
        s = super().sizeHint()
        return QSize(s.width(), HEADER_H)

    def mouseMoveEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        x = int(e.position().x())
        if self.resizing < 0:
            hov = -1 if self._edge_at(x) >= 0 else self.logicalIndexAt(x)
            if hov != self.hover:
                self.hover = hov
                self.viewport().update()
        super().mouseMoveEvent(e)

    def mousePressEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            edge = self._edge_at(int(e.position().x()))
            if edge >= 0:
                self.resizing = edge
                self.viewport().update()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        was = self.resizing
        self.resizing = -1
        super().mouseReleaseEvent(e)
        if was >= 0:
            self.viewport().update()

    def leaveEvent(self, e: Any) -> None:  # noqa: N802
        self.hover = -1
        self.viewport().update()
        super().leaveEvent(e)

    def contextMenuEvent(self, e: QContextMenuEvent) -> None:  # noqa: N802
        _sort_menu(self, self._model, e.globalPos())


# ---- 全宽行 ----


class PaperTable(QTableView):
    """全宽列表。悬停行整行浅蓝 + 左侧 3px 浅条。"""

    activated_row = Signal(int)
    widths_changed = Signal()

    def __init__(self, model: PaperListModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hover_row = -1
        self.setModel(model)
        self.paper_model = model
        self.header_view = PaperHeader(model, self)
        self.setHorizontalHeader(self.header_view)
        hh = self.header_view
        # 全部可拖；文献列由 _fit 填满剩余宽度。拖文献列右边的线 = 移动它与期刊列的边界
        self._fitting = False
        for i in range(len(COLUMNS)):
            hh.setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
        for i in range(1, len(COLUMNS)):
            hh.resizeSection(i, DEFAULT_WIDTHS[i - 1])
        hh.setStretchLastSection(False)
        hh.sectionResized.connect(self._on_section_resized)
        hh.sectionClicked.connect(lambda i: model.click_sort(COLUMNS[i][0]))
        vh = self.verticalHeader()
        vh.setVisible(False)
        vh.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vh.setDefaultSectionSize(ROW_H)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(24)
        self.setItemDelegate(FullRowDelegate(self))
        self.clicked.connect(lambda idx: self.activated_row.emit(idx.row()))

    def column_widths(self) -> list[int]:
        return [self.header_view.sectionSize(i) for i in range(1, len(COLUMNS))]

    def set_column_widths(self, widths: list[int]) -> None:
        self._fitting = True
        try:
            for i, w in enumerate(widths[: len(COLUMNS) - 1], start=1):
                self.header_view.resizeSection(i, max(MIN_COL, int(w)))
        finally:
            self._fitting = False
        self._fit()

    def _avail(self) -> int:
        return self.viewport().width()

    def _fit(self) -> None:
        """文献列 = 可用宽度 - 四个窄列；太窄时压窄列，标题列至少 160。"""
        hh = self.header_view
        self._fitting = True
        try:
            rest = sum(hh.sectionSize(i) for i in range(1, len(COLUMNS)))
            hh.resizeSection(0, max(160, self._avail() - rest))
        finally:
            self._fitting = False

    def _on_section_resized(self, logical: int, _old: int, new: int) -> None:
        if self._fitting:
            return
        hh = self.header_view
        if logical == 0:
            others = sum(hh.sectionSize(i) for i in range(2, len(COLUMNS)))
            self._fitting = True
            try:
                hh.resizeSection(1, max(MIN_COL, self._avail() - new - others))
            finally:
                self._fitting = False
        self._fit()
        self.widths_changed.emit()

    def resizeEvent(self, e: Any) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._fit()

    def _set_hover(self, row: int) -> None:
        if row != self.hover_row:
            self.hover_row = row
            self.viewport().update()

    def mouseMoveEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        self._set_hover(self.rowAt(int(e.position().y())))
        super().mouseMoveEvent(e)

    def leaveEvent(self, e: Any) -> None:  # noqa: N802
        self._set_hover(-1)
        super().leaveEvent(e)


class FullRowDelegate(QStyledItemDelegate):
    def __init__(self, view: PaperTable) -> None:
        super().__init__(view)
        self.view = view

    def sizeHint(self, option: QStyleOptionViewItem, index: _Index) -> QSize:  # noqa: N802
        return QSize(100, ROW_H)

    def paint(self, p: QPainter, option: QStyleOptionViewItem, index: _Index) -> None:
        row = index.data(ROW_ROLE)
        if not isinstance(row, RowData):
            return
        rect = QRectF(option.rect)  # type: ignore[attr-defined]
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        hovered = index.row() == self.view.hover_row
        if hovered:
            p.fillRect(rect, QColor(ROW_HOVER))
            if index.column() == 0:
                p.fillRect(QRectF(rect.left(), rect.top(), 3, rect.height()), QColor(ROW_HOVER_BAR))
        p.fillRect(QRectF(rect.left(), rect.bottom(), rect.width(), 1), QColor(ROW_LINE))
        key = COLUMNS[index.column()][0]
        cell = rect.adjusted(PAD, 0, -PAD, 0)
        if key == "title":
            self._paint_title(p, cell, row)
        elif key == "journal":
            draw_centered_text(
                p, cell, row.journal, latin(13), CELL_INK, align=Qt.AlignmentFlag.AlignLeft
            )
        elif key == "year":
            draw_centered_text(
                p,
                cell,
                str(row.year) if row.year else "—",
                latin(13),
                CELL_INK if row.year else theme.INK_3,
                align=Qt.AlignmentFlag.AlignLeft,
            )
        elif key == "rating":
            if row.rating:
                paint_stars(p, cell.left(), rect.center().y(), row.rating, 10.5, gap=0.5)
            else:
                draw_centered_text(
                    p, cell, "—", latin(12), theme.INK_3, align=Qt.AlignmentFlag.AlignLeft
                )
        else:
            label = added_label(row.added)
            draw_centered_text(
                p,
                cell,
                label,
                theme.font(12) if has_cjk(label) else latin(12),
                theme.INK_3,
                align=Qt.AlignmentFlag.AlignLeft,
            )
        p.restore()

    def _paint_title(self, p: QPainter, cell: QRectF, row: RowData) -> None:
        top = math.floor(cell.top()) + 9
        left = cell.left()
        if row.note_basis:
            left = paint_basis_tag(p, left, top, 20)
        draw_centered_text(
            p,
            QRectF(left, top, cell.right() - left, 20),
            row.title,
            title_font(row.title),
            theme.INK,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        line2 = top + 20 + 4
        x = paint_tags(
            p, cell.left(), line2, cell.right(), row.tags, self.view.paper_model.tag_styler()
        )
        if row.note:
            draw_centered_text(
                p,
                QRectF(x, line2, cell.right() - x, TAG_H),
                f"✎ {row.note}",
                theme.font(12),
                theme.NOTE_INK,
                align=Qt.AlignmentFlag.AlignLeft,
            )


# ---- 紧凑列表（详情打开时）----

COMPACT_PAD_X = 12
COMPACT_PAD_Y = 10
COMPACT_TITLE_H = 22
COMPACT_META_H = 20
COMPACT_NOTE_H = 26
COMPACT_GAP = 4
COMPACT_SPACING = 4


def compact_height(row: RowData) -> int:
    h = COMPACT_PAD_Y * 2 + COMPACT_TITLE_H + COMPACT_GAP + COMPACT_META_H
    if row.note:
        h += COMPACT_GAP + COMPACT_NOTE_H
    return h


class CompactList(QListView):
    """详情打开时的紧凑行：标题、标签与"期刊 · 年份"、右侧星级；研究笔记单独一行。"""

    def __init__(self, model: PaperListModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hover_row = -1
        self.paper_model = model
        self.setModel(model)
        self.setModelColumn(0)
        self.setMouseTracking(True)
        self.setSpacing(0)
        self.setUniformItemSizes(False)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(24)
        self.setItemDelegate(CompactDelegate(self))

    def _set_hover(self, row: int) -> None:
        if row != self.hover_row:
            self.hover_row = row
            self.viewport().update()

    def mouseMoveEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        self._set_hover(self.indexAt(e.position().toPoint()).row())
        super().mouseMoveEvent(e)

    def leaveEvent(self, e: Any) -> None:  # noqa: N802
        self._set_hover(-1)
        super().leaveEvent(e)


class CompactDelegate(QStyledItemDelegate):
    def __init__(self, view: CompactList) -> None:
        super().__init__(view)
        self.view = view

    def sizeHint(self, option: QStyleOptionViewItem, index: _Index) -> QSize:  # noqa: N802
        row = index.data(ROW_ROLE)
        h = compact_height(row) if isinstance(row, RowData) else 66
        return QSize(100, h + COMPACT_SPACING)

    def paint(self, p: QPainter, option: QStyleOptionViewItem, index: _Index) -> None:
        row = index.data(ROW_ROLE)
        if not isinstance(row, RowData):
            return
        full = QRectF(option.rect)  # type: ignore[attr-defined]
        rect = QRectF(full.left(), full.top(), full.width(), full.height() - COMPACT_SPACING)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)  # type: ignore[attr-defined]
        if selected or index.row() == self.view.hover_row:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.SEL_BG if selected else ROW_HOVER))
            p.drawRoundedRect(rect, 12, 12)
            if selected:
                p.setClipRect(QRectF(rect.left(), rect.top(), 3, rect.height()))
                p.setBrush(QColor(theme.SEL_BAR))
                p.drawRoundedRect(rect, 12, 12)
                p.setClipping(False)
        inner = rect.adjusted(COMPACT_PAD_X, COMPACT_PAD_Y, -COMPACT_PAD_X, -COMPACT_PAD_Y)
        top = math.floor(inner.top())
        stars_w = stars_width(10.5, 0.5) if row.rating else 0
        right_col = stars_w + 12 if row.rating else 0
        left = inner.left()
        if row.note_basis:
            left = paint_basis_tag(p, left, top, COMPACT_TITLE_H)
        draw_centered_text(
            p,
            QRectF(left, top, inner.right() - right_col - left, COMPACT_TITLE_H),
            row.title,
            title_font(row.title),
            theme.INK,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        if row.rating:
            paint_stars(
                p,
                inner.right() - stars_w,
                top + COMPACT_TITLE_H / 2,
                row.rating,
                10.5,
                gap=0.5,
                show_off=False,
            )
        meta_top = top + COMPACT_TITLE_H + COMPACT_GAP
        x = paint_tags(
            p,
            inner.left(),
            meta_top,
            inner.right() - right_col,
            row.tags,
            self.view.paper_model.tag_styler(),
        )
        jy = " · ".join(x for x in (row.journal, str(row.year) if row.year else "") if x)
        if jy:
            draw_centered_text(
                p,
                QRectF(x, meta_top, inner.right() - right_col - x, COMPACT_META_H),
                jy,
                latin(12),
                theme.INK_2,
                align=Qt.AlignmentFlag.AlignLeft,
            )
        if row.note:
            nt = meta_top + COMPACT_META_H + COMPACT_GAP
            pill = QRectF(inner.left(), nt, inner.width(), COMPACT_NOTE_H)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(NOTE_PILL))
            p.drawRoundedRect(pill, 8, 8)
            draw_centered_text(
                p,
                pill.adjusted(9, 0, -9, 0),
                f"✎ {row.note}",
                theme.font(12.5),
                theme.NOTE_INK,
                align=Qt.AlignmentFlag.AlignLeft,
            )
        p.restore()


class CompactHeader(QWidget):
    """紧凑列头：标题、年份、星级、入库；与全宽列头同样悬停铺色、点击排序。"""

    KEYS: tuple[tuple[str, str], ...] = (
        ("title", "标题"),
        ("year", "年份"),
        ("rating", "星级"),
        ("added", "入库"),
    )

    def __init__(self, model: PaperListModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._model = model
        self.hover = -1
        self.labels = [label for _k, label in self.KEYS]
        self.setFixedHeight(COMPACT_HEADER_H)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        model.sort_changed.connect(lambda *_: self.update())

    def _texts(self) -> list[tuple[str, bool]]:
        return [
            sort_column_label(k, label, self._model)
            for (k, _l), label in zip(self.KEYS, self.labels, strict=True)
        ]

    def cells(self) -> list[QRectF]:
        """各格子：标题格占满剩余宽度，其余按字宽 + 两侧 8px（按带箭头的宽度预留，不跳动）。"""
        widths = [
            math.ceil(text_width(header_font(True), label + " ↓")) + PAD * 2
            for _k, label in self.KEYS[1:]
        ]
        x_right = float(self.width())
        rects: list[QRectF] = []
        for w in reversed(widths):
            rects.insert(0, QRectF(x_right - w, 0, w, self.height()))
            x_right -= w
        return [QRectF(0, 0, x_right, self.height()), *rects]

    def label_rect(self, i: int) -> QRectF:
        c = self.cells()[i]
        return QRectF(c.left() + PAD, 0, c.width() - PAD * 2, self.height() - 1)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.CARD))
        cells = self.cells()
        texts = self._texts()
        for i, c in enumerate(cells):
            last = i == len(cells) - 1
            if i == self.hover:
                p.fillRect(c.adjusted(0, 0, 0 if last else -1, -1), QColor(theme.SEL_BG))
            if not last:
                p.fillRect(QRectF(c.right() - 1, 0, 1, c.height()), QColor(theme.COL_RULE))
            text, on = texts[i]
            color = theme.DEEP_BLUE if i == self.hover else (theme.INK if on else theme.INK_3)
            draw_centered_text(
                p,
                self.label_rect(i),
                text,
                header_font(on),
                color,
                align=Qt.AlignmentFlag.AlignLeft,
            )
        p.fillRect(QRectF(0, self.height() - 1, self.width(), 1), QColor(theme.LINE_2))
        p.end()

    def _cell_at(self, x: float) -> int:
        for i, c in enumerate(self.cells()):
            if c.left() <= x < c.right():
                return i
        return -1

    def mouseMoveEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        hov = self._cell_at(e.position().x())
        if hov != self.hover:
            self.hover = hov
            self.update()

    def enterEvent(self, e: QEnterEvent) -> None:  # noqa: N802
        self.mouseMoveEvent(e)  # type: ignore[arg-type]

    def leaveEvent(self, e: Any) -> None:  # noqa: N802
        self.hover = -1
        self.update()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            i = self._cell_at(e.position().x())
            if i >= 0:
                self._model.click_sort(self.KEYS[i][0])

    def contextMenuEvent(self, e: QContextMenuEvent) -> None:  # noqa: N802
        _sort_menu(self, self._model, e.globalPos())


# ---- 加载中的骨架 ----


class SkeletonRows(QWidget):
    """加载时的骨架占位：几行浅灰条，不动画（低调）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName("正在读取")

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(theme.CARD))
        p.setPen(Qt.PenStyle.NoPen)
        fill = QColor(theme.LINE)
        fill.setAlpha(150)
        y = 12
        widths = (0.72, 0.58, 0.81, 0.47, 0.66, 0.75, 0.52, 0.69)
        i = 0
        while y + ROW_H <= self.height():
            w = self.width() - 2 * PAD
            p.setBrush(fill)
            p.drawRoundedRect(QRectF(PAD, y, w * widths[i % len(widths)], 12), 6, 6)
            p.drawRoundedRect(QRectF(PAD, y + 24, 54, 14), 7, 7)
            p.drawRoundedRect(QRectF(PAD + 62, y + 24, 44, 14), 7, 7)
            p.fillRect(QRectF(0, y + ROW_H - 13, self.width(), 1), QColor(ROW_LINE))
            y += ROW_H
            i += 1
        p.end()


Callback = Callable[[], None]


class EmptyState(QWidget):
    """空库、无结果、出错时列表区显示的两行字（按同一色板的最简版本）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.title = ""
        self.detail = ""
        self.danger = False

    def set_text(self, title: str, detail: str = "", *, danger: bool = False) -> None:
        self.title, self.detail, self.danger = title, detail, danger
        self.setAccessibleName(title)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(theme.CARD))
        mid = round(self.height() * 0.38)
        draw_centered_text(
            p,
            QRectF(0, mid - 14, self.width(), 28),
            self.title,
            theme.font(15, weight=QFont.Weight.DemiBold),
            theme.DANGER if self.danger else theme.INK,
        )
        if self.detail:
            draw_centered_text(
                p,
                QRectF(24, mid + 18, self.width() - 48, 22),
                self.detail,
                theme.font(13),
                theme.INK_2,
            )
        p.end()
