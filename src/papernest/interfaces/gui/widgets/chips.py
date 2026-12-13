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


X_BOX = 14  # 可删标签右侧 × 的点击区
ADD_TEXT = "+ 标签"


class TagChip(QWidget):
    """详情等处的一枚标签；removable 时右侧带 ×（设计稿 .tag.ed），点 × 发 removed。"""

    removed = Signal(str)

    def __init__(
        self,
        name: str,
        style: theme.TagStyle,
        parent: QWidget | None = None,
        *,
        removable: bool = False,
    ) -> None:
        super().__init__(parent)
        self.name = name
        self.label = name  # 居中测试清字用
        self.style_ = style
        self.removable = removable
        self._hover_x = False
        w = int(tag_width(name)) + ((X_BOX + 4 - TAG_PAD // 2) if removable else 0)
        self.setFixedSize(QSize(w, TAG_H))
        self.setAccessibleName(name)
        if removable:
            self.setMouseTracking(True)
            self.setToolTip(f"去掉标签「{name}」")

    def label_rect(self) -> QRectF:
        if self.removable:  # 字所在的框（不含左右留白，× 在它右边 4px）
            return QRectF(TAG_PAD, 0, tag_width(self.name) - TAG_PAD * 2, TAG_H)
        return QRectF(self.rect())

    def x_rect(self) -> QRectF:
        return QRectF(self.width() - X_BOX - 4, (TAG_H - X_BOX) / 2, X_BOX, X_BOX)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.removable:
            paint_tag(p, QRectF(self.rect()), self.label, self.style_)
            p.end()
            return
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self.style_.bg))
        r = TAG_H / 2
        p.drawRoundedRect(QRectF(self.rect()), r, r)
        draw_centered_text(
            p,
            self.label_rect(),
            self.label,
            tag_font(),
            self.style_.fg,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        # × 用两笔画出（字体里的 × 上下不齐）；悬停时加深
        c = self.x_rect().center()
        ink = QColor(self.style_.fg)
        ink.setAlphaF(0.95 if self._hover_x else 0.55)
        if self._hover_x:
            hover_bg = QColor(self.style_.fg)
            hover_bg.setAlphaF(0.12)
            p.setBrush(hover_bg)
            p.drawEllipse(self.x_rect())
        pen = QPen(ink, 1.3)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        d = 2.8
        p.drawLine(QPointF(c.x() - d, c.y() - d), QPointF(c.x() + d, c.y() + d))
        p.drawLine(QPointF(c.x() - d, c.y() + d), QPointF(c.x() + d, c.y() - d))
        p.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        hit = self.removable and self.x_rect().adjusted(-2, -3, 2, 3).contains(event.position())
        if hit != self._hover_x:
            self._hover_x = hit
            self.setCursor(Qt.CursorShape.PointingHandCursor if hit else Qt.CursorShape.ArrowCursor)
            self.update()

    def leaveEvent(self, event: object) -> None:  # noqa: N802
        if self._hover_x:
            self._hover_x = False
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if (
            self.removable
            and event.button() == Qt.MouseButton.LeftButton
            and self.x_rect().adjusted(-2, -3, 2, 3).contains(event.position())
        ):
            self.removed.emit(self.name)


class AddTagChip(QWidget):
    """ "+ 标签"：虚线全圆角胶囊；弹窗打开时（on）变实线浅蓝框、白底。"""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.label = ADD_TEXT
        self._on = False
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(int(tag_width(ADD_TEXT)) + 2, TAG_H)
        self.setAccessibleName(ADD_TEXT)
        self.setToolTip("加标签（T）")

    def label_rect(self) -> QRectF:
        return QRectF(self.rect())

    def is_on(self) -> bool:
        return self._on

    def set_on(self, on: bool) -> None:
        self._on = on
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        if self._on:
            pen = QPen(QColor(theme.PRIMARY), 1.5)
            p.setBrush(QColor(theme.CARD))
            ink = theme.INK
        else:
            pen = QPen(QColor(theme.INK_2 if self._hover else ADD_LINE), 1.5, Qt.PenStyle.DashLine)
            pen.setDashPattern([3.0, 2.0])
            p.setBrush(Qt.BrushStyle.NoBrush)
            ink = theme.INK if self._hover else theme.INK_2
        p.setPen(pen)
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        draw_centered_text(p, QRectF(self.rect()), self.label, tag_font(), ink)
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


ADD_LINE = "#CFC9BC"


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
        if not self.isEnabled():
            bg, line, ink = theme.PANEL_2, theme.LINE_2, theme.INK_3  # 互斥的另一枚已选中：置灰
        elif self._checked:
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


class StarRating(StarsView):
    """可点击的星级（规格 3.2）：悬停预览，点第 n 颗设为 n，点当前那颗清零；发 rating_changed。"""

    rating_changed = Signal(int)

    def __init__(self, size: float = 16, parent: QWidget | None = None) -> None:
        super().__init__(size, parent)
        self._hover = 0
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("打星；点当前那颗清零")

    def star_at(self, x: float) -> int:
        """x（控件坐标）落在第几颗星上（1–5）；星间空隙归右边那颗，左缘之外为 0。"""
        step = self._size + 2
        if x < 0 or x > self.width():
            return 0
        return max(1, min(5, int((x - 1) // step) + 1))

    def star_center(self, n: int) -> QPointF:
        step = self._size + 2
        return QPointF(1 + (n - 1) * step + self._size / 2, self.height() / 2)

    def hover_value(self) -> int:
        return self._hover

    def click_star(self, n: int) -> None:
        new = 0 if n == self._rating else n
        self.set_rating(new)
        self.rating_changed.emit(new)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        n = self.star_at(event.position().x())
        if n != self._hover:
            self._hover = n
            self.update()

    def leaveEvent(self, event: object) -> None:  # noqa: N802
        if self._hover:
            self._hover = 0
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        n = self.star_at(event.position().x())
        if n:
            self.click_star(n)
            self._hover = 0
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        if self._hover:
            # 悬停预览：前 n 颗亮（淡一点），表明点下去的结果
            p.setOpacity(0.75 if self._hover != self._rating else 1.0)
            paint_stars(p, 1, self.height() / 2, self._hover, self._size, gap=2)
        else:
            paint_stars(p, 1, self.height() / 2, self._rating, self._size, gap=2)
        p.end()
