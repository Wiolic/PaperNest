"""侧栏（所有页共用，200px）：品牌行 → 四个图标入口 → 本页分类区 → 任务卡 → 署名。"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QGridLayout, QStackedWidget, QVBoxLayout, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.text import PAGES
from papernest.interfaces.gui.widgets.common import BrandRow, CreditLine, RoundedCard
from papernest.interfaces.gui.widgets.job_card import JobCard
from papernest.interfaces.gui.widgets.nav import IconNavButton

WIDTH = 200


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
        lay.addSpacing(8)
        self.credit = CreditLine()
        lay.addWidget(self.credit)

    def add_category(self, widget: QWidget) -> None:
        self.categories.addWidget(widget)

    def set_current(self, key: str, category: QWidget) -> None:
        for k, btn in self.nav.items():
            btn.set_checked(k == key)
        self.categories.setCurrentWidget(category)
