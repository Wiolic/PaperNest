"""文献详情（只读部分，规格 10c 第 5.2 节）：标签 → 标题 → 元数据 → 星级 → 结论块 →
研究笔记块 → 事实四格 → 其余小节。编辑（打星、改标签、研究笔记、按钮行）在第 3 段。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QEnterEvent,
    QFont,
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
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.library_data import DetailData
from papernest.interfaces.gui.widgets.chips import StarsView, TagChip
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.markdown import MarkdownView
from papernest.interfaces.gui.widgets.text import draw_centered_text, text_width

RN_PLACEHOLDER = "写点自己的想法…"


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


class NoteBlock(QWidget):
    """研究笔记块：1.5px 虚线框、浅陶底；标题行右侧是修改日期。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 13, 16, 10)
        lay.setSpacing(6)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        self.heading = TextLine(
            "研究笔记", theme.font(12, weight=QFont.Weight.DemiBold), theme.NOTE_INK, height=18
        )
        self.date = TextLine(
            "", theme.font(12), theme.INK_2, height=18, align=Qt.AlignmentFlag.AlignRight
        )
        head.addWidget(self.heading, 1)
        head.addWidget(self.date)
        lay.addLayout(head)
        self.view = MarkdownView(size=14, line_height=170)
        self.placeholder = TextLine(RN_PLACEHOLDER, theme.font(14), theme.INK_3, height=24)
        lay.addWidget(self.view)
        lay.addWidget(self.placeholder)

    def set_note(self, text: str, date: str) -> None:
        empty = not text.strip()
        self.view.setVisible(not empty)
        self.placeholder.setVisible(empty)
        if not empty:
            self.view.set_markdown(text)
        self.date.set_text(date)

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


def _wrap_label(font: QFont, color: str) -> QLabel:
    lab = QLabel()
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(True)
    lab.setStyleSheet(f"color: {color}; background: transparent; {theme.qss_font(font)}")
    lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    lab.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    return lab


class DetailPanel(QWidget):
    """详情：右上角"固定"与 ×；内容在滚动区里。"""

    close_requested = Signal()
    pin_toggled = Signal(bool)
    paper_link = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.citekey: str | None = None
        self.data: DetailData | None = None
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
        self.tag_flow.setContentsMargins(0, 0, 96, 0)  # 右上角是固定与 ×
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
        self.stars = StarsView(16)
        ctl.addWidget(self.stars)
        # 第 3 段：打开 PDF、打开 SI、复制 citekey、插入到 Word、更多
        self.action_row = QHBoxLayout()
        self.action_row.setSpacing(6)
        ctl.addLayout(self.action_row)
        ctl.addStretch(1)
        band.addLayout(ctl)
        col.addWidget(self.band)

        # ---- 正文 ----
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(26, 14, 26, 24)
        bl.setSpacing(12)
        self.key = KeyBlock()
        bl.addWidget(self.key)
        self.note = NoteBlock()
        self.note.view.paper_link.connect(self.paper_link)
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
        self.pin = ToolChip("固定", parent=self)
        self.pin.clicked.connect(self._toggle_pin)
        self.close_btn = ToolChip("×", square=True, parent=self)
        self.close_btn.setToolTip("收起（Esc）")
        self.close_btn.clicked.connect(self.close_requested)
        self._place_tools()

    # ---- 右上角 ----

    def _place_tools(self) -> None:
        x = self.width() - 14 - self.close_btn.width()
        self.close_btn.move(x, 12)
        self.pin.move(x - 6 - self.pin.width(), 12)
        self.pin.raise_()
        self.close_btn.raise_()

    def resizeEvent(self, e: object) -> None:  # noqa: N802
        super().resizeEvent(e)  # type: ignore[arg-type]
        self._place_tools()

    def is_pinned(self) -> bool:
        return self.pin.is_on()

    def set_pinned(self, on: bool) -> None:
        self.pin.set_on(on)
        self.pin.set_text("已固定" if on else "固定")
        self.pin.setToolTip("取消固定" if on else "固定详情：常驻右侧，点哪篇显示哪篇")
        self._place_tools()

    def _toggle_pin(self) -> None:
        self.set_pinned(not self.is_pinned())
        self.pin_toggled.emit(self.is_pinned())

    # ---- 内容 ----

    def set_tag_colors(self, colors: dict[str, str]) -> None:
        self._styler = theme.tag_styler(colors)
        if self.data is not None:
            self._fill_tags(self.data.tags)

    def _fill_tags(self, tags: list[str]) -> None:
        self.tag_flow.clear()
        for t in tags:
            self.tag_flow.addWidget(TagChip(t, self._styler(t)))
        self.tag_holder.setVisible(bool(tags))
        self.tag_holder.updateGeometry()

    def show_loading(self, citekey: str) -> None:
        self.citekey = citekey
        self.message.set_text("正在读取…")
        self.message.setVisible(self.data is None)

    def show_error(self, citekey: str, text: str) -> None:
        self.citekey = citekey
        self.message.set_text(f"读取失败：{text}")
        self.message.setVisible(True)

    def set_data(self, d: DetailData) -> None:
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
        self.key.setVisible(bool(d.key))
        if d.key:
            self.key.view.set_markdown(d.key)
        self.note.set_note(d.research_note, d.research_date)
        for cell, (_label, value) in zip(self.facts, d.facts, strict=True):
            cell.set_value(value)
        self._fill_sections(d)
        self.scroller.verticalScrollBar().setValue(0)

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
