"""文献页（本段为空壳，见规格 10c 第 5 节）。"""

from __future__ import annotations

from papernest.interfaces.gui.pages.base import Page


class LibraryPage(Page):
    key = "library"
    title = "文献"
    side_heading = "标签"
    placeholder = "文献列表与详情在第 2 段实现。"
