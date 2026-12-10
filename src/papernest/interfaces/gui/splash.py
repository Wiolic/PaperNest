"""启动画面（设计稿 10c-logo-splash.html）：560×340 无边框，米白点阵 + 右上光晕。"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from papernest import __version__
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.session import STEPS
from papernest.interfaces.gui.text import APP_NAME, APP_SUBTITLE, CREDIT
from papernest.interfaces.gui.widgets.common import paint_dots
from papernest.interfaces.gui.widgets.icons import logo_pixmap
from papernest.interfaces.gui.widgets.text import draw_centered_text

WIDTH, HEIGHT = 560, 340
PAD = 48
LOGO = 72
BAR_W = 220
MIN_SHOW_MS = 600  # 最短显示时间，防闪


def display_version(version: str = __version__) -> str:
    return version.split(".dev")[0]


class Splash(QWidget):
    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.SplashScreen
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(WIDTH, HEIGHT)
        self.step_text = STEPS[0]
        self.fraction = 0.0
        self.right_text = ""
        self._logo = logo_pixmap(LOGO, self.devicePixelRatioF() or 1.0)

    def set_step(self, index: int, text: str) -> None:
        self.step_text = text
        self.fraction = min(1.0, (index + 1) / len(STEPS))
        self.update()

    def set_library(self, name: str) -> None:
        self.right_text = name
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(r, 16, 16)
        p.setClipPath(clip)
        paint_dots(p, r)

        # 右上光晕：设计稿是 320px 的圆，中心在右上角外 90px 处
        center = QPointF(WIDTH + 90 - 160, -90 + 160)
        glow = QRadialGradient(center, 226)
        glow.setColorAt(0.0, QColor(156, 195, 230, 115))
        glow.setColorAt(0.55, QColor(242, 196, 176, 64))
        glow.setColorAt(0.70, QColor(242, 196, 176, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow)
        p.drawEllipse(center, 160, 160)

        top = (HEIGHT - (LOGO + 18 + 3 + 18 + 13)) / 2
        p.drawPixmap(QRectF(PAD, top, LOGO, LOGO), self._logo, QRectF(self._logo.rect()))
        tx = PAD + LOGO + 18
        name_font = theme.font(30, weight=QFont.Weight.DemiBold, kind="wordmark")
        draw_centered_text(
            p,
            QRectF(tx, top + LOGO / 2 - 26, WIDTH - tx - PAD, 30),
            APP_NAME,
            name_font,
            theme.INK,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        draw_centered_text(
            p,
            QRectF(tx, top + LOGO / 2 + 10, WIDTH - tx - PAD, 16),
            f"{APP_SUBTITLE} · {display_version()}",
            theme.font(13),
            theme.INK_2,
            align=Qt.AlignmentFlag.AlignLeft,
        )

        bar_y = top + LOGO + 18
        bar = QRectF(PAD, bar_y, BAR_W, 3)
        p.setBrush(QColor("#E4DFD3"))
        p.drawRoundedRect(bar, 1.5, 1.5)
        if self.fraction > 0:
            fill = QRectF(PAD, bar_y, BAR_W * self.fraction, 3)
            grad = QLinearGradient(fill.topLeft(), fill.topRight())
            grad.setColorAt(0, QColor(theme.PRIMARY))
            grad.setColorAt(1, QColor(theme.ACCENT))
            p.setBrush(grad)
            p.drawRoundedRect(fill, 1.5, 1.5)

        st = QRectF(PAD, bar_y + 3 + 18, WIDTH - 2 * PAD, 14)
        draw_centered_text(
            p, st, self.step_text, theme.font(12.5), theme.INK_2, align=Qt.AlignmentFlag.AlignLeft
        )
        if self.right_text:
            draw_centered_text(
                p,
                st,
                self.right_text,
                theme.font(12.5, kind="latin"),
                "#9A978E",
                align=Qt.AlignmentFlag.AlignRight,
            )

        # 左下角署名
        by_y = HEIGHT - 20 - 12
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.ACCENT))
        p.drawEllipse(QRectF(PAD, by_y + 3.5, 5, 5))
        draw_centered_text(
            p,
            QRectF(PAD + 11, by_y, 200, 12),
            CREDIT,
            theme.font(11.5, weight=QFont.Weight.Medium, kind="latin"),
            theme.INK_2,
            align=Qt.AlignmentFlag.AlignLeft,
        )

        p.setClipping(False)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("#E4DFD3"), 1))
        p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 16, 16)
        p.end()
