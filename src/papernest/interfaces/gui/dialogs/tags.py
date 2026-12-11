"""标签管理：侧栏"⋯"菜单、输入新名的对话框、改名/合并/删除的预览对话框（规格 10c 第 5.2 节）。

改动库的操作一律先 plan 预览、用户确认后再 apply（CLAUDE.md 的 plan/apply 约定）。
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QCompleter,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.widgets.common import TextLine

SWATCH = 18
SWATCH_LEFT = 12  # 与菜单项文字左缘对齐


class SwatchRow(QWidget):
    """菜单里的 7 色色板；当前色外面一圈深色描边。"""

    picked = Signal(str)  # 色点色 #RRGGBB

    def __init__(self, current_dot: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.colors = [theme.TAG_PALETTE[i][2] for i in theme.TAG_PICKER]
        self.current = current_dot.upper()
        self.setFixedSize(QSize(SWATCH_LEFT + len(self.colors) * (SWATCH + 6) + 2, SWATCH + 12))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)

    def swatch_rect(self, i: int) -> QRectF:
        return QRectF(SWATCH_LEFT + i * (SWATCH + 6), 4, SWATCH, SWATCH)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for i, c in enumerate(self.colors):
            r = self.swatch_rect(i)
            if c == self.current:
                p.setPen(QPen(QColor(theme.INK), 1.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(r.adjusted(-2.75, -2.75, 2.75, 2.75), 8, 8)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c))
            p.drawRoundedRect(r, 6, 6)
        p.end()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        for i, c in enumerate(self.colors):
            if self.swatch_rect(i).adjusted(-3, -3, 3, 3).contains(e.position()):
                self.picked.emit(c)
                return


def menu_stylesheet() -> str:
    return f"""
QMenu {{
    background: {theme.CARD}; border: 1px solid {theme.LINE}; border-radius: 12px;
    padding: 8px; font-size: 13px;
}}
QMenu::item {{ height: 30px; padding: 0 10px; border-radius: 7px; color: {theme.INK}; }}
QMenu::item:selected {{ background: {theme.SEL_BG}; }}
QMenu::item:disabled {{ color: {theme.INK}; }}
QMenu::separator {{ height: 1px; background: {theme.LINE}; margin: 4px 2px; }}
"""


class TagMenu(QMenu):
    """侧栏标签的"⋯"菜单：改名…、颜色（7 色）、合并到另一个标签…、只看这个标签、删除标签…"""

    rename = Signal(str)
    merge = Signal(str)
    delete = Signal(str)
    only = Signal(str)
    color = Signal(str, str)

    def __init__(self, name: str, count: int, dot: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tag = name
        self.setStyleSheet(menu_stylesheet())
        self.setMinimumWidth(214)
        head = self.addAction(f"{name}    {count} 篇")
        f = head.font()
        f.setWeight(QFont.Weight.DemiBold)
        head.setFont(f)
        head.setEnabled(False)
        self.addSeparator()
        self.addAction("改名…").triggered.connect(lambda: self.rename.emit(name))
        label = QWidgetAction(self)
        holder = QWidget()
        hl = QHBoxLayout(holder)
        hl.setContentsMargins(SWATCH_LEFT, 2, 0, 0)
        hl.addWidget(TextLine("颜色", theme.font(11.5), theme.INK_2, height=18))
        label.setDefaultWidget(holder)
        self.addAction(label)
        self.swatches = SwatchRow(dot)
        sw = QWidgetAction(self)
        sw.setDefaultWidget(self.swatches)
        self.addAction(sw)
        self.swatches.picked.connect(self._picked)
        self.addAction("合并到另一个标签…").triggered.connect(lambda: self.merge.emit(name))
        self.addAction("只看这个标签").triggered.connect(lambda: self.only.emit(name))
        self.addSeparator()
        self.addAction("删除标签…（先预览）").triggered.connect(lambda: self.delete.emit(name))

    def _picked(self, color: str) -> None:
        self.color.emit(self.tag, color)
        self.close()


def _dialog_buttons(
    ok_text: str, *, danger: bool = False
) -> tuple[QHBoxLayout, QPushButton, QPushButton]:
    row = QHBoxLayout()
    row.addStretch(1)
    cancel = QPushButton("取消")
    cancel.setFixedHeight(30)
    ok = QPushButton(ok_text)
    ok.setFixedHeight(30)
    ok.setDefault(True)
    if danger:
        ok.setStyleSheet(
            f"QPushButton {{ background: {theme.DANGER_BG}; border-color: {theme.DANGER_BG};"
            f" color: {theme.DANGER}; }}"
        )
    else:
        ok.setProperty("primary", True)
    row.addWidget(cancel)
    row.addWidget(ok)
    return row, ok, cancel


class NameDialog(QDialog):
    """输入一个标签名（改名的新名、合并的目标）；merge 时给出已有标签的补全。"""

    def __init__(
        self,
        title: str,
        prompt: str,
        initial: str = "",
        *,
        choices: list[str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(360)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(TextLine(prompt, theme.font(13), theme.INK, height=20))
        self.edit = QLineEdit(initial)
        self.edit.setFixedHeight(32)
        self.edit.selectAll()
        if choices:
            comp = QCompleter(choices, self)
            comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            comp.setFilterMode(Qt.MatchFlag.MatchContains)
            self.edit.setCompleter(comp)
        lay.addWidget(self.edit)
        row, self.ok, cancel = _dialog_buttons("下一步：预览")
        lay.addLayout(row)
        cancel.clicked.connect(self.reject)
        self.ok.clicked.connect(self._accept)
        self.edit.textChanged.connect(lambda s: self.ok.setEnabled(bool(s.strip())))
        self.ok.setEnabled(bool(initial.strip()))

    def _accept(self) -> None:
        if self.edit.text().strip():
            self.accept()

    def value(self) -> str:
        return self.edit.text().strip()


class PlanDialog(QDialog):
    """预览：要改动多少篇、前 20 篇是哪些，确认后才执行。"""

    def __init__(
        self,
        title: str,
        summary: str,
        citekeys: list[str],
        affected: int,
        *,
        ok_text: str,
        danger: bool = False,
        notes: list[str] | None = None,
        extra: QWidget | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        head = QLabel(summary)
        head.setTextFormat(Qt.TextFormat.PlainText)
        head.setWordWrap(True)
        head.setFont(theme.font(14, weight=QFont.Weight.DemiBold))
        lay.addWidget(head)
        for n in notes or []:
            lab = QLabel(n)
            lab.setTextFormat(Qt.TextFormat.PlainText)
            lab.setWordWrap(True)
            lab.setStyleSheet(f"color: {theme.INK_2};")
            lab.setFont(theme.font(12.5))
            lay.addWidget(lab)
        if citekeys:
            more = affected - len(citekeys)
            lines = list(citekeys) + ([f"……另有 {more} 篇"] if more > 0 else [])
            box = QLabel("\n".join(lines))
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setFont(theme.font(12, kind="latin"))
            box.setStyleSheet(
                f"background: {theme.PANEL}; border: 1px solid {theme.LINE};"
                f" border-radius: 9px; padding: 8px 10px; color: {theme.INK_2};"
            )
            box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lay.addWidget(box)
        if extra is not None:
            lay.addWidget(extra)
        row, self.ok, cancel = _dialog_buttons(ok_text, danger=danger)
        lay.addLayout(row)
        cancel.clicked.connect(self.reject)
        self.ok.clicked.connect(self.accept)
