"""收件页的自绘控件（规格 10c 第 5.3 节，第 4 段约定）：类型色块 `KindBadge`、侧栏分类行、
收件列表（QListView + 委托）、"添加文献"条。文字一律按墨迹居中（第 3.3 节）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QPointF,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QFont,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLineEdit,
    QListView,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.inbox_data import CATEGORIES, KIND_LABEL, InboxRow, relative_time
from papernest.interfaces.gui.library_data import has_cjk
from papernest.interfaces.gui.widgets.buttons import ActionButton
from papernest.interfaces.gui.widgets.chips import paint_tags
from papernest.interfaces.gui.widgets.icons import paint_icon
from papernest.interfaces.gui.widgets.text import draw_centered_text, text_width

_Index = QModelIndex | QPersistentModelIndex

# ---- 类型色块 ----

BADGE_H = 20
BADGE_PAD = 8


@dataclass(frozen=True)
class BadgeStyle:
    bg: str
    fg: str
    border: str | None = None


KIND_STYLE: dict[str, BadgeStyle] = {
    "new": BadgeStyle("#E3EEFA", "#2C5A86"),
    "review": BadgeStyle("#FBE4DA", "#9A4A2C"),
    "hit": BadgeStyle("#DCEFE9", "#2D6655"),
    "want": BadgeStyle("#F6ECD2", "#7F6420"),
    "error": BadgeStyle("#F6DCDC", "#A33A3A"),
}
SUB_STYLE = BadgeStyle("#FFFFFF", "#9A4A2C", "#F0C9B8")
# 侧栏分类的色块
CATEGORY_DOT = {
    "all": theme.INK,
    "new": "#9CC3E6",
    "review": "#E8A088",
    "hit": "#7CC0AA",
    "want": "#D8BD70",
    "error": "#D98B8B",
}


def badge_font() -> QFont:
    return theme.font(11, weight=QFont.Weight.DemiBold)


def badge_width(text: str) -> int:
    return round(text_width(badge_font(), text)) + BADGE_PAD * 2


def paint_badge(p: QPainter, rect: QRectF, text: str, style: BadgeStyle) -> None:
    """圆角 6 的小色块；rect 上沿须在整像素。"""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if style.border:
        p.setPen(QPen(QColor(style.border), 1))
        r = rect.adjusted(0.5, 0.5, -0.5, -0.5)
    else:
        p.setPen(Qt.PenStyle.NoPen)
        r = rect
    p.setBrush(QColor(style.bg))
    p.drawRoundedRect(r, 6, 6)
    draw_centered_text(p, rect, text, badge_font(), style.fg)
    p.restore()


class KindBadge(QWidget):
    """详情头部的类型色块（kind 或子类型）。"""

    def __init__(self, text: str, style: BadgeStyle, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.label = text
        self.style_ = style
        self.setFixedSize(badge_width(text), BADGE_H)
        self.setAccessibleName(text)

    @classmethod
    def for_kind(cls, kind: str) -> KindBadge:
        return cls(KIND_LABEL[kind], KIND_STYLE[kind])

    @classmethod
    def sub(cls, text: str) -> KindBadge:
        return cls(text, SUB_STYLE)

    def label_rect(self) -> QRectF:
        return QRectF(self.rect())

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        paint_badge(p, QRectF(self.rect()), self.label, self.style_)
        p.end()


# ---- 侧栏分类 ----

CAT_H = 30
DOTS_W = 18


class CategoryRows(QWidget):
    """全部 / 新入库 / 待审核 / 查新 / 待下载 / 入库失败，带计数；"查新"悬停出"⋯"。"""

    category_clicked = Signal(str)
    menu_requested = Signal(str, QPoint)
    MENU_KEYS = ("hit",)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.active = "all"
        self.counts: dict[str, int] = {}
        self.hover = -1
        self.setMouseTracking(True)
        self.setFixedHeight(CAT_H * len(CATEGORIES) + 2 * (len(CATEGORIES) - 1))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_counts(self, counts: dict[str, int]) -> None:
        self.counts = dict(counts)
        self.update()

    def set_active(self, key: str) -> None:
        self.active = key
        self.update()

    def row_rect(self, i: int) -> QRectF:
        return QRectF(0, i * (CAT_H + 2), self.width(), CAT_H)

    def dots_rect(self, i: int) -> QRectF:
        r = self.row_rect(i)
        return QRectF(r.right() - 6 - DOTS_W, r.top() + 6, DOTS_W, DOTS_W)

    def label_rect(self, key: str) -> QRectF:
        i = next(i for i, (k, _n) in enumerate(CATEGORIES) if k == key)
        r = self.row_rect(i)
        return QRectF(r.left() + 28, r.top(), 90, r.height())

    def index_of(self, key: str) -> int:
        return next(i for i, (k, _n) in enumerate(CATEGORIES) if k == key)

    def _row_at(self, pos: QPointF) -> int:
        for i in range(len(CATEGORIES)):
            if self.row_rect(i).contains(pos):
                return i
        return -1

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for i, (key, name) in enumerate(CATEGORIES):
            rect = self.row_rect(i)
            active = key == self.active
            p.setPen(Qt.PenStyle.NoPen)
            if active:
                p.setBrush(QColor(60, 50, 30, 20))
                p.drawRoundedRect(rect.adjusted(0, 1, 0, 1), 8, 8)
                p.setBrush(QColor(theme.CARD))
                p.drawRoundedRect(rect, 8, 8)
            elif i == self.hover:
                p.setBrush(QColor(255, 255, 255, 179))
                p.drawRoundedRect(rect, 8, 8)
            p.setBrush(QColor(CATEGORY_DOT[key]))
            p.drawRoundedRect(QRectF(rect.left() + 10, rect.center().y() - 4.5, 9, 9), 3, 3)
            right = rect.right() - 10
            if i == self.hover and key in self.MENU_KEYS:
                dots = self.dots_rect(i)
                p.setBrush(QColor("#E6E1D6"))
                p.drawRoundedRect(dots, 5, 5)
                p.setBrush(QColor(theme.INK_NAV))
                c = dots.center()
                for dx in (-4.0, 0.0, 4.0):
                    p.drawEllipse(QRectF(c.x() + dx - 1.2, c.y() - 1.2, 2.4, 2.4))
                right = dots.left() - 6
            n = self.counts.get(key, 0)
            cf = theme.font(11.5, kind="latin")
            cw = text_width(cf, str(n))
            draw_centered_text(
                p,
                QRectF(right - cw, rect.top(), cw, rect.height()),
                str(n),
                cf,
                "#9A978E",
                align=Qt.AlignmentFlag.AlignRight,
            )
            draw_centered_text(
                p,
                QRectF(rect.left() + 28, rect.top(), right - cw - 34 - rect.left(), rect.height()),
                name,
                theme.font(13, weight=QFont.Weight.DemiBold if active else QFont.Weight.Normal),
                theme.INK if active else "#3A3934",
                align=Qt.AlignmentFlag.AlignLeft,
            )
        p.end()

    def mouseMoveEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        row = self._row_at(e.position())
        if row != self.hover:
            self.hover = row
            self.update()

    def leaveEvent(self, e: Any) -> None:  # noqa: N802
        self.hover = -1
        self.update()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        row = self._row_at(e.position())
        if row < 0:
            return
        key = CATEGORIES[row][0]
        if e.button() == Qt.MouseButton.RightButton and key in self.MENU_KEYS:
            self.menu_requested.emit(key, e.globalPosition().toPoint())
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        dots = self.dots_rect(row)
        if key in self.MENU_KEYS and dots.adjusted(-3, -3, 3, 3).contains(e.position()):
            self.menu_requested.emit(key, self.mapToGlobal(dots.bottomLeft().toPoint()))
            return
        self.category_clicked.emit(key)


# ---- 收件列表 ----

ROW_H = 64
ROW_ROLE = Qt.ItemDataRole.UserRole + 1
ROW_HOVER = "#F7F5F0"
SOURCE_INK = "#8A877E"


class InboxModel(QAbstractListModel):
    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self._rows: list[InboxRow] = []
        self.styler: theme.TagStyleLookup = theme.tag_styler({})

    def set_rows(self, rows: list[InboxRow], styler: theme.TagStyleLookup | None = None) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        if styler is not None:
            self.styler = styler
        self.endResetModel()

    def rows(self) -> list[InboxRow]:
        return list(self._rows)

    def row_data(self, row: int) -> InboxRow | None:
        return self._rows[row] if 0 <= row < len(self._rows) else None

    def row_of(self, ident: tuple[str, str]) -> int:
        return next((i for i, r in enumerate(self._rows) if r.ident == ident), -1)

    def rowCount(self, parent: _Index = QModelIndex()) -> int:  # noqa: N802, B008
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index: _Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        r = self._rows[index.row()]
        if role == ROW_ROLE:
            return r
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            return f"{KIND_LABEL.get(r.kind, r.kind)}：{r.title}"
        if role == Qt.ItemDataRole.ToolTipRole:
            return r.title
        return None


def title_font(title: str) -> QFont:
    return theme.font(14, weight=QFont.Weight.Medium, kind="cjk" if has_cjk(title) else "latin")


class InboxDelegate(QStyledItemDelegate):
    def __init__(self, view: InboxListView) -> None:
        super().__init__(view)
        self.view = view

    def sizeHint(self, option: QStyleOptionViewItem, index: _Index) -> QSize:  # noqa: N802
        return QSize(100, ROW_H)

    def paint(self, p: QPainter, option: QStyleOptionViewItem, index: _Index) -> None:
        r = index.data(ROW_ROLE)
        if not isinstance(r, InboxRow):
            return
        rect = QRectF(option.rect).adjusted(0, 1, 0, -1)  # type: ignore[attr-defined]
        selected = bool(option.state & QStyle.StateFlag.State_Selected)  # type: ignore[attr-defined]
        hover = index.row() == self.view.hover_row
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if selected or hover:
            path = QPainterPath()
            path.addRoundedRect(rect, 12, 12)
            p.setClipPath(path)
            p.fillRect(rect, QColor(theme.SEL_BG if selected else ROW_HOVER))
            if selected:
                p.fillRect(QRectF(rect.left(), rect.top(), 3, rect.height()), QColor(theme.SEL_BAR))
            p.setClipping(False)
        left = rect.left() + 12
        right = rect.right() - 12
        # 右上：相对时间
        when = relative_time(r.when)
        tf = theme.font(12)
        tw = text_width(tf, when)
        draw_centered_text(
            p,
            QRectF(right - tw, rect.top() + 9, tw, 22),
            when,
            tf,
            theme.INK_2,
            align=Qt.AlignmentFlag.AlignRight,
        )
        # 第一行：标题
        draw_centered_text(
            p,
            QRectF(left, rect.top() + 9, right - tw - 12 - left, 22),
            r.title,
            title_font(r.title),
            theme.INK,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        # 第二行：类型色块、子类型、标签、来源
        y = round(rect.top() + 35)
        x = left
        label = KIND_LABEL.get(r.kind, r.kind)
        w = badge_width(label)
        paint_badge(p, QRectF(x, y, w, BADGE_H), label, KIND_STYLE.get(r.kind, SUB_STYLE))
        x += w + 6
        if r.sub_kind:
            w = badge_width(r.sub_kind)
            if x + w < right:
                paint_badge(p, QRectF(x, y, w, BADGE_H), r.sub_kind, SUB_STYLE)
                x += w + 6
        if r.tags:
            x = paint_tags(p, x, y, right, r.tags, self.view.inbox_model.styler)
        if r.source and x < right - 20:
            draw_centered_text(
                p,
                QRectF(x, y, right - x, BADGE_H),
                r.source,
                theme.font(12),
                SOURCE_INK,
                align=Qt.AlignmentFlag.AlignLeft,
            )
        p.restore()


class InboxListView(QListView):
    current_row_changed = Signal(object)  # InboxRow | None
    selection_changed = Signal()  # 多选变了（批量面板用）
    escape_pressed = Signal()
    collapse_requested = Signal()  # 单选时按 Esc：收起右侧详情

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.inbox_model = InboxModel(self)
        self.setModel(self.inbox_model)
        self.hover_row = -1
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        # Ctrl/Shift 点选多条、Ctrl+A 全选（10c 第 7 段验收用户要求）
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setItemDelegate(InboxDelegate(self))
        self.setSpacing(0)
        self.selectionModel().currentChanged.connect(self._current)
        self.selectionModel().selectionChanged.connect(lambda *_: self.selection_changed.emit())

    def _current(self, cur: QModelIndex, _prev: QModelIndex) -> None:
        self.current_row_changed.emit(self.inbox_model.row_data(cur.row()))

    def select_ident(self, ident: tuple[str, str] | None) -> bool:
        row = self.inbox_model.row_of(ident) if ident is not None else -1
        if row < 0:
            self.selectionModel().clearCurrentIndex()
            self.clearSelection()
            return False
        idx = self.inbox_model.index(row, 0)
        self.setCurrentIndex(idx)
        self.scrollTo(idx)
        return True

    def current_row(self) -> InboxRow | None:
        return self.inbox_model.row_data(self.currentIndex().row())

    def selected_rows(self) -> list[InboxRow]:
        rows = sorted(i.row() for i in self.selectionModel().selectedRows())
        return [r for r in (self.inbox_model.row_data(i) for i in rows) if r is not None]

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        if e.key() == Qt.Key.Key_Escape:
            if len(self.selectionModel().selectedRows()) > 1:
                self.escape_pressed.emit()
            else:
                self.collapse_requested.emit()
            return
        super().keyPressEvent(e)

    def mouseMoveEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        row = self.indexAt(e.position().toPoint()).row()
        if row != self.hover_row:
            self.hover_row = row
            self.viewport().update()
        super().mouseMoveEvent(e)

    def leaveEvent(self, e: Any) -> None:  # noqa: N802
        self.hover_row = -1
        self.viewport().update()
        super().leaveEvent(e)


# ---- 添加文献条 ----

ADD_H = 58
ICON_W = 46  # 窄时只留图标：图标右缘 46 之后再空 12（spacer 后不加布局间距）
PASTE_MIN_W = 140
TEXT_W = 230  # 自绘的图标与"添加文献/拖入…"两行字占的宽度
ADD_TITLE = "添加文献"
ADD_HINT = "拖入 PDF 或题录文件"
PASTE_HINT = "粘贴 DOI 或网址，回车添加"


def _drop_files(e: QDropEvent | QDragEnterEvent) -> list[Path]:
    md = e.mimeData()
    if not md.hasUrls():
        return []
    return [Path(u.toLocalFile()) for u in md.urls() if u.isLocalFile() and u.toLocalFile()]


def _drop_text(e: QDropEvent | QDragEnterEvent) -> str:
    md = e.mimeData()
    if md.hasUrls():
        web = [u.toString() for u in md.urls() if not u.isLocalFile()]
        if web:
            return "\n".join(web)
    return md.text() if md.hasText() else ""


class PasteEdit(QLineEdit):
    """粘贴框：有焦点时回车归它，不让页面的 Enter 快捷键（主操作）抢走。"""

    def event(self, e: QEvent) -> bool:
        if (
            e.type() == QEvent.Type.ShortcutOverride
            and isinstance(e, QKeyEvent)
            and e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape)
        ):
            e.accept()
            return True
        return super().event(e)


class AddBar(QWidget):
    """虚线框 + 上传图标 + 两行字 + "选择文件"；文件与文字（DOI、网址）都可以拖进来。"""

    files_dropped = Signal(list)  # list[Path]
    text_dropped = Signal(str)
    choose_clicked = Signal()
    refs_clicked = Signal()  # "导入题录…"：选 .ris/.bib/.txt

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(ADD_H)
        self.setAcceptDrops(True)
        self.drag_on = False
        self.setToolTip("拖入 PDF；Ctrl+V 粘贴 DOI 或网址")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 12, 0)
        lay.setSpacing(8)
        lay.addSpacing(TEXT_W)  # 左侧图标与两行字是自绘的；窄时只留图标（resizeEvent）
        lead = lay.itemAt(0)
        self._lead = lead.spacerItem() if lead is not None else None
        self.compact = False
        # 常驻输入框：让人一眼看出这里能粘贴（以前只能 Ctrl+V 或拖文字，没人发现）
        self.paste_edit = PasteEdit()
        self.paste_edit.setPlaceholderText(PASTE_HINT)
        self.paste_edit.setFixedHeight(34)
        self.paste_edit.setMinimumWidth(PASTE_MIN_W)
        self.paste_edit.setClearButtonEnabled(True)
        self.paste_edit.setStyleSheet(
            f"QLineEdit {{ background: {theme.CARD}; border: 1px solid {theme.LINE};"
            f" border-radius: 12px; padding: 0 12px; font-size: 13px; }}"
            f"QLineEdit:focus {{ border-color: {theme.PRIMARY}; }}"
        )
        self.paste_edit.returnPressed.connect(self._submit_paste)
        lay.addWidget(self.paste_edit, 1)
        self.choose_refs = ActionButton("导入题录…")
        self.choose_refs.setToolTip("导入 RIS、BibTeX 题录文件（只存题录，不要 PDF）")
        self.choose_refs.clicked.connect(self.refs_clicked)
        lay.addWidget(self.choose_refs)
        self.choose = ActionButton("选择文件")
        self.choose.clicked.connect(self.choose_clicked)
        lay.addWidget(self.choose)

    def full_width(self) -> int:
        """两行字、输入框与两个按钮都放得下所需的宽度；窄于它就收起两行字。"""
        buttons = self.choose_refs.minimumWidth() + self.choose.minimumWidth()
        return 12 + TEXT_W + 8 + PASTE_MIN_W + 8 + buttons + 8 + 12

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        # 详情栏打开后列表栏变窄，自绘的两行字会压到输入框上：收起字、只留图标
        compact = self.width() < self.full_width()
        if compact != self.compact or self._lead is None:
            self.compact = compact
            if self._lead is not None:
                self._lead.changeSize(ICON_W if compact else TEXT_W, 0)
                lay = self.layout()
                if lay is not None:
                    lay.invalidate()
            self.update()
        super().resizeEvent(event)

    def _submit_paste(self) -> None:
        text = self.paste_edit.text().strip()
        if text:
            self.paste_edit.clear()
            self.text_dropped.emit(text)

    def title_rect(self) -> QRectF:
        return QRectF(58, ADD_H / 2 - 18, 220, 18)

    def hint_rect(self) -> QRectF:
        return QRectF(58, ADD_H / 2 + 1, TEXT_W - 58, 18)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        pen = QPen(QColor(theme.PRIMARY if self.drag_on else "#CFC9BC"), 1.5)
        if not self.drag_on:
            pen.setStyle(Qt.PenStyle.CustomDashLine)
            pen.setDashPattern([4, 3])
        p.setPen(pen)
        p.setBrush(QColor(theme.SEL_BG if self.drag_on else theme.PANEL))
        p.drawRoundedRect(r, theme.R_CARD, theme.R_CARD)
        icon = QRectF(12, (ADD_H - 34) / 2, 34, 34)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.NAV_ON_BG))
        p.drawRoundedRect(icon, 10, 10)
        paint_icon(p, QRectF(icon.left() + 8.5, icon.top() + 8.5, 17, 17), "up", theme.DEEP_BLUE)
        if self.compact:
            p.end()
            return
        draw_centered_text(
            p,
            self.title_rect(),
            ADD_TITLE,
            theme.font(13, weight=QFont.Weight.DemiBold),
            theme.INK,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        draw_centered_text(
            p,
            self.hint_rect(),
            ADD_HINT,
            theme.font(13),
            theme.INK_2,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        p.end()

    def _set_drag(self, on: bool) -> None:
        self.drag_on = on
        self.update()

    def dragEnterEvent(self, e: QDragEnterEvent) -> None:  # noqa: N802
        if _drop_files(e) or _drop_text(e).strip():
            e.acceptProposedAction()
            self._set_drag(True)
        else:
            e.ignore()

    def dragLeaveEvent(self, e: QDragLeaveEvent) -> None:  # noqa: N802
        self._set_drag(False)

    def dropEvent(self, e: QDropEvent) -> None:  # noqa: N802
        self._set_drag(False)
        files = _drop_files(e)
        if files:
            self.files_dropped.emit(files)
        else:
            text = _drop_text(e).strip()
            if text:
                self.text_dropped.emit(text)
        e.acceptProposedAction()
