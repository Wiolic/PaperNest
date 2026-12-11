""" "+ 标签"的候选弹窗（规格 10c 第 5.2 节，设计稿 .pop）：输入即过滤词表，色点 + 名 + 篇数，
末项"新建标签'…'"；↑↓ 选、回车加入（弹窗不关，可连加）、输入为空时退格删最后一个、Esc 关闭。

弹窗只发信号（add / remove_last），写库由页面排进编辑队列。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QFrame, QLineEdit, QVBoxLayout, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.library_data import TagInfo
from papernest.interfaces.gui.widgets.text import draw_centered_text, text_width

ROW_H = 30
HEAD_H = 20
WIDTH = 236
COMMON_N = 8  # 无输入时"常用"列几个
MATCH_N = 9  # 有输入时最多列几个匹配
DOT = 9


@dataclass(frozen=True)
class Option:
    kind: str  # tag | new | head
    name: str
    count: int = 0


def build_options(tags: list[TagInfo], current: list[str], text: str) -> list[Option]:
    """候选项：无输入时"常用"（篇数前 8，排除已有）；有输入时包含匹配（大小写不敏感，前缀优先），
    输入与任何标签都不完全同名时末项"新建标签"。"""
    have = {t.casefold() for t in current}
    q = text.strip()
    pool = [t for t in tags if t.name.casefold() not in have]
    if not q:
        common = [t for t in pool if t.count > 0][:COMMON_N]
        if not common:
            return []
        return [Option("head", "常用")] + [Option("tag", t.name, t.count) for t in common]
    key = q.casefold()
    hits = [t for t in pool if key in t.name.casefold()]
    hits.sort(key=lambda t: (not t.name.casefold().startswith(key), -t.count, t.name.casefold()))
    out = [Option("tag", t.name, t.count) for t in hits[:MATCH_N]]
    exact = any(t.name.casefold() == key for t in tags) or key in have
    if not exact:
        out.append(Option("new", q))
    return out


def option_font() -> QFont:
    return theme.font(13)


class OptionList(QWidget):
    """自绘的候选列表（行数少，不用 QListView）。"""

    activated = Signal(int)

    def __init__(self, picker: TagPicker) -> None:
        super().__init__(picker)
        self.picker = picker
        self.options: list[Option] = []
        self.current = -1
        self.setMouseTracking(True)

    def set_options(self, options: list[Option]) -> None:
        self.options = options
        sel = [i for i, o in enumerate(options) if o.kind != "head"]
        self.current = sel[0] if sel else -1
        self.setFixedHeight(sum(self._row_h(o) for o in options) + (4 if options else 0))
        self.update()

    def _row_h(self, o: Option) -> int:
        return HEAD_H if o.kind == "head" else ROW_H

    def row_rect(self, i: int) -> QRectF:
        y = 2 + sum(self._row_h(o) for o in self.options[:i])
        return QRectF(0, y, self.width(), self._row_h(self.options[i]))

    def label_rect(self, i: int) -> QRectF:
        """文字所在的框（居中测试用）。"""
        r = self.row_rect(i)
        o = self.options[i]
        if o.kind == "head":
            return r.adjusted(8, 0, -8, 0)
        if o.kind == "new":
            return r.adjusted(8, 0, -8, 0)
        return r.adjusted(8 + DOT + 8, 0, -48, 0)

    def step(self, delta: int) -> None:
        sel = [i for i, o in enumerate(self.options) if o.kind != "head"]
        if not sel:
            return
        pos = sel.index(self.current) if self.current in sel else -1
        self.current = sel[max(0, min(len(sel) - 1, pos + delta))]
        self.update()

    def index_at(self, y: float) -> int:
        for i in range(len(self.options)):
            if self.row_rect(i).contains(QRectF(1, y, 1, 0).topLeft()):
                return i
        return -1

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        styler = self.picker.styler
        f = option_font()
        small = theme.font(11.5)
        for i, o in enumerate(self.options):
            r = self.row_rect(i)
            if o.kind == "head":
                if i > 0:
                    p.setPen(QPen(QColor(theme.LINE), 1))
                    y = r.top() + 0.5
                    p.drawLine(QPointF(r.left() + 2, y), QPointF(r.right() - 2, y))
                draw_centered_text(
                    p,
                    self.label_rect(i),
                    o.name,
                    small,
                    theme.INK_2,
                    align=Qt.AlignmentFlag.AlignLeft,
                )
                continue
            if i == self.current:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(theme.SEL_BG))
                p.drawRoundedRect(r, 7, 7)
            if o.kind == "new":
                lab = self.label_rect(i)
                prefix = "+ 新建标签 "
                draw_centered_text(p, lab, prefix, f, theme.INK_2, align=Qt.AlignmentFlag.AlignLeft)
                bold = theme.font(13, weight=QFont.Weight.DemiBold)
                lab2 = lab.adjusted(text_width(f, prefix), 0, 0, 0)
                draw_centered_text(
                    p, lab2, f"“{o.name}”", bold, theme.INK, align=Qt.AlignmentFlag.AlignLeft
                )
                continue
            st = styler(o.name)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(st.dot))
            top = round(r.center().y() - DOT / 2)
            p.drawRoundedRect(QRectF(r.left() + 8, top, DOT, DOT), 3, 3)
            draw_centered_text(
                p, self.label_rect(i), o.name, f, theme.INK, align=Qt.AlignmentFlag.AlignLeft
            )
            draw_centered_text(
                p,
                r.adjusted(0, 0, -8, 0),
                f"{o.count} 篇",
                small,
                theme.INK_2,
                align=Qt.AlignmentFlag.AlignRight,
            )
        p.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        i = self.index_at(event.position().y())
        if i >= 0 and self.options[i].kind != "head" and i != self.current:
            self.current = i
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        i = self.index_at(event.position().y())
        if (
            event.button() == Qt.MouseButton.LeftButton
            and i >= 0
            and self.options[i].kind != "head"
        ):
            self.activated.emit(i)


class TagPicker(QFrame):
    add = Signal(str)
    remove_last = Signal()
    closed = Signal()

    def __init__(
        self,
        tags: list[TagInfo],
        styler: theme.TagStyleLookup,
        current: list[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.tags = tags
        self.styler = styler
        self.current = list(current)
        self.setFixedWidth(WIDTH + 16)  # 两侧各 8px 给阴影
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(6)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("输入标签名…")
        self.edit.setFixedHeight(30)
        self.edit.setStyleSheet(
            f"QLineEdit {{ background: {theme.CARD}; border: 1.5px solid {theme.PRIMARY};"
            f" border-radius: 8px; padding: 0 9px; {theme.qss_font(option_font())} }}"
        )
        self.edit.installEventFilter(self)
        lay.addWidget(self.edit)
        self.list = OptionList(self)
        lay.addWidget(self.list)
        self.list.activated.connect(self._activate)
        self.edit.textChanged.connect(self._refresh)
        self._refresh()

    # ---- 数据 ----

    def options(self) -> list[Option]:
        return list(self.list.options)

    def current_option(self) -> Option | None:
        i = self.list.current
        return self.list.options[i] if 0 <= i < len(self.list.options) else None

    def set_current_tags(self, current: list[str]) -> None:
        self.current = list(current)
        self._refresh()

    def set_tags(self, tags: list[TagInfo]) -> None:
        self.tags = tags
        self._refresh()

    def _refresh(self) -> None:
        self.list.set_options(build_options(self.tags, self.current, self.edit.text()))
        self.adjustSize()

    # ---- 操作 ----

    def _activate(self, i: int) -> None:
        o = self.list.options[i]
        if o.kind == "head":
            return
        self.current.append(o.name)
        self.edit.clear()  # 会触发 _refresh
        self.add.emit(o.name)

    def accept_current(self) -> None:
        if self.list.current >= 0:
            self._activate(self.list.current)

    def eventFilter(self, obj: QObject, e: QEvent) -> bool:  # noqa: N802
        if obj is self.edit and e.type() == QEvent.Type.KeyPress:
            assert isinstance(e, QKeyEvent)
            k = e.key()
            if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.accept_current()
                return True
            if k == Qt.Key.Key_Down:
                self.list.step(1)
                return True
            if k == Qt.Key.Key_Up:
                self.list.step(-1)
                return True
            if k == Qt.Key.Key_Escape:
                self.close()
                return True
            if k == Qt.Key.Key_Backspace and not self.edit.text() and self.current:
                self.current.pop()
                self._refresh()
                self.remove_last.emit()
                return True
        return super().eventFilter(obj, e)

    def popup_at(self, pos: QPoint) -> None:
        parent = self.parentWidget()
        win = parent.window() if parent is not None else None
        if win is not None and win.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.move(pos - QPoint(8, 8))
        self.show()
        self.edit.setFocus()

    def closeEvent(self, event: object) -> None:  # noqa: N802
        self.closed.emit()
        super().closeEvent(event)  # type: ignore[arg-type]

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        # 简单的柔和阴影：几圈渐淡的圆角框
        for i in range(6, 0, -1):
            c = QColor(40, 35, 25, int(10 - i * 1.4))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(card.adjusted(-i, -i + 3, i, i + 3), 12 + i, 12 + i)
        p.setBrush(QColor(theme.CARD))
        p.setPen(QPen(QColor(theme.LINE), 1))
        p.drawRoundedRect(card.adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)
        p.end()
