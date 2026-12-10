"""写作页（本段为空壳，见规格 10c 第 5 节）。"""

from __future__ import annotations

from papernest.interfaces.gui.pages.base import Page


class WritingPage(Page):
    key = "writing"
    title = "写作"
    side_heading = "写作"
    placeholder = "Word、引文献与综述在第 5 段实现。"
