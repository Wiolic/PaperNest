"""收件页（本段为空壳，见规格 10c 第 5 节）。"""

from __future__ import annotations

from papernest.interfaces.gui.pages.base import Page


class InboxPage(Page):
    key = "inbox"
    title = "收件"
    side_heading = "分类"
    placeholder = "收件箱在第 4 段实现。"
