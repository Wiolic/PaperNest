"""收件多选时右侧的批量面板：按类分组，每组一行"色块 · N 条"和该类可批量做的按钮。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QKeyEvent
from PySide6.QtWidgets import QFrame, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.inbox_data import (
    BATCH_ACTIONS,
    BATCH_NOTE,
    InboxRow,
    group_by_kind,
)
from papernest.interfaces.gui.widgets.buttons import ActionButton, BarButton
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.detail import CORNER_RESERVE
from papernest.interfaces.gui.widgets.inbox_list import KindBadge


class BatchPanel(QWidget):
    action = Signal(str, str)  # (kind, key)
    clear_requested = Signal()
    escape_pressed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(26, 22, 26, 18)
        outer.setSpacing(14)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, CORNER_RESERVE, 0)  # 右上角是整块详情的固定与 ×
        self.title = TextLine(
            "", theme.font(20, weight=QFont.Weight.DemiBold), theme.INK, height=32
        )
        head.addWidget(self.title, 1)
        self.clear_btn = ActionButton("取消选择")
        self.clear_btn.clicked.connect(self.clear_requested.emit)
        head.addWidget(self.clear_btn)
        outer.addLayout(head)
        self.hint = TextLine(
            "Ctrl 点选加减一条，Shift 点选连选一段，Ctrl+A 全选当前分类，Esc 取消多选",
            theme.font(12),
            theme.INK_3,
            height=18,
        )
        outer.addWidget(self.hint)
        self.groups = QWidget()
        self.groups_lay = QVBoxLayout(self.groups)
        self.groups_lay.setContentsMargins(0, 0, 0, 0)
        self.groups_lay.setSpacing(10)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self.groups)
        outer.addWidget(scroll, 1)
        self.buttons: dict[tuple[str, str], BarButton] = {}

    def fill(self, rows: list[InboxRow]) -> None:
        while self.groups_lay.count():
            it = self.groups_lay.takeAt(0)
            w = it.widget() if it is not None else None
            if w is not None:
                w.hide()
                w.deleteLater()
        self.buttons = {}
        self.title.set_text(f"已选 {len(rows)} 项")
        for kind, picked in group_by_kind(rows).items():
            card = QFrame()
            card.setObjectName("batch-card")
            card.setStyleSheet(
                f"#batch-card {{ background: {theme.PANEL_2}; border-radius: 10px; }}"
            )
            cl = QVBoxLayout(card)
            cl.setContentsMargins(14, 10, 14, 10)
            cl.setSpacing(6)
            top = QHBoxLayout()
            top.setSpacing(8)
            top.addWidget(KindBadge.for_kind(kind))
            top.addWidget(TextLine(f"{len(picked)} 条", theme.font(13), theme.INK_2, height=38))
            top.addStretch(1)
            btns = QHBoxLayout()  # 查新的按钮多，另起一行；其余类按钮留在色块同一行
            btns.setSpacing(8)
            for n, (key, text) in enumerate(BATCH_ACTIONS.get(kind, ())):
                variant = "danger" if key == "discard" else ("go" if n == 0 else "normal")
                if kind == "hit":  # 两条入库路径并列为主按钮，按钮上写选中条数
                    variant = "go" if key in ("meta", "want") else "normal"
                    if key in ("meta", "want", "export"):
                        text = f"{text}（{len(picked)}）" if key != "export" else text
                b = BarButton(text, variant=variant, large=True)
                b.clicked.connect(lambda _=False, k=kind, a=key: self.action.emit(k, a))
                (btns if kind == "hit" else top).addWidget(b)
                self.buttons[(kind, key)] = b
            cl.addLayout(top)
            if kind == "hit":
                btns.addStretch(1)
                cl.addLayout(btns)
            note = BATCH_NOTE.get(kind)
            if note:
                cl.addWidget(TextLine(note, theme.font(12), theme.INK_3, height=18))
            for r in picked[:6]:
                cl.addWidget(TextLine(r.title, theme.font(12), theme.INK_2, height=18))
            if len(picked) > 6:
                cl.addWidget(
                    TextLine(f"…另 {len(picked) - 6} 条", theme.font(12), theme.INK_3, height=18)
                )
            self.groups_lay.addWidget(card)
        self.groups_lay.addStretch(1)

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        if e.key() == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
            return
        super().keyPressEvent(e)

    def set_busy(self, busy: bool) -> None:
        for b in self.buttons.values():
            b.setEnabled(not busy)
