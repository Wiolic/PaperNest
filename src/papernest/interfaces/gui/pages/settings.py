"""设置页（本段为空壳，见规格 10c 第 5 节）。"""

from __future__ import annotations

from papernest.interfaces.gui.pages.base import Page


class SettingsPage(Page):
    key = "settings"
    title = "设置"
    side_heading = "设置"
    placeholder = "各项设置在第 6 段实现。"
