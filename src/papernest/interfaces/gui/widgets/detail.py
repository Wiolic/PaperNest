"""文献详情（规格 10c 第 5.2 节）：标签（可删、"+ 标签"）→ 标题 → 元数据 → 星级（可点）+
按钮行 → 结论块 → 研究笔记块（可编辑）→ 事实四格 → 其余小节。

本控件只管显示与发信号；写库（排队、plan → apply）由文献页做。
"""

from __future__ import annotations

import math
from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QEnterEvent,
    QFont,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.library_data import BASIS_BANNER, DetailData
from papernest.interfaces.gui.widgets.buttons import ActionButton
from papernest.interfaces.gui.widgets.chips import AddTagChip, StarRating, TagChip
from papernest.interfaces.gui.widgets.common import LinkLine, TextLine
from papernest.interfaces.gui.widgets.markdown import MarkdownView
from papernest.interfaces.gui.widgets.text import draw_centered_text, text_width

RN_PLACEHOLDER = "写点自己的想法…"
# 详情右上角"固定"与 × 占的宽度：各面板头部右侧留出这么多，免得被压住
CORNER_RESERVE = 96
EDIT_HINT = "Ctrl+Enter 保存 · Esc 放弃"


def paint_gradient(p: QPainter, rect: QRectF, radius: float, mid: float = 0.55) -> None:
    """结论块与详情头的渐变：左上陶土浅底 → 右下浅蓝（规格 3.1）。"""
    g = QLinearGradient(rect.topLeft(), rect.bottomRight())
    a, b, c = theme.KEY_GRADIENT
    g.setColorAt(0, QColor(a))
    g.setColorAt(mid, QColor(b))
    g.setColorAt(1, QColor(c))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(g)
    if radius:
        p.drawRoundedRect(rect, radius, radius)
    else:
        p.drawRect(rect)


class FlowLayout(QLayout):
    """从左到右排、放不下换行（标签行用）。"""

    def __init__(self, parent: QWidget | None = None, spacing: int = 6) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802
        self._items.append(item)
        self.invalidate()  # 尺寸没变时 Qt 不会重排，新加的控件会叠在 (0,0)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, i: int) -> QLayoutItem | None:  # noqa: N802
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i: int) -> QLayoutItem | None:  # noqa: N802
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do(rect, apply=True)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        return s

    def _do(self, outer: QRect, *, apply: bool) -> int:
        rect = outer.marginsRemoved(self.contentsMargins())
        x, y, line_h = rect.x(), rect.y(), 0
        for it in self._items:
            hint = it.sizeHint()
            if x + hint.width() > rect.right() + 1 and line_h > 0:
                x = rect.x()
                y += line_h + self._spacing
                line_h = 0
            if apply:
                it.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y()

    def clear(self) -> None:
        while self._items:
            it = self._items.pop()
            w = it.widget()
            if w is not None:
                w.deleteLater()
        self.invalidate()


class _Band(QWidget):
    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_gradient(p, QRectF(self.rect()), 0)
        p.end()


