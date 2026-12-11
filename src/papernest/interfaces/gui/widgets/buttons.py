"""详情按钮行的按钮（设计稿 .ctl .btn）：26px 高、圆角 9、12px 中粗字，主按钮浅蓝底。

自绘以便按墨迹居中（规格 3.3）；"更多"等带下拉的在字后画一个小三角。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QEnterEvent, QFont, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.widgets.text import draw_centered_text, text_width

BUTTON_H = 26
PAD = 10
CARET_W = 12  # 下拉三角占的宽度（含与字的间距）
FLASH_MS = 1500


def button_font() -> QFont:
    return theme.font(theme.FS_BUTTON, weight=QFont.Weight.Medium)


class ActionButton(QWidget):
    clicked = Signal()

    def __init__(
        self,
        text: str,
        *,
        primary: bool = False,
        caret: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.label = text
        self._base = text
        self.primary = primary
        self.caret = caret
        self._hover = False
        self._down = False
        self._flash = QTimer(self)
        self._flash.setSingleShot(True)
        self._flash.timeout.connect(self._unflash)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(BUTTON_H)
        self.setAccessibleName(text)
        self._fit()

    def _fit(self) -> None:
        w = math.ceil(text_width(button_font(), self.label)) + PAD * 2 + 2
        self.setFixedWidth(w + (CARET_W if self.caret else 0))

    def text(self) -> str:
        return self.label

    def set_text(self, text: str) -> None:
        self._flash.stop()
        self._base = text
        self._set_label(text)

    def _set_label(self, text: str) -> None:
        self.label = text
        self.setAccessibleName(text)
        self._fit()
        self.update()

    def flash(self, text: str, ms: int = FLASH_MS) -> None:
        """暂时换成另一句（如"已复制"），过一会儿换回。"""
        self._set_label(text)
        self._flash.start(ms)

    def _unflash(self) -> None:
        self._set_label(self._base)

    def label_rect(self) -> QRectF:
        r = QRectF(self.rect())
        if self.caret:
            r.setWidth(r.width() - CARET_W)
        return r

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        enabled = self.isEnabled()
        if self.primary and enabled:
            bg = QColor(theme.PRIMARY)
            line = QColor(theme.PRIMARY)
            ink = theme.ON_PRIMARY
            if self._hover:
                bg = bg.darker(106)
                line = bg
        else:
            bg = QColor(theme.SEL_BG if (self._hover and enabled) else theme.PANEL)
            line = QColor(theme.PRIMARY if (self._hover and enabled) else theme.LINE)
            ink = theme.INK if enabled else theme.INK_3
        if self._down and enabled:
            bg = bg.darker(104)
        p.setPen(QPen(line, 1))
        p.setBrush(bg)
        p.drawRoundedRect(r, theme.R_CTRL, theme.R_CTRL)
        lr = self.label_rect()
        if self.caret:
            lr.adjust(0, 0, 4, 0)  # 字与三角挨近一点
        draw_centered_text(p, lr, self.label, button_font(), ink)
        if self.caret:
            cx = self.width() - PAD - 2
            cy = self.height() / 2 + 0.5
            pen = QPen(QColor(ink), 1.3)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.drawPolyline(
                [QPointF(cx - 3, cy - 1.5), QPointF(cx, cy + 1.5), QPointF(cx + 3, cy - 1.5)]
            )
        p.end()

    def enterEvent(self, event: QEnterEvent) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, event: object) -> None:  # noqa: N802
        self._hover = False
        self._down = False
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._down = True
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        was = self._down
        self._down = False
        self.update()
        if (
            was
            and event.button() == Qt.MouseButton.LeftButton
            and self.isEnabled()
            and self.rect().contains(event.position().toPoint())
        ):
            self.clicked.emit()

    def click(self) -> None:
        """程序里点它（测试与快捷键用）。"""
        if self.isEnabled():
            self.clicked.emit()
