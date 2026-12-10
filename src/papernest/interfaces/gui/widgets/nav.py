"""侧栏顶部的图标入口按钮（图标在上、字在下，收件有未处理时右上红点）。"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QEnterEvent, QFont, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import QSizePolicy, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.widgets.icons import paint_icon
from papernest.interfaces.gui.widgets.text import draw_centered_text

HEIGHT = 44
ICON = 17
GAP = 3
HOVER_BG = "#F3F6FA"


class IconNavButton(QWidget):
    clicked = Signal()

    def __init__(self, key: str, label: str, shortcut: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = key
        self.label = label
        self._checked = False
        self._hover = False
        self._dot = False
        self.setToolTip(f"{label}（{shortcut}）")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(HEIGHT)
        self.setAccessibleName(label)

    def sizeHint(self) -> QSize:
        return QSize(44, HEIGHT)

    def is_checked(self) -> bool:
        return self._checked

    def set_checked(self, on: bool) -> None:
        if on != self._checked:
            self._checked = on
            self.update()

    def has_dot(self) -> bool:
        return self._dot

    def set_dot(self, on: bool) -> None:
        if on != self._dot:
            self._dot = on
            self.update()

    def label_font(self) -> QFont:
        weight = QFont.Weight.DemiBold if self._checked else QFont.Weight.Medium
        return theme.font(11, weight=weight)

    def label_rect(self) -> QRectF:
        """文字所在的格子：图标下方到底边，上下留白与图标对称分配（测试用它量居中）。"""
        fm_h = 13.0
        block = ICON + GAP + fm_h
        top = float((self.height() - round(block)) // 2)  # 对齐整像素，半像素会让字糊且偏
        return QRectF(0, top + ICON + GAP, self.width(), fm_h)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt 接口
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        if self._checked:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.NAV_ON_BG))
            p.drawRoundedRect(r, 10, 10)
        elif self._hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(HOVER_BG))
            p.drawRoundedRect(r, 10, 10)
        lr = self.label_rect()
        icon_rect = QRectF((r.width() - ICON) / 2, lr.top() - GAP - ICON, ICON, ICON)
        paint_icon(p, icon_rect, self.key, theme.DEEP_BLUE if self._checked else theme.INK_2)
        color = theme.INK if self._checked else theme.INK_2
        draw_centered_text(p, lr, self.label, self.label_font(), color)
        if self._dot:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.ACCENT))
            p.drawEllipse(QRectF(r.width() - 6 - 7, 3, 7, 7))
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
