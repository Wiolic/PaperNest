"""通用的小控件：点阵窗口底、圆角卡片、品牌行、署名行、单行文字、提示条。"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPainterPath, QPaintEvent, QPen
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QSizePolicy, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.text import APP_NAME, CREDIT
from papernest.interfaces.gui.widgets.icons import logo_pixmap
from papernest.interfaces.gui.widgets.text import draw_centered_text, text_width

DOT_STEP = 18


def paint_dots(p: QPainter, rect: QRectF) -> None:
    """米白底 + 18px 点阵（设计稿的 radial-gradient 背景）。"""
    p.fillRect(rect, QColor(theme.WINDOW_BG))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(theme.WINDOW_DOT))
    y = rect.top() + DOT_STEP / 2
    while y < rect.bottom():
        x = rect.left() + DOT_STEP / 2
        while x < rect.right():
            p.drawEllipse(QPointF(x, y), 1.0, 1.0)
            x += DOT_STEP
        y += DOT_STEP


class DottedBackground(QWidget):
    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_dots(p, QRectF(self.rect()))
        p.end()


class RoundedCard(QWidget):
    """白色（或半透明白）圆角卡片，带 1px 边。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        radius: int = theme.R_BIG,
        fill: QColor | None = None,
        border: str = theme.LINE_2,
    ) -> None:
        super().__init__(parent)
        self._radius = radius
        self._fill = fill or QColor(theme.CARD)
        self._border = border

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(self._border), 1))
        p.setBrush(self._fill)
        p.drawRoundedRect(
            QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), self._radius, self._radius
        )
        p.end()


