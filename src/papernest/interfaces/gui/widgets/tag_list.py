"""侧栏的标签列表（规格 10c 第 5.1、5.2 节）：色块 + 名 + 篇数；单击筛选，再点取消；
悬停出现"⋯"，点它弹出管理菜单。列表是 QListView + 自绘行，标签再多也流畅。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListView,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.library_data import TagInfo
from papernest.interfaces.gui.widgets.text import draw_centered_text, text_width

ROW_H = 28
TAG_ROLE = Qt.ItemDataRole.UserRole + 1
DOTS_W = 18
NAME_LEFT = 28  # 色块 10 + 9 + 间距 9
NAME_INK = "#3A3934"
COUNT_INK = "#9A978E"
DOTS_BG = "#E6E1D6"
_Index = QModelIndex | QPersistentModelIndex


class TagListModel(QAbstractListModel):
    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self._all: list[TagInfo] = []
        self._shown: list[TagInfo] = []
        self._filter = ""
        self.styler: theme.TagStyleLookup = theme.tag_styler({})

    def set_tags(self, tags: list[TagInfo]) -> None:
        self.beginResetModel()
        self._all = list(tags)
        self.styler = theme.tag_styler({t.name: t.color for t in tags if t.color})
        self._apply()
        self.endResetModel()

    def set_filter(self, text: str) -> None:
        self.beginResetModel()
        self._filter = text.strip().casefold()
        self._apply()
        self.endResetModel()

    def _apply(self) -> None:
        f = self._filter
        self._shown = [t for t in self._all if not f or f in t.name.casefold()]

    def tags(self) -> list[TagInfo]:
        return list(self._all)

    def shown(self) -> list[TagInfo]:
        return list(self._shown)

    def info(self, name: str) -> TagInfo | None:
        return next((t for t in self._all if t.name == name), None)

    def colors(self) -> dict[str, str]:
        return {t.name: t.color for t in self._all if t.color}

    def row_of(self, name: str) -> int:
        return next((i for i, t in enumerate(self._shown) if t.name == name), -1)

    def rowCount(self, parent: _Index = QModelIndex()) -> int:  # noqa: N802, B008
        return 0 if parent.isValid() else len(self._shown)

    def data(self, index: _Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or index.row() >= len(self._shown):
            return None
        t = self._shown[index.row()]
        if role == TAG_ROLE:
            return t
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            return t.name
        if role == Qt.ItemDataRole.ToolTipRole:
            extra = "（待确认）" if t.unreviewed else ""
            return f"{t.name}{extra} · {t.count} 篇"
        return None


def name_font(active: bool) -> QFont:
    return theme.font(13, weight=QFont.Weight.DemiBold if active else QFont.Weight.Normal)


def count_font() -> QFont:
    return theme.font(11.5, kind="latin")


class TagListView(QListView):
    tag_clicked = Signal(str)
    menu_requested = Signal(str, QPoint)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tag_model = TagListModel(self)
        self.setModel(self.tag_model)
        self.active: str | None = None
        self.hover_row = -1
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setStyleSheet("QListView { background: transparent; border: none; }")
        self.setItemDelegate(TagRowDelegate(self))

    def set_active(self, name: str | None) -> None:
        self.active = name
        self.viewport().update()

    def dots_rect(self, row_rect: QRectF) -> QRectF:
        return QRectF(row_rect.right() - 6 - DOTS_W, row_rect.top() + 5, DOTS_W, DOTS_W)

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

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        idx = self.indexAt(e.position().toPoint())
        if e.button() != Qt.MouseButton.LeftButton or not idx.isValid():
            super().mouseReleaseEvent(e)
            return
        t = idx.data(TAG_ROLE)
        assert isinstance(t, TagInfo)
        rect = QRectF(self.visualRect(idx))
        dots = self.dots_rect(rect)
        if dots.adjusted(-3, -3, 3, 3).contains(e.position()):
            self.menu_requested.emit(
                t.name, self.viewport().mapToGlobal(dots.bottomLeft().toPoint())
            )
        else:
            self.tag_clicked.emit(t.name)

    def contextMenuEvent(self, e: Any) -> None:  # noqa: N802
        idx = self.indexAt(e.pos())
        if idx.isValid():
            t = idx.data(TAG_ROLE)
            assert isinstance(t, TagInfo)
            self.menu_requested.emit(t.name, e.globalPos())


class TagRowDelegate(QStyledItemDelegate):
    def __init__(self, view: TagListView) -> None:
        super().__init__(view)
        self.view = view

    def sizeHint(self, option: QStyleOptionViewItem, index: _Index) -> QSize:  # noqa: N802
        return QSize(100, ROW_H)

    def paint(self, p: QPainter, option: QStyleOptionViewItem, index: _Index) -> None:
        t = index.data(TAG_ROLE)
        if not isinstance(t, TagInfo):
            return
        rect = QRectF(option.rect)  # type: ignore[attr-defined]
        active = t.name == self.view.active
        hover = index.row() == self.view.hover_row
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        if active:
            # 白底 + 很淡的投影（设计稿 box-shadow:0 1px 2px）
            p.setBrush(QColor(60, 50, 30, 20))
            p.drawRoundedRect(rect.adjusted(0, 1, 0, 1), 8, 8)
            p.setBrush(QColor(theme.CARD))
            p.drawRoundedRect(rect, 8, 8)
        elif hover:
            p.setBrush(QColor(255, 255, 255, 179))
            p.drawRoundedRect(rect, 8, 8)
        style = self.view.tag_model.styler(t.name)
        p.setBrush(QColor(style.dot))
        p.drawRoundedRect(QRectF(rect.left() + 10, rect.center().y() - 4.5, 9, 9), 3, 3)
        right = rect.right() - 10
        if hover:
            dots = self.view.dots_rect(rect)
            p.setBrush(QColor(DOTS_BG))
            p.drawRoundedRect(dots, 5, 5)
            # 三个点自己画：Inter 没有"⋯"，回退字形高低不一
            p.setBrush(QColor(theme.INK_NAV))
            c = dots.center()
            for dx in (-4.0, 0.0, 4.0):
                p.drawEllipse(QRectF(c.x() + dx - 1.2, c.y() - 1.2, 2.4, 2.4))
            right = dots.left() - 6
        count = str(t.count)
        cf = count_font()
        cw = text_width(cf, count)
        draw_centered_text(
            p,
            QRectF(right - cw, rect.top(), cw, rect.height()),
            count,
            cf,
            COUNT_INK,
            align=Qt.AlignmentFlag.AlignRight,
        )
        name_left = rect.left() + NAME_LEFT
        draw_centered_text(
            p,
            QRectF(name_left, rect.top(), right - cw - 6 - name_left, rect.height()),
            t.name,
            name_font(active),
            theme.INK if active else NAME_INK,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        p.restore()
