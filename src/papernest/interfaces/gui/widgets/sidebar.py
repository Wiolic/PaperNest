"""侧栏（所有页共用，200px）：品牌行 → 四个图标入口 → 本页分类区 → 任务卡 → 使用说明 → 署名。"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import QGridLayout, QStackedWidget, QVBoxLayout, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.text import PAGES
from papernest.interfaces.gui.widgets.common import BrandRow, CreditLine, RoundedCard
from papernest.interfaces.gui.widgets.job_card import JobCard
from papernest.interfaces.gui.widgets.nav import IconNavButton
from papernest.interfaces.gui.widgets.text import draw_centered_text

WIDTH = 200
HELP_TEXT = "使用说明"
HELP_KEY = "F1"


class HelpLink(QWidget):
    """侧栏底部"? 使用说明  F1"一行；悬停淡底。"""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("打开使用说明（F1）")
        self.setAccessibleName(HELP_TEXT)
        self._hover = False

    def label_rect(self) -> QRectF:
        return QRectF(34, 0, self.width() - 34 - 40, self.height())

    def enterEvent(self, e: object) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, e: object) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 1, -2, -1)
        if self._hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.SEL_BG))
            p.drawRoundedRect(r, 8, 8)
        # 圆圈问号
        circle = QRectF(12, (self.height() - 16) / 2, 16, 16)
        p.setPen(QColor(theme.DEEP_BLUE))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(circle)
        draw_centered_text(
            p,
            circle,
            "?",
            theme.font(10.5, weight=QFont.Weight.Bold, kind="latin"),
            theme.DEEP_BLUE,
        )
        draw_centered_text(
            p,
            self.label_rect(),
            HELP_TEXT,
            theme.font(13, weight=QFont.Weight.Medium),
            theme.INK,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        draw_centered_text(
            p,
            QRectF(self.width() - 40, 0, 30, self.height()),
            HELP_KEY,
            theme.font(10.5, kind="latin"),
            theme.INK_3,
            align=Qt.AlignmentFlag.AlignRight,
        )
        p.end()


class Sidebar(RoundedCard):
    page_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, fill=QColor(255, 255, 255, 184), border=theme.LINE_2)
        self.setFixedWidth(WIDTH)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 14, 8, 12)
        lay.setSpacing(0)

        self.brand = BrandRow()
        lay.addWidget(self.brand)

        grid = QGridLayout()
        grid.setContentsMargins(4, 0, 4, 0)
        grid.setHorizontalSpacing(4)
        self.nav: dict[str, IconNavButton] = {}
        for i, (key, label) in enumerate(PAGES):
            btn = IconNavButton(key, label, f"Ctrl+{i + 1}")
            btn.clicked.connect(lambda k=key: self.page_requested.emit(k))
            grid.addWidget(btn, 0, i)
            self.nav[key] = btn
        lay.addLayout(grid)

        self.categories = QStackedWidget()
        lay.addWidget(self.categories, 1)

        self.job_card = JobCard()
        lay.addWidget(self.job_card)
        lay.addSpacing(6)
        self.help_link = HelpLink()
        lay.addWidget(self.help_link)
        lay.addSpacing(6)
        self.credit = CreditLine()
        lay.addWidget(self.credit)

    def add_category(self, widget: QWidget) -> None:
        self.categories.addWidget(widget)

    def set_current(self, key: str, category: QWidget) -> None:
        for k, btn in self.nav.items():
            btn.set_checked(k == key)
        self.categories.setCurrentWidget(category)