class CornerMask(QWidget):
    """盖在圆角卡片上的透明层，只画四个角外侧（点阵底 + 卡片边线）。

    卡片里的子控件（详情的渐变头、白底滚动区）是方的，会盖住圆角；这一层把角补回来，
    抗锯齿，不拦鼠标。
    """

    def __init__(self, card: QWidget, *, radius: int, border: str = theme.LINE_2) -> None:
        super().__init__(card)
        self._card = card
        self._radius = radius
        self._border = border
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        card.installEventFilter(self)
        self.setGeometry(card.rect())
        self.raise_()

    def eventFilter(self, obj: QObject, e: QEvent) -> bool:  # noqa: N802
        if obj is self._card and e.type() in (QEvent.Type.Resize, QEvent.Type.ChildAdded):
            self.setGeometry(self._card.rect())
            self.raise_()
        return False

    def _corner_rects(self) -> list[QRectF]:
        r = QRectF(self.rect())
        k = self._radius + 1
        return [
            QRectF(x, y, k, k)
            for x, y in (
                (r.left(), r.top()),
                (r.right() + 1 - k, r.top()),
                (r.left(), r.bottom() + 1 - k),
                (r.right() + 1 - k, r.bottom() + 1 - k),
            )
        ]

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        squares = self._corner_rects()
        dirty = event.rect()
        if not any(dirty.intersects(q.toAlignedRect()) for q in squares):
            return  # 子控件更新时这一层也会被叫到；不碰角就什么也不画
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        inner = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        rounded = QPainterPath()
        rounded.addRoundedRect(inner, self._radius, self._radius)
        corners = QPainterPath()
        for q in squares:
            corners.addRect(q)
        p.setClipPath(corners.subtracted(rounded))
        p.fillRect(QRectF(self.rect()), QColor(theme.WINDOW_BG))
        # 点阵与窗口底对齐（窗口坐标里点在 9 + 18n）
        origin = self.mapTo(self.window(), self.rect().topLeft())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.WINDOW_DOT))
        for q in squares:
            wx0, wy0 = q.left() + origin.x(), q.top() + origin.y()
            n0 = int((wx0 - DOT_STEP / 2) // DOT_STEP)
            m0 = int((wy0 - DOT_STEP / 2) // DOT_STEP)
            for n in range(n0, n0 + 3):
                for m in range(m0, m0 + 3):
                    cx = DOT_STEP / 2 + n * DOT_STEP - origin.x()
                    cy = DOT_STEP / 2 + m * DOT_STEP - origin.y()
                    p.drawEllipse(QPointF(cx, cy), 1.0, 1.0)
        p.setClipping(False)
        p.setPen(QPen(QColor(self._border), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(rounded)
        p.end()


class LinkLine(QWidget):
    """一小段可点的蓝字（侧栏"管理"）。"""

    clicked = Signal()

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.label = text
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(round(text_width(self.link_font(), text)) + 2, 18)
        self.setAccessibleName(text)

    def link_font(self) -> QFont:
        return theme.font(12)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw_centered_text(
            p,
            QRectF(self.rect()),
            self.label,
            self.link_font(),
            LINK_INK,
            align=Qt.AlignmentFlag.AlignRight,
        )
        p.end()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()


LINK_INK = "#4F7FAE"


class TextLine(QWidget):
    """单行文字，按墨迹居中（替代 QLabel，用于对居中敏感的地方）。"""

    def __init__(
        self,
        text: str,
        font: QFont,
        color: str = theme.INK,
        *,
        height: int = 18,
        align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._text = text
        self._font = font
        self._color = color
        self._align = align
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(text)

    def text(self) -> str:
        return self._text

    def text_font(self) -> QFont:
        return self._font

    def set_text(self, text: str) -> None:
        self._text = text
        self.setAccessibleName(text)
        self.updateGeometry()
        self.update()

    def set_color(self, color: str) -> None:
        self._color = color
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(round(text_width(self._font, self._text)) + 2, self.height())

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw_centered_text(
            p, QRectF(self.rect()), self._text, self._font, self._color, align=self._align
        )
        p.end()


class BrandRow(QWidget):
    """logo 32 + PaperNest + "库名 · N 篇"。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(48)
        self._sub = ""
        self._logo = logo_pixmap(32, self.devicePixelRatioF() or 1.0)

    def set_library(self, name: str, count: int) -> None:
        self._sub = f"{name} · {count} 篇"
        self.setToolTip(self._sub)
        self.update()

    def subtitle(self) -> str:
        return self._sub

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        top = 2.0
        p.drawPixmap(QRectF(8, top, 32, 32), self._logo, QRectF(self._logo.rect()))
        x = 8 + 32 + 9
        w = self.width() - x - 4
        draw_centered_text(
            p,
            QRectF(x, top + 1, w, 15),
            APP_NAME,
            theme.font(14, weight=QFont.Weight.DemiBold, kind="wordmark"),
            theme.INK,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        if self._sub:
            draw_centered_text(
                p,
                QRectF(x, top + 18, w, 14),
                self._sub,
                theme.font(11),
                theme.INK_3,
                align=Qt.AlignmentFlag.AlignLeft,
            )
        p.end()


class CreditLine(QWidget):
    """左下角署名："● Developed by Eggy"（Inter 500 11px，次要字色，陶土圆点）。"""

    def __init__(self, parent: QWidget | None = None, *, left: int = 10) -> None:
        super().__init__(parent)
        self._left = left
        self.setFixedHeight(16)
        self.setAccessibleName(CREDIT)

    def credit_font(self) -> QFont:
        return theme.font(11, weight=QFont.Weight.Medium, kind="latin")

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        h = self.height()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.ACCENT))
        p.drawEllipse(QRectF(self._left, (h - 5) / 2, 5, 5))
        draw_centered_text(
            p,
            QRectF(self._left + 11, 0, self.width() - self._left - 11, h),
            CREDIT,
            self.credit_font(),
            theme.INK_2,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        p.end()


class MessageBar(QWidget):
    """页面顶部的中文提示条（PaperNestError 用），可关闭。"""

    closed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(36)
        self._info = False
        self._text = TextLine("", theme.font(13), theme.DANGER, height=36)
        close = QPushButton("关闭")
        close.setFixedHeight(26)
        close.clicked.connect(self.dismiss)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 0, 8, 0)
        lay.addWidget(self._text, 1)
        lay.addWidget(close)
        self.setVisible(False)

    def show_message(self, text: str, *, info: bool = False) -> None:
        """info=True 是一般提示（浅蓝底深蓝字），否则是错误（浅红底红字）。"""
        self._info = info
        self._text.set_color(theme.DEEP_BLUE if info else theme.DANGER)
        self._text.set_text(text)
        self.setVisible(True)
        self.update()

    def is_info(self) -> bool:
        return self._info

    def message(self) -> str:
        return self._text.text()

    def dismiss(self) -> None:
        self.setVisible(False)
        self.closed.emit()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.SEL_BG if self._info else theme.DANGER_BG))
        p.drawRoundedRect(QRectF(self.rect()), theme.R_CTRL, theme.R_CTRL)
        p.end()
