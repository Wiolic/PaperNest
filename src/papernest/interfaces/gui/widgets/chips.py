"""标签胶囊、筛选胶囊与星级（规格 10c 第 3.2 节）。

列表行里的标签由委托直接调 paint_tag 画（不为每行建控件）；详情与对话框里用 TagChip。
颜色一律经 theme.tag_style。
"""

from __future__ import annotations

import math
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QEnterEvent,
    QFont,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.widgets.text import draw_centered_text, text_width

TAG_H = 20
TAG_PAD = 8
FILTER_H = 24
FILTER_PAD = 8


def tag_font() -> QFont:
    return theme.font(theme.FS_TAG, weight=QFont.Weight.Medium)


def tag_width(name: str, font: QFont | None = None) -> float:
    return math.ceil(text_width(font or tag_font(), name)) + TAG_PAD * 2


def paint_tag(
    p: QPainter,
    rect: QRectF,
    name: str,
    style: theme.TagStyle,
    font: QFont | None = None,
) -> None:
    """一枚标签：全圆角、低饱和底 + 深字。rect 的上沿须在整像素（规格 3.3）。"""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(style.bg))
    r = rect.height() / 2
    p.drawRoundedRect(rect, r, r)
    draw_centered_text(
        p,
        rect.adjusted(TAG_PAD, 0, -TAG_PAD, 0),
        name,
        font or tag_font(),
        style.fg,
        align=Qt.AlignmentFlag.AlignLeft,
    )
    p.restore()


def paint_tags(
    p: QPainter,
    x: float,
    top: float,
    max_right: float,
    names: tuple[str, ...] | list[str],
    style_of: theme.TagStyleLookup,
    *,
    gap: float = 6,
) -> float:
    """从 x 起排一行标签，放不下就停；返回下一个元素的起点 x。"""
    font = tag_font()
    for name in names:
        w = tag_width(name, font)
        if x + w > max_right:
            break
        paint_tag(p, QRectF(x, top, w, TAG_H), name, style_of(name), font)
        x += w + gap
    return x


class TagChip(QWidget):
    """详情等处的一枚标签（只读；第 3 段加 × 与"+ 标签"）。"""

    def __init__(self, name: str, style: theme.TagStyle, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.name = name
        self.label = name  # 居中测试清字用
        self.style_ = style
        self.setFixedSize(QSize(int(tag_width(name)), TAG_H))
        self.setAccessibleName(name)

    def label_rect(self) -> QRectF:
        return QRectF(self.rect())

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_tag(p, QRectF(self.rect()), self.label, self.style_)
        p.end()


class FilterChip(QWidget):
    """筛选胶囊：24px 高、圆角 9；选中为深底白字。"""

    clicked = Signal()

    def __init__(self, text: str, *, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.label = text
        self._checked = checked
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(FILTER_H)
        self.setAccessibleName(text)
        self._fit()

    def chip_font(self) -> QFont:
        return theme.font(12)

    def _fit(self) -> None:
        self.setFixedWidth(math.ceil(text_width(self.chip_font(), self.label)) + FILTER_PAD * 2 + 2)

    def text(self) -> str:
        return self.label

    def set_text(self, text: str) -> None:
        self.label = text
        self.setAccessibleName(text)
        self._fit()
        self.update()

    def is_checked(self) -> bool:
        return self._checked

    def set_checked(self, on: bool) -> None:
        if on != self._checked:
            self._checked = on
            self.update()

    def label_rect(self) -> QRectF:
        return QRectF(self.rect())

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self._checked:
            bg, line, ink = theme.INK, theme.INK, "#FFFFFF"
        elif self._hover:
            bg, line, ink = theme.SEL_BG, theme.PRIMARY, theme.INK
        else:
            bg, line, ink = theme.PANEL, theme.LINE, theme.INK
        p.setPen(QPen(QColor(line), 1))
        p.setBrush(QColor(bg))
        p.drawRoundedRect(r, theme.R_CTRL, theme.R_CTRL)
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


# ---- 星级 ----


@lru_cache(maxsize=32)
def _star_path(size: float) -> QPainterPath:
    """五角星，外接于 size×size 的方框（左上为原点）。"""
    path = QPainterPath()
    cx, cy = size / 2, size / 2 + size * 0.04
    outer, inner = size * 0.5, size * 0.21
    for i in range(10):
        ang = -math.pi / 2 + i * math.pi / 5
        rad = outer if i % 2 == 0 else inner
        pt = QPointF(cx + rad * math.cos(ang), cy + rad * math.sin(ang))
        if i == 0:
            path.moveTo(pt)
        else:
            path.lineTo(pt)
    path.closeSubpath()
    return path


def stars_width(size: float, gap: float = 1.0) -> float:
    return size * 5 + gap * 4


def paint_stars(
    p: QPainter,
    x: float,
    center_y: float,
    rating: int,
    size: float,
    *,
    gap: float = 1.0,
    show_off: bool = True,
) -> None:
    """画星级：亮星陶土色，暗星 #E3DED3；rating=0 时 show_off 决定是否画五颗暗星。"""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    path = _star_path(size)
    top = round(center_y - size / 2)
    for i in range(5):
        on = i < rating
        if not on and not show_off:
            break
        p.setBrush(QColor(theme.ACCENT if on else theme.STAR_OFF))
        p.save()
        p.translate(x + i * (size + gap), top)
        p.drawPath(path)
        p.restore()
    p.restore()


class StarsView(QWidget):
    """只读星级显示（第 3 段换成可点击的 StarRating）。"""

    def __init__(self, size: float = 16, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = size
        self._rating = 0
        self.setFixedSize(math.ceil(stars_width(size, 2)) + 2, math.ceil(size) + 4)

    def rating(self) -> int:
        return self._rating

    def set_rating(self, n: int) -> None:
        self._rating = max(0, min(5, n))
        self.setAccessibleName(f"{self._rating} 星" if self._rating else "未打星")
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        paint_stars(p, 1, self.height() / 2, self._rating, self._size, gap=2)
        p.end()