class KeyBlock(QWidget):
    """结论块：渐变圆角底，15px 中粗字。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 15, 18, 15)
        self.view = MarkdownView(size=15, line_height=170, weight=QFont.Weight.Medium)
        lay.addWidget(self.view)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_gradient(p, QRectF(self.rect()), theme.R_CARD, mid=0.45)
        p.end()


class NoteEditor(QPlainTextEdit):
    """研究笔记编辑器：Ctrl+Enter 保存、Esc 放弃（抢在页面的 Esc 快捷键之前）。"""

    save = Signal()
    cancel = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setTabChangesFocus(True)
        self.setStyleSheet(
            f"QPlainTextEdit {{ background: {theme.CARD}; border: 1px solid {theme.NOTE_LINE};"
            f" border-radius: 9px; padding: 6px 8px; {theme.qss_font(theme.font(14))} }}"
            f"QPlainTextEdit:focus {{ border-color: {theme.NOTE_INK}; }}"
        )
        self.setMinimumHeight(120)

    @staticmethod
    def _is_save(e: QKeyEvent) -> bool:
        return e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and bool(
            e.modifiers() & Qt.KeyboardModifier.ControlModifier
        )

    def event(self, e: QEvent) -> bool:
        if e.type() == QEvent.Type.ShortcutOverride:
            assert isinstance(e, QKeyEvent)
            if e.key() == Qt.Key.Key_Escape or self._is_save(e):
                e.accept()
                return True
        return super().event(e)

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        if self._is_save(e):
            self.save.emit()
            return
        if e.key() == Qt.Key.Key_Escape:
            self.cancel.emit()
            return
        super().keyPressEvent(e)


class _ClickLine(TextLine):
    clicked = Signal()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()


class NoteBlock(QWidget):
    """研究笔记块：1.5px 虚线框、浅陶底；标题行右侧"日期 · 编辑"。点"编辑"或占位进入多行编辑。"""

    save_requested = Signal(str)
    editing_changed = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = ""
        self._editing = False
        self._saving = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 13, 16, 10)
        lay.setSpacing(6)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(4)
        self.heading = TextLine(
            "研究笔记", theme.font(12, weight=QFont.Weight.DemiBold), theme.NOTE_INK, height=18
        )
        self.date = TextLine(
            "", theme.font(12), theme.INK_2, height=18, align=Qt.AlignmentFlag.AlignRight
        )
        self.edit_link = LinkLine("编辑")
        self.edit_link.setToolTip("编辑研究笔记")
        self.edit_link.clicked.connect(self.start_edit)
        head.addWidget(self.heading, 1)
        head.addWidget(self.date)
        head.addWidget(self.edit_link)
        lay.addLayout(head)
        self.view = MarkdownView(size=14, line_height=170)
        self.placeholder = _ClickLine(RN_PLACEHOLDER, theme.font(14), theme.INK_3, height=24)
        self.placeholder.setCursor(Qt.CursorShape.IBeamCursor)
        self.placeholder.clicked.connect(self.start_edit)
        lay.addWidget(self.view)
        lay.addWidget(self.placeholder)

        self.editor = NoteEditor()
        self.editor.save.connect(self.request_save)
        self.editor.cancel.connect(self.cancel_edit)
        lay.addWidget(self.editor)
        self.edit_bar = QWidget()
        bar = QHBoxLayout(self.edit_bar)
        bar.setContentsMargins(0, 2, 0, 2)
        bar.setSpacing(6)
        self.hint = TextLine(EDIT_HINT, theme.font(11.5), theme.INK_3, height=26)
        self.cancel_btn = ActionButton("放弃")
        self.save_btn = ActionButton("保存", primary=True)
        self.cancel_btn.clicked.connect(self.cancel_edit)
        self.save_btn.clicked.connect(self.request_save)
        bar.addWidget(self.hint, 1)
        bar.addWidget(self.cancel_btn)
        bar.addWidget(self.save_btn)
        lay.addWidget(self.edit_bar)
        self.warning = QLabel()
        self.warning.setTextFormat(Qt.TextFormat.PlainText)
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet(
            f"color: {theme.NOTE_INK}; background: transparent; {theme.qss_font(theme.font(12))}"
        )
        lay.addWidget(self.warning)
        self._sync()

    # ---- 显示 ----

    def text(self) -> str:
        return self._text

    def set_note(self, text: str, date: str) -> None:
        self._text = text
        if not text.strip():
            self.view.set_markdown("")
        else:
            self.view.set_markdown(text)
        self.date.set_text(f"{date} ·" if date else "")
        self._sync()

    def show_warnings(self, warnings: list[str]) -> None:
        self.warning.setText("\n".join(warnings))
        self.warning.setVisible(bool(warnings))

    def _sync(self) -> None:
        editing = self._editing
        empty = not self._text.strip()
        self.view.setVisible(not editing and not empty)
        self.placeholder.setVisible(not editing and empty)
        self.editor.setVisible(editing)
        self.edit_bar.setVisible(editing)
        self.edit_link.setVisible(not editing)
        self.date.setVisible(bool(self.date.text()) and not editing)
        if not self.warning.text():
            self.warning.setVisible(False)
        self.save_btn.setEnabled(not self._saving)
        self.cancel_btn.setEnabled(not self._saving)
        self.editor.setReadOnly(self._saving)

    # ---- 编辑 ----

    def is_editing(self) -> bool:
        return self._editing

    def is_dirty(self) -> bool:
        return self._editing and self.editor.toPlainText().strip() != self._text.strip()

    def editor_text(self) -> str:
        return self.editor.toPlainText()

    def start_edit(self) -> None:
        if self._editing:
            self.editor.setFocus()
            return
        self._editing = True
        self._saving = False
        self.editor.setPlainText(self._text)
        self.show_warnings([])
        self._sync()
        cur = self.editor.textCursor()
        cur.movePosition(cur.MoveOperation.End)
        self.editor.setTextCursor(cur)
        self.editor.setFocus()
        self.editing_changed.emit(True)

    def cancel_edit(self) -> None:
        if not self._editing or self._saving:
            return
        self._editing = False
        self._sync()
        self.editing_changed.emit(False)

    def request_save(self) -> None:
        if not self._editing or self._saving:
            return
        self._saving = True
        self._sync()
        self.save_requested.emit(self.editor.toPlainText())

    def save_finished(self, ok: bool) -> None:
        """页面写完后调：成功收起编辑器；失败留在编辑状态，内容不丢。"""
        self._saving = False
        if ok:
            self._editing = False
            self.editing_changed.emit(False)
        self._sync()

    def reset(self) -> None:
        """换一篇时：丢掉编辑状态与警告（未保存的修改由页面先问过）。"""
        was = self._editing
        self._editing = False
        self._saving = False
        self.show_warnings([])
        self._sync()
        if was:
            self.editing_changed.emit(False)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(theme.NOTE_LINE), 1.5, Qt.PenStyle.CustomDashLine)
        pen.setDashPattern([3.0, 2.5])
        p.setPen(pen)
        p.setBrush(QColor(theme.NOTE_BG))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75), 14, 14)
        p.end()


class FactCell(QWidget):
    def __init__(self, label: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 7)
        lay.setSpacing(1)
        self.label = TextLine(label, theme.font(11), theme.INK_2, height=16)
        self.value = QLabel()
        self.value.setTextFormat(Qt.TextFormat.PlainText)
        self.value.setWordWrap(True)
        self.value.setStyleSheet(
            f"color: {theme.INK}; background: transparent; {theme.qss_font(theme.font(12))}"
        )
        lay.addWidget(self.label)
        lay.addWidget(self.value)
        lay.addStretch(1)

    def set_value(self, text: str) -> None:
        self.value.setText(text)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.PANEL))
        p.drawRoundedRect(QRectF(self.rect()), 10, 10)
        p.end()


class ToolChip(QWidget):
    """详情右上角的小按钮（固定、×）：28px 高，半透明白底。"""

    clicked = Signal()

    def __init__(self, text: str, *, square: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.label = text
        self._on = False
        self._hover = False
        self._square = square
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(28)
        self.setAccessibleName(text)
        self._fit()

    def chip_font(self) -> QFont:
        if self._square:
            return theme.font(16, kind="latin")
        return theme.font(12, weight=QFont.Weight.DemiBold if self._on else QFont.Weight.Normal)

    def _fit(self) -> None:
        if self._square:
            self.setFixedWidth(28)
        else:
            self.setFixedWidth(math.ceil(text_width(self.chip_font(), self.label)) + 20)

    def set_text(self, text: str) -> None:
        self.label = text
        self.setAccessibleName(text)
        self._fit()
        self.update()

    def is_on(self) -> bool:
        return self._on

    def set_on(self, on: bool) -> None:
        self._on = on
        self._fit()
        self.update()

    def label_rect(self) -> QRectF:
        return QRectF(self.rect())

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self._on:
            bg, line, ink = QColor(theme.NAV_ON_BG), theme.PRIMARY, theme.DEEP_BLUE
        else:
            bg = QColor(255, 255, 255, 235 if self._hover else 191)
            line, ink = theme.LINE_2, theme.INK if self._hover else theme.INK_2
        p.setPen(QPen(QColor(line), 1))
        p.setBrush(bg)
        p.drawRoundedRect(r, 8, 8)
        if self._square:
            # × 用两笔画出，免得字体里的 × 偏上偏下
            c = QRectF(self.rect()).center()
            pen = QPen(QColor(ink), 1.5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            d = 4.5
            p.drawLine(QPointF(c.x() - d, c.y() - d), QPointF(c.x() + d, c.y() + d))
            p.drawLine(QPointF(c.x() - d, c.y() + d), QPointF(c.x() + d, c.y() - d))
        else:
            draw_centered_text(p, QRectF(self.rect()), self.label, self.chip_font(), ink)
        p.end()

    def enterEvent(self, event: QEnterEvent) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, event: object) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()


class CornerTools(QObject):
    """详情右上角的"固定"与 ×（文献页详情、收件页整块详情共用）。

    两个按钮直接挂在宿主控件上，宿主改尺寸时跟着贴右上角。
    """

    close_requested = Signal()
    pin_toggled = Signal(bool)

    def __init__(self, host: QWidget) -> None:
        super().__init__(host)
        self.host = host
        self.pin = ToolChip("固定", parent=host)
        self.pin.clicked.connect(self.toggle_pin)
        self.close_btn = ToolChip("×", square=True, parent=host)
        self.close_btn.setToolTip("收起（Esc）")
        self.close_btn.clicked.connect(self.close_requested)
        self.set_pinned(False)
        host.installEventFilter(self)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj is self.host and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.place()
        return False

    def place(self) -> None:
        x = self.host.width() - 14 - self.close_btn.width()
        self.close_btn.move(x, 12)
        self.pin.move(x - 6 - self.pin.width(), 12)
        self.pin.raise_()
        self.close_btn.raise_()

    def set_visible(self, on: bool) -> None:
        self.pin.setVisible(on)
        self.close_btn.setVisible(on)

    def is_pinned(self) -> bool:
        return self.pin.is_on()

    def set_pinned(self, on: bool) -> None:
        self.pin.set_on(on)
        self.pin.set_text("已固定" if on else "固定")
        self.pin.setToolTip("取消固定" if on else "固定详情：常驻右侧，点哪条显示哪条")
        self.place()

    def toggle_pin(self) -> None:
        self.set_pinned(not self.is_pinned())
        self.pin_toggled.emit(self.is_pinned())


def _wrap_label(font: QFont, color: str) -> QLabel:
    lab = QLabel()
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(True)
    lab.setStyleSheet(f"color: {color}; background: transparent; {theme.qss_font(font)}")
    lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    lab.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    return lab


class BasisBanner(QFrame):
    """笔记来历横幅（规格 10e 第 8 节）：主题色浅底；已有 PDF 时右侧有"按全文重写笔记"。"""

    rewrite_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("basis-banner")
        self.setStyleSheet(
            f"#basis-banner {{ background: {theme.SEL_BG}; border: 1px solid #D3E4F4;"
            f" border-radius: 10px; }}"
        )
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 0, 8, 0)
        row.setSpacing(10)
        self.text_line = TextLine(
            "", theme.font(13, weight=QFont.Weight.DemiBold), theme.DEEP_BLUE, height=42
        )
        row.addWidget(self.text_line, 1)
        self.rewrite_btn = ActionButton("按全文重写笔记")
        self.rewrite_btn.clicked.connect(self.rewrite_clicked)
        row.addWidget(self.rewrite_btn)
        self.setVisible(False)

    def set_basis(self, basis: str | None, *, has_main: bool) -> None:
        text = BASIS_BANNER.get(basis or "", "")
        self.setVisible(bool(text))
        self.text_line.set_text(text)
        self.rewrite_btn.setVisible(bool(text) and has_main)


class DetailPanel(QWidget):
    """详情：右上角"固定"与 ×；内容在滚动区里。"""

    close_requested = Signal()
    pin_toggled = Signal(bool)
    paper_link = Signal(str)
    rating_changed = Signal(int)
    tag_removed = Signal(str)
    add_tag_clicked = Signal()
    note_save = Signal(str)
    action = Signal(str)  # pdf | find | attach | si | copy | word | more | rewrite

    def __init__(self, parent: QWidget | None = None, *, tools: bool = True) -> None:
        super().__init__(parent)
        self.citekey: str | None = None
        self.data: DetailData | None = None
        # 标签行最前面的色块（收件页放"新入库"）：每次重排标签时调用，返回新控件
        self.lead: Callable[[], list[QWidget]] | None = None
        self._tags: list[str] = []
        self._add_chip: AddTagChip | None = None
        self._styler: theme.TagStyleLookup = theme.tag_styler({})
        self.setMinimumWidth(360)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroller = QScrollArea()
        self.scroller.setWidgetResizable(True)
        self.scroller.setFrameShape(QFrame.Shape.NoFrame)
        self.scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroller.setStyleSheet("QScrollArea { background: transparent; }")
        outer.addWidget(self.scroller)

        content = QWidget()
        content.setObjectName("detail-content")
        content.setStyleSheet("#detail-content { background: #FFFFFF; }")
        col = QVBoxLayout(content)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        # ---- 头部（渐变）----
        self.band = _Band()
        band = QVBoxLayout(self.band)
        band.setContentsMargins(26, 18, 26, 16)
        band.setSpacing(9)
        self.tag_holder = QWidget()
        self.tag_holder.setStyleSheet("background: transparent;")
        self.tag_flow = FlowLayout(self.tag_holder)
        # 右上角是固定与 ×；收件页由外层整块详情统一放，同样要留位
        self.tag_flow.setContentsMargins(0, 0, CORNER_RESERVE, 0)
        band.addWidget(self.tag_holder)
        self.title = _wrap_label(
            theme.font(theme.FS_DETAIL_TITLE, weight=QFont.Weight.DemiBold), theme.INK
        )
        band.addWidget(self.title)
        self.meta = _wrap_label(theme.font(theme.FS_META, kind="latin"), theme.INK_2)
        band.addWidget(self.meta)
        ctl = QHBoxLayout()
        ctl.setContentsMargins(0, 0, 0, 0)
        ctl.setSpacing(6)
        self.stars = StarRating(16)
        self.stars.rating_changed.connect(self.rating_changed)
        ctl.addWidget(self.stars)
        ctl.addSpacing(4)
        self.action_row = QHBoxLayout()
        self.action_row.setSpacing(6)
        self.btn_pdf = ActionButton("打开 PDF", primary=True)
        self.btn_find = ActionButton("找 PDF", primary=True)
        self.btn_attach = ActionButton("附上 PDF…")
        self.btn_find.setVisible(False)
        self.btn_attach.setVisible(False)
        self.btn_si = ActionButton("打开 SI")
        self.btn_copy = ActionButton("复制 citekey")
        self.btn_word = ActionButton("插入到 Word")
        self.btn_more = ActionButton("更多", caret=True)
        self.btn_word.setToolTip("在 Word 光标处插入引用（与光标前的引用合并）")
        for key, b in self.buttons().items():
            b.clicked.connect(lambda k=key: self.action.emit(k))
            self.action_row.addWidget(b)
        ctl.addLayout(self.action_row)
        ctl.addStretch(1)
        band.addLayout(ctl)
        col.addWidget(self.band)

        # ---- 正文 ----
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(26, 14, 26, 24)
        bl.setSpacing(12)
        self.banner = BasisBanner()
        self.banner.rewrite_clicked.connect(lambda: self.action.emit("rewrite"))
        bl.addWidget(self.banner)
        self.key = KeyBlock()
        bl.addWidget(self.key)
        self.note = NoteBlock()
        self.note.view.paper_link.connect(self.paper_link)
        self.note.save_requested.connect(self.note_save)
        bl.addWidget(self.note)
        facts = QGridLayout()
        facts.setHorizontalSpacing(8)
        facts.setContentsMargins(0, 0, 0, 0)
        self.facts = [FactCell(n) for n in ("类型", "方法", "表征", "体系")]
        for i, f in enumerate(self.facts):
            facts.addWidget(f, 0, i)
            facts.setColumnStretch(i, 1)
        bl.addLayout(facts)
        self.sections_box = QVBoxLayout()
        self.sections_box.setSpacing(0)
        self.sections_box.setContentsMargins(0, 0, 0, 0)
        bl.addLayout(self.sections_box)
        self.message = TextLine("", theme.font(13), theme.INK_2, height=24)
        self.message.setVisible(False)
        bl.addWidget(self.message)
        bl.addStretch(1)
        col.addWidget(body, 1)
        self.scroller.setWidget(content)

        # ---- 右上角 ----
        self.corner = CornerTools(self)
        self.pin = self.corner.pin
        self.close_btn = self.corner.close_btn
        self.corner.close_requested.connect(self.close_requested)
        self.corner.pin_toggled.connect(self.pin_toggled)
        self.corner.set_visible(tools)

    # ---- 右上角 ----

    def is_pinned(self) -> bool:
        return self.corner.is_pinned()

    def set_pinned(self, on: bool) -> None:
        self.corner.set_pinned(on)

    def _toggle_pin(self) -> None:
        self.corner.toggle_pin()

    # ---- 内容 ----

    def set_tag_colors(self, colors: dict[str, str]) -> None:
        self._styler = theme.tag_styler(colors)
        if self.data is not None:
            self._fill_tags(self.data.tags)

    def buttons(self) -> dict[str, ActionButton]:
        return {
            "pdf": self.btn_pdf,
            "find": self.btn_find,
            "attach": self.btn_attach,
            "si": self.btn_si,
            "copy": self.btn_copy,
            "word": self.btn_word,
            "more": self.btn_more,
        }

    def tags(self) -> list[str]:
        return list(self._tags)

    def set_tags(self, tags: list[str]) -> None:
        """乐观更新：先改显示，写库由页面排队做。"""
        self._tags = list(tags)
        if self.data is not None:
            self.data.tags = list(tags)
        self._fill_tags(self._tags)

    def _fill_tags(self, tags: list[str]) -> None:
        self._tags = list(tags)
        on = self.add_chip.is_on() if self._add_chip is not None else False
        self.tag_flow.clear()
        for w in self.lead() if self.lead is not None else []:
            self.tag_flow.addWidget(w)
        for t in tags:
            chip = TagChip(t, self._styler(t), removable=True)
            chip.removed.connect(self.tag_removed)
            self.tag_flow.addWidget(chip)
        self._add_chip = AddTagChip()
        self._add_chip.set_on(on)
        self._add_chip.clicked.connect(self.add_tag_clicked)
        self.tag_flow.addWidget(self._add_chip)
        self.tag_holder.setVisible(True)
        self.tag_holder.updateGeometry()

    @property
    def add_chip(self) -> AddTagChip:
        assert self._add_chip is not None
        return self._add_chip

    def tag_chips(self) -> list[TagChip]:
        out: list[TagChip] = []
        for i in range(self.tag_flow.count()):
            it = self.tag_flow.itemAt(i)
            w = it.widget() if it is not None else None
            if isinstance(w, TagChip):
                out.append(w)
        return out

    def show_loading(self, citekey: str) -> None:
        self.citekey = citekey
        self.message.set_text("正在读取…")
        self.message.setVisible(self.data is None)

    def show_error(self, citekey: str, text: str) -> None:
        self.citekey = citekey
        self.message.set_text(f"读取失败：{text}")
        self.message.setVisible(True)

    def set_data(self, d: DetailData, *, keep_scroll: bool = False) -> None:
        if d.citekey != self.citekey or not keep_scroll:
            self.note.reset()
        scroll = self.scroller.verticalScrollBar().value()
        self.citekey = d.citekey
        self.data = d
        self.message.setVisible(False)
        self._fill_tags(d.tags)
        f = theme.font(
            theme.FS_DETAIL_TITLE,
            weight=QFont.Weight.DemiBold,
            kind="cjk" if d.is_cjk_title else "latin",
        )
        self.title.setStyleSheet(
            f"color: {theme.INK}; background: transparent; {theme.qss_font(f)}"
        )
        self.title.setText(d.title)
        self.meta.setText(d.meta)
        self.stars.set_rating(d.rating)
        self._fill_buttons(d)
        self.key.setVisible(bool(d.key))
        if d.key:
            self.key.view.set_markdown(d.key)
        self.note.set_note(d.research_note, d.research_date)
        for cell, (_label, value) in zip(self.facts, d.facts, strict=True):
            cell.set_value(value)
        self._fill_sections(d)
        self.scroller.verticalScrollBar().setValue(scroll if keep_scroll else 0)

    def _fill_buttons(self, d: DetailData) -> None:
        # 没有主文件的非网页条目：“打开 PDF”换成“找 PDF”与“附上 PDF…”（规格 10e 第 8 节）
        no_file = not d.has_main and d.entry_type != "webpage"
        self.btn_pdf.setVisible(not no_file)
        self.btn_find.setVisible(no_file)
        self.btn_attach.setVisible(no_file)
        self.btn_find.setEnabled(d.has_doi)
        self.btn_find.setToolTip("" if d.has_doi else "没有 DOI，无法下载，请用“附上 PDF”")
        self.btn_attach.setToolTip("选一份本机的 PDF 挂到这一篇上")
        self.banner.set_basis(d.note_basis, has_main=d.has_main)
        self.btn_pdf.set_text("打开 PDF" if d.main_kind in ("pdf", "") else "打开原文")
        self.btn_pdf.setEnabled(d.has_main)
        self.btn_pdf.setToolTip("" if d.has_main else "这篇没有主文件")
        self.btn_si.set_text("打开 SI" if d.si_count <= 1 else f"打开 SI ({d.si_count})")
        self.btn_si.caret = d.si_count > 1
        self.btn_si.set_text(self.btn_si.text())
        self.btn_si.setEnabled(d.si_count > 0)
        self.btn_si.setToolTip("" if d.si_count else "这篇没有 SI")

    def _fill_sections(self, d: DetailData) -> None:
        while self.sections_box.count():
            it = self.sections_box.takeAt(0)
            w = it.widget() if it is not None else None
            if w is not None:
                w.deleteLater()
        for s in d.sections:
            h = TextLine(
                s.heading, theme.font(12.5, weight=QFont.Weight.DemiBold), theme.INK_2, height=20
            )
            h.setContentsMargins(0, 0, 0, 0)
            wrap = QWidget()
            wl = QVBoxLayout(wrap)
            wl.setContentsMargins(0, 10, 0, 0)
            wl.setSpacing(4)
            wl.addWidget(h)
            view = MarkdownView(size=14.5, line_height=185)
            view.paper_link.connect(self.paper_link)
            view.set_markdown(s.content)
            wl.addWidget(view)
            self.sections_box.addWidget(wrap)

    def section_headings(self) -> list[str]:
        out: list[str] = []
        for i in range(self.sections_box.count()):
            it = self.sections_box.itemAt(i)
            w = it.widget() if it is not None else None
            if w is not None:
                line = w.findChild(TextLine)
                if line is not None:
                    out.append(line.text())
        return out
