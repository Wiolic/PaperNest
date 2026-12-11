"""设置页的自绘控件（规格 10c 第 5.5 节，第 6 段约定）：开关、状态色块、卡片。

文字一律按墨迹居中（第 3.3 节），新控件已加进 tests/gui/test_text_centering.py。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QVBoxLayout, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.text import draw_centered_text, text_width

TOGGLE_W, TOGGLE_H = 34, 20


class Toggle(QWidget):
    """开关（设计稿 .tg）：开为主色、关为灰；点了即切换并发 toggled。"""

    toggled = Signal(bool)

    def __init__(self, on: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on = on
        self.setFixedSize(TOGGLE_W, TOGGLE_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def is_on(self) -> bool:
        return self._on

    def set_on(self, on: bool, *, emit: bool = False) -> None:
        if on == self._on:
            return
        self._on = on
        self.update()
        if emit:
            self.toggled.emit(on)

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self.set_on(not self._on, emit=True)

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        if e.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return):
            self.set_on(not self._on, emit=True)
            return
        super().keyPressEvent(e)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        track = theme.PRIMARY if self._on else "#DDD8CC"
        if not self.isEnabled():
            track = theme.LINE
        p.setBrush(QColor(track))
        p.drawRoundedRect(QRectF(0, 0, TOGGLE_W, TOGGLE_H), TOGGLE_H / 2, TOGGLE_H / 2)
        p.setBrush(QColor(theme.CARD))
        x = TOGGLE_W - 18 if self._on else 2
        p.drawEllipse(QRectF(x, 2, 16, 16))
        p.end()


# ---- 状态色块：圆点 + 字（已设置 / 未设置 / 已配对…） ----

PILL_H = 24
_STYLES = {
    "ok": (theme.SUCCESS_BG, theme.SUCCESS),
    "off": (theme.PANEL, theme.INK_2),
    "warn": ("#F6ECD2", "#7F6420"),
}


def pill_font() -> QFont:
    return theme.font(12.5, weight=QFont.Weight.Medium)


class StatusPill(QWidget):
    def __init__(self, text: str = "", tone: str = "off", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.label = ""
        self.tone = tone
        self.setFixedHeight(PILL_H)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.set_status(text, tone)

    def set_status(self, text: str, tone: str) -> None:
        self.label = text
        self.tone = tone if tone in _STYLES else "off"
        self.setFixedWidth(math.ceil(text_width(pill_font(), text)) + 34)
        self.setAccessibleName(text)
        self.update()

    def label_rect(self) -> QRectF:
        return QRectF(22, 0, self.width() - 32, PILL_H)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        bg, fg = _STYLES[self.tone]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(bg))
        p.drawRoundedRect(QRectF(self.rect()), 8, 8)
        p.setBrush(QColor(fg))
        p.drawEllipse(QRectF(10, PILL_H / 2 - 3, 6, 6))
        draw_centered_text(
            p, self.label_rect(), self.label, pill_font(), fg, align=Qt.AlignmentFlag.AlignLeft
        )
        p.end()


# ---- 卡片 ----


class SettingsCard(QFrame):
    """白底细边圆角卡片：标题行 + 内容（body_layout）。"""

    def __init__(self, title: str = "", note: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("settings-card")
        self.setStyleSheet(
            f"#settings-card {{ background: {theme.CARD}; border: 1px solid {theme.LINE};"
            f" border-radius: 14px; }}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 16)
        lay.setSpacing(10)
        self.title_line: TextLine | None = None
        if title:
            self.title_line = TextLine(
                title, theme.font(14.5, weight=QFont.Weight.DemiBold), theme.INK, height=22
            )
            lay.addWidget(self.title_line)
        if note:
            lay.addWidget(note_label(note))
        self.body_layout = lay


def note_label(text: str, color: str = theme.INK_2, size: float = 12.5) -> QLabel:
    """可换行的说明字（纯文本）。"""
    lab = QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(True)
    lab.setFont(theme.font(size))
    lab.setStyleSheet(f"color: {color}; background: transparent; border: none;")
    return lab
