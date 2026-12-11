"""写作页的自绘控件（规格 10c 第 5.4 节，第 5 段约定）。

侧栏行（Word / 引文献 / 综述，以及"最近""主题"的子行）、状态格、判断色块、下拉选择按钮、
可点的行（文档里的参考文献、插入引用的检索结果）。文字一律按墨迹居中（第 3.3 节）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.library_data import has_cjk
from papernest.interfaces.gui.widgets.icons import paint_icon
from papernest.interfaces.gui.widgets.inbox_list import (
    BADGE_H,
    BadgeStyle,
    badge_width,
    paint_badge,
)
from papernest.interfaces.gui.widgets.text import draw_centered_text, text_width

# ---- 侧栏行 ----

MAIN_H = 32
SUB_H = 28


@dataclass(frozen=True)
class SideItem:
    key: str
    label: str
    icon: str | None = None  # 有图标的是主行（32px），没有的是子行（28px，12.5px 次要字）
    trailing: str = ""  # 右侧弱字（篇数等）


class SideRows(QWidget):
    """侧栏里一组可点的行；当前项白底淡投影（同标签列表与收件分类）。"""

    clicked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.items: list[SideItem] = []
        self.active = ""
        self.hover = -1
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(0)

    def set_items(self, items: list[SideItem]) -> None:
        self.items = list(items)
        self.hover = -1
        h = sum(self._h(it) for it in items) + 2 * max(0, len(items) - 1)
        self.setFixedHeight(h)
        self.update()

    def set_active(self, key: str) -> None:
        self.active = key
        self.update()

    @staticmethod
    def _h(it: SideItem) -> int:
        return MAIN_H if it.icon else SUB_H

    def row_rect(self, i: int) -> QRectF:
        y = sum(self._h(it) + 2 for it in self.items[:i])
        return QRectF(0, y, self.width(), self._h(self.items[i]))

    def label_rect(self, i: int) -> QRectF:
        r = self.row_rect(i)
        it = self.items[i]
        left = r.left() + (34 if it.icon else 10)
        right = r.right() - 10 - (self._trail_w(it) + 8 if it.trailing else 0)
        return QRectF(left, r.top(), max(0.0, right - left), r.height())

    def _trail_w(self, it: SideItem) -> float:
        return text_width(self._trail_font(), it.trailing)

    @staticmethod
    def _trail_font() -> QFont:
        return theme.font(11.5, kind="latin")

    def _font(self, it: SideItem, active: bool) -> QFont:
        w = QFont.Weight.DemiBold if active else QFont.Weight.Normal
        return theme.font(13 if it.icon else 12.5, weight=w)

    def _row_at(self, pos: QPointF) -> int:
        for i in range(len(self.items)):
            if self.row_rect(i).contains(pos):
                return i
        return -1

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for i, it in enumerate(self.items):
            rect = self.row_rect(i)
            active = it.key == self.active
            p.setPen(Qt.PenStyle.NoPen)
            if active:
                p.setBrush(QColor(60, 50, 30, 20))
                p.drawRoundedRect(rect.adjusted(0, 1, 0, 1), 8, 8)
                p.setBrush(QColor(theme.CARD))
                p.drawRoundedRect(rect, 8, 8)
            elif i == self.hover:
                p.setBrush(QColor(255, 255, 255, 179))
                p.drawRoundedRect(rect, 8, 8)
            if it.icon:
                color = theme.DEEP_BLUE if active else theme.INK_3
                paint_icon(
                    p, QRectF(rect.left() + 10, rect.center().y() - 7.5, 15, 15), it.icon, color
                )
            if it.trailing:
                tw = self._trail_w(it)
                draw_centered_text(
                    p,
                    QRectF(rect.right() - 10 - tw, rect.top(), tw, rect.height()),
                    it.trailing,
                    self._trail_font(),
                    "#9A978E",
                    align=Qt.AlignmentFlag.AlignRight,
                )
            ink = theme.INK if active else ("#3A3934" if it.icon else theme.INK_2)
            draw_centered_text(
                p,
                self.label_rect(i),
                it.label,
                self._font(it, active),
                ink,
                align=Qt.AlignmentFlag.AlignLeft,
            )
        p.end()

    def mouseMoveEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        row = self._row_at(e.position())
        if row != self.hover:
            self.hover = row
            self.update()

    def leaveEvent(self, e: Any) -> None:  # noqa: N802
        self.hover = -1
        self.update()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        row = self._row_at(e.position())
        if row >= 0 and e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.items[row].key)


# ---- 状态格 ----


class StatCell(QWidget):
    """Word 状态四格之一：上大数字（拉丁 20px 粗）、下说明（12px 次要字）。"""

    def __init__(self, caption: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.value = "–"
        self.caption = caption
        self.value_color = theme.INK
        self.setFixedHeight(62)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(caption)

    def set_value(self, value: str, *, alert: bool = False) -> None:
        self.value = value
        self.value_color = "#B5552F" if alert else theme.INK
        self.update()

    def value_rect(self) -> QRectF:
        return QRectF(12, 8, self.width() - 24, 26)

    def caption_rect(self) -> QRectF:
        return QRectF(12, 36, self.width() - 24, 18)

    def value_font(self) -> QFont:
        kind = "cjk" if has_cjk(self.value) else "latin"
        size = 16 if has_cjk(self.value) else 20
        return theme.font(size, weight=QFont.Weight.DemiBold, kind=kind)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.PANEL))
        p.drawRoundedRect(QRectF(self.rect()), 12, 12)
        draw_centered_text(
            p,
            self.value_rect(),
            self.value,
            self.value_font(),
            self.value_color,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        draw_centered_text(
            p,
            self.caption_rect(),
            self.caption,
            theme.font(12),
            theme.INK_2,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        p.end()


# ---- 判断色块 ----

VERDICT_STYLE: dict[str, BadgeStyle] = {
    "support": BadgeStyle(theme.SUCCESS_BG, theme.SUCCESS),
    "contradict": BadgeStyle(theme.DANGER_BG, theme.DANGER),
    "unclear": BadgeStyle("#F6ECD2", "#7F6420"),
}
VERDICT_LABEL = {"support": "支持", "contradict": "相反", "unclear": "不确定"}


class VerdictBadge(QWidget):
    def __init__(self, verdict: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.verdict = verdict
        self.label = VERDICT_LABEL.get(verdict, verdict)
        self.setFixedSize(badge_width(self.label), BADGE_H)
        self.setAccessibleName(self.label)

    def label_rect(self) -> QRectF:
        return QRectF(self.rect())

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        style = VERDICT_STYLE.get(self.verdict, VERDICT_STYLE["unclear"])
        paint_badge(p, QRectF(self.rect()), self.label, style)
        p.end()


# ---- 下拉选择（设计稿 .sel / .doc） ----

SELECT_H = 30
_CARET_W = 14


class SelectButton(QWidget):
    """ "样式 ACS ▾"一类的下拉：前缀弱字 + 值 + 三角；dot=True 时值前一个绿点（Word 文档已连接）。

    点了发 clicked，由页面弹菜单。
    """

    clicked = Signal()

    def __init__(
        self,
        prefix: str = "",
        value: str = "",
        *,
        dot: bool = False,
        max_width: int = 320,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.prefix = prefix
        self.value = value
        self.dot = dot
        self.connected = True  # dot 为灰表示未连接
        self.max_w = max_width
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(SELECT_H)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._fit()

    @staticmethod
    def _font() -> QFont:
        return theme.font(12.5)

    def _value_font(self) -> QFont:
        return theme.font(12.5, kind="cjk" if has_cjk(self.value) else "latin")

    def _left(self) -> float:
        x = 12.0
        if self.dot:
            x += 14
        if self.prefix:
            x += text_width(self._font(), self.prefix) + 6
        return x

    def _fit(self) -> None:
        w = self._left() + text_width(self._value_font(), self.value) + 6 + _CARET_W + 10
        self.setFixedWidth(min(self.max_w, math.ceil(w)))
        self.setAccessibleName(f"{self.prefix} {self.value}".strip())
        self.update()

    def set_value(self, value: str) -> None:
        self.value = value
        self._fit()

    def set_connected(self, on: bool) -> None:
        self.connected = on
        self.update()

    def prefix_rect(self) -> QRectF:
        x = 12.0 + (14 if self.dot else 0)
        return QRectF(x, 0, text_width(self._font(), self.prefix), self.height())

    def value_rect(self) -> QRectF:
        left = self._left()
        return QRectF(left, 0, self.width() - left - _CARET_W - 10, self.height())

    def label_rect(self) -> QRectF:
        return self.value_rect()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor(theme.PRIMARY if self._hover else theme.LINE), 1))
        p.setBrush(QColor(theme.PANEL if self.dot else theme.CARD))
        p.drawRoundedRect(r, theme.R_CTRL, theme.R_CTRL)
        if self.dot:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#5BB07A" if self.connected else "#C9C5BA"))
            p.drawEllipse(QRectF(12, self.height() / 2 - 4, 8, 8))
        if self.prefix:
            draw_centered_text(
                p,
                self.prefix_rect(),
                self.prefix,
                self._font(),
                theme.INK_3,
                align=Qt.AlignmentFlag.AlignLeft,
            )
        vr = self.value_rect()
        fm_text = self.value
        if text_width(self._value_font(), fm_text) > vr.width():
            from PySide6.QtGui import QFontMetricsF

            fm_text = QFontMetricsF(self._value_font()).elidedText(
                fm_text, Qt.TextElideMode.ElideMiddle, vr.width()
            )
        draw_centered_text(
            p, vr, fm_text, self._value_font(), theme.INK, align=Qt.AlignmentFlag.AlignLeft
        )
        # 三角
        cx = self.width() - 10 - _CARET_W / 2
        cy = self.height() / 2 + 0.5
        p.setPen(QPen(QColor(theme.INK_2), 1.4))
        p.drawPolyline(
            [QPointF(cx - 3.5, cy - 2), QPointF(cx, cy + 1.8), QPointF(cx + 3.5, cy - 2)]
        )
        p.end()

    def enterEvent(self, e: Any) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, e: Any) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()


# ---- 可点的两行条目（文档里的参考文献、检索结果） ----


class ItemRow(QWidget):
    """左编号（可空）+ 标题（一行省略）+ 下一行弱字；右侧一段弱字（"3 处"、"已加入"）。

    danger=True 时整行红字（库里已没有）；selected 浅蓝底。点了发 clicked。
    """

    clicked = Signal()

    def __init__(
        self,
        title: str,
        meta: str = "",
        *,
        number: str = "",
        trailing: str = "",
        danger: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.title = title
        self.meta = meta
        self.number = number
        self.trailing = trailing
        self.danger = danger
        self.selected = False
        self.dimmed = False
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(48)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(title)
        self.setToolTip(title)

    def sizeHint(self) -> QSize:
        return QSize(200, 48)

    def set_state(
        self,
        *,
        selected: bool | None = None,
        trailing: str | None = None,
        dimmed: bool | None = None,
    ) -> None:
        if selected is not None:
            self.selected = selected
        if trailing is not None:
            self.trailing = trailing
        if dimmed is not None:
            self.dimmed = dimmed
        self.update()

    def _num_w(self) -> float:
        return 34.0 if self.number else 0.0

    def _trail_w(self) -> float:
        return text_width(theme.font(12), self.trailing) + 10 if self.trailing else 0.0

    def title_rect(self) -> QRectF:
        left = 10 + self._num_w()
        return QRectF(left, 6, self.width() - left - 10 - self._trail_w(), 20)

    def meta_rect(self) -> QRectF:
        left = 10 + self._num_w()
        return QRectF(left, 26, self.width() - left - 10 - self._trail_w(), 16)

    def trailing_rect(self) -> QRectF:
        w = self._trail_w() - 10
        return QRectF(self.width() - 10 - w, 0, w, self.height())

    def number_rect(self) -> QRectF:
        return QRectF(10, 6, 30, 20)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        from PySide6.QtGui import QFontMetricsF

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        if self.selected:
            p.setBrush(QColor(theme.SEL_BG))
            p.drawRoundedRect(QRectF(self.rect()), 10, 10)
        elif self._hover and not self.dimmed:
            p.setBrush(QColor("#F7F5F0"))
            p.drawRoundedRect(QRectF(self.rect()), 10, 10)
        ink = theme.DANGER if self.danger else (theme.INK_3 if self.dimmed else theme.INK)
        weak = theme.DANGER if self.danger else theme.INK_3
        if self.number:
            draw_centered_text(
                p,
                self.number_rect(),
                self.number,
                theme.font(13, weight=QFont.Weight.DemiBold, kind="latin"),
                theme.DANGER if self.danger else theme.DEEP_BLUE,
                align=Qt.AlignmentFlag.AlignLeft,
            )
        tf = theme.font(13, kind="cjk" if has_cjk(self.title) else "latin")
        tr = self.title_rect()
        title = QFontMetricsF(tf).elidedText(self.title, Qt.TextElideMode.ElideRight, tr.width())
        draw_centered_text(p, tr, title, tf, ink, align=Qt.AlignmentFlag.AlignLeft)
        if self.meta:
            mf = theme.font(11.5, kind="cjk" if has_cjk(self.meta) else "latin")
            mr = self.meta_rect()
            meta = QFontMetricsF(mf).elidedText(self.meta, Qt.TextElideMode.ElideRight, mr.width())
            draw_centered_text(p, mr, meta, mf, weak, align=Qt.AlignmentFlag.AlignLeft)
        if self.trailing:
            draw_centered_text(
                p,
                self.trailing_rect(),
                self.trailing,
                theme.font(12),
                theme.INK_3,
                align=Qt.AlignmentFlag.AlignRight,
            )
        # 底部分隔线
        p.setPen(QPen(QColor("#F0ECE3"), 1))
        p.drawLine(QPointF(6, self.height() - 0.5), QPointF(self.width() - 6, self.height() - 0.5))
        p.end()

    def enterEvent(self, e: Any) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, e: Any) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if (
            e.button() == Qt.MouseButton.LeftButton
            and not self.dimmed
            and self.rect().contains(e.position().toPoint())
        ):
            self.clicked.emit()


def caption_font() -> QFont:
    """卡片里的小标题（设计稿 .cap）：12.5px 粗、弱字。"""
    return theme.font(12.5, weight=QFont.Weight.DemiBold)
