"""勾选框：表格里画的方框与对话框里的 `CheckBox`，同一画法（圆角 4、勾选时主色底）。

`CheckBox` 继承 QCheckBox（isChecked/setChecked/toggled 照旧），只换画法：方框自绘、
文字按墨迹居中（规格 10c 第 3.3 节）。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QEnterEvent, QFont, QPainter, QPainterPath, QPaintEvent, QPen
from PySide6.QtWidgets import QCheckBox, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.widgets.text import draw_centered_text, text_width

BOX = 16
GAP = 8
CHECK_H = 22
BOX_LINE = "#CFC9BC"
BOX_OFF_BG = "#F3F1EB"  # 不可勾的条目


def paint_check(
    p: QPainter,
    box: QRectF,
    checked: bool,
    *,
    enabled: bool = True,
    hover: bool = False,
) -> None:
    """在 box（BOX×BOX，左上角取整像素）里画一个勾选框。"""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    r = box.adjusted(0.5, 0.5, -0.5, -0.5)
    if checked:
        fill = QColor(theme.PRIMARY if enabled else theme.STAR_OFF)
        p.setPen(QPen(fill, 1))
        p.setBrush(fill)
    else:
        p.setPen(QPen(QColor(theme.PRIMARY if hover and enabled else BOX_LINE), 1))
        p.setBrush(QColor(theme.CARD if enabled else BOX_OFF_BG))
    p.drawRoundedRect(r, 4, 4)
    if checked:
        s = box.width() / BOX
        path = QPainterPath()
        path.moveTo(box.left() + 4.2 * s, box.top() + 8.4 * s)
        path.lineTo(box.left() + 7.0 * s, box.top() + 11.2 * s)
        path.lineTo(box.left() + 12.0 * s, box.top() + 5.4 * s)
        pen = QPen(QColor(theme.ON_PRIMARY if enabled else theme.INK_3), 1.8 * s)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
    p.restore()


def box_rect(cell: QRectF, *, left: float | None = None) -> QRectF:
    """cell 里竖直居中（整像素）的方框；left 不给则水平也居中。"""
    x = math.floor(cell.left() + (cell.width() - BOX) / 2) if left is None else left
    y = math.floor(cell.top() + (cell.height() - BOX) / 2)
    return QRectF(x, y, BOX, BOX)


class CheckBox(QCheckBox):
    """主题色的勾选框 + 一行字；整行可点。"""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._hover = False
        self.setFixedHeight(CHECK_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def label_font(self) -> QFont:
        return theme.font(13)

    def label_rect(self) -> QRectF:
        x = BOX + GAP
        return QRectF(x, 0, max(0, self.width() - x), self.height())

    def sizeHint(self) -> QSize:
        return QSize(BOX + GAP + math.ceil(text_width(self.label_font(), self.text())) + 2, CHECK_H)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def hitButton(self, pos: QPoint) -> bool:  # noqa: N802
        return self.rect().contains(pos)

    def enterEvent(self, event: QEnterEvent) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: object) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = self.isEnabled()
        paint_check(
            p,
            box_rect(QRectF(self.rect()), left=0),
            self.isChecked(),
            enabled=on,
            hover=self._hover,
        )
        draw_centered_text(
            p,
            self.label_rect(),
            self.text(),
            self.label_font(),
            theme.INK if on else theme.INK_3,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        p.end()
