"""导入题录对话框与粘贴 DOI 的"待下载 / 只入题录"选项（规格 10e 第 8 节）。

对话框只显示 `MetaPlan` 并回报用户的勾选；调服务（plan、apply）由收件页在工作线程里做。
"""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFrame,
    QHeaderView,
    QLabel,
    QRadioButton,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.dialogs.tags import _dialog_buttons
from papernest.interfaces.gui.library_data import has_cjk
from papernest.interfaces.gui.meta_data import (
    LLM_CONFIRM_THRESHOLD,
    VERDICT_TEXT,
    llm_calls,
    notes_label,
    plan_counts,
    verdict_text,
)
from papernest.interfaces.gui.widgets.check import CheckBox, box_rect, paint_check
from papernest.interfaces.gui.widgets.common import RoundedCard, TextLine
from papernest.interfaces.gui.widgets.inbox_list import (
    BADGE_H,
    BadgeStyle,
    badge_width,
    paint_badge,
)
from papernest.interfaces.gui.widgets.paper_list import (
    CELL_INK,
    HEADER_H,
    PAD,
    ROW_HOVER,
    ROW_HOVER_BAR,
    ROW_LINE,
    header_font,
    latin,
    title_font,
)
from papernest.interfaces.gui.widgets.text import draw_centered_text, text_width
from papernest.services.ingest_meta import MetaPlan, MetaPlanItem

COLUMNS = ("", "标题", "年", "出处", "DOI", "判定")
DOI_TITLE_HINT = "（入库时向 Crossref 查询）"
NO_TITLE = "（无标题）"
ROW_H = 40
# (列, 初始宽度)；标题列占满剩余
COL_WIDTHS = {0: 38, 2: 56, 3: 140, 4: 150}
NEUTRAL_BADGE = BadgeStyle("#ECEAE4", "#55524A")
VERDICT_BADGE = {
    "new": BadgeStyle(theme.SUCCESS_BG, theme.SUCCESS),
    "duplicate": NEUTRAL_BADGE,
    "invalid": BadgeStyle(theme.DANGER_BG, theme.DANGER),
}
_Index = QModelIndex | QPersistentModelIndex


def _note(text: str, color: str = theme.INK_2) -> QLabel:
    lab = QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(True)
    lab.setStyleSheet(f"color: {color}; {theme.qss_font(theme.font(12.5))}")
    return lab


# ---- 表格：与文献页同一套画法（无网格线、行分隔细线、悬停整行浅蓝）----


class MetaHeader(QHeaderView):
    """列头：弱字中粗，格间细竖线，底边一条线；不可点（这里不排序）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.labels = list(COLUMNS)
        self.setSectionsClickable(False)
        self.setHighlightSections(False)
        self.setFixedHeight(HEADER_H)
        self.setStyleSheet("QHeaderView { background: transparent; border: none; }")

    def label_rect(self, logical: int) -> QRectF:
        x = self.sectionViewportPosition(logical)
        return QRectF(x + PAD, 0, self.sectionSize(logical) - PAD * 2, HEADER_H - 1)

    def paintSection(self, painter: QPainter, rect: QRect, logical: int) -> None:  # noqa: N802
        painter.save()
        r = QRectF(rect)
        painter.fillRect(r, QColor(theme.CARD))
        if 0 < logical < self.count() - 1:
            painter.fillRect(
                QRectF(r.right(), r.top() + 7, 1, r.height() - 14), QColor(theme.COL_RULE)
            )
        painter.fillRect(QRectF(r.left(), r.bottom(), r.width(), 1), QColor(theme.LINE_2))
        draw_centered_text(
            painter,
            self.label_rect(logical).translated(0, r.top()),
            self.labels[logical],
            header_font(False),
            theme.INK_3,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        painter.restore()

    def sizeHint(self) -> QSize:
        return QSize(super().sizeHint().width(), HEADER_H)


class MetaTable(QTableWidget):
    """导入预览表。第 0 列的 QTableWidgetItem 存勾选状态；点一行任意处切换勾选（只对"新"）。"""

    def __init__(self, items: list[MetaPlanItem], parent: QWidget | None = None) -> None:
        super().__init__(len(items), len(COLUMNS), parent)
        self.plan_items = items
        self.hover_row = -1
        self.header_view = MetaHeader(self)
        self.setHorizontalHeader(self.header_view)
        head = self.header_view
        head.setMinimumSectionSize(30)
        head.setStretchLastSection(False)
        for c in range(len(COLUMNS)):
            mode = QHeaderView.ResizeMode.Stretch if c == 1 else QHeaderView.ResizeMode.Interactive
            head.setSectionResizeMode(c, mode)
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        for c, w in COL_WIDTHS.items():
            self.setColumnWidth(c, w)
        self.setColumnWidth(5, verdict_col_width(items))
        vh = self.verticalHeader()
        vh.setVisible(False)
        vh.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vh.setDefaultSectionSize(ROW_H)
        self.setShowGrid(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWordWrap(False)
        self.setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(20)
        self.setStyleSheet(f"QTableWidget {{ background: {theme.CARD}; border: none; }}")
        self.setItemDelegate(MetaRowDelegate(self))

    def checkable(self, row: int) -> bool:
        item = self.item(row, 0)
        return item is not None and bool(item.flags() & Qt.ItemFlag.ItemIsUserCheckable)

    def toggle(self, row: int) -> None:
        if not self.checkable(row):
            return
        item = self.item(row, 0)
        assert item is not None
        on = item.checkState() == Qt.CheckState.Checked
        item.setCheckState(Qt.CheckState.Unchecked if on else Qt.CheckState.Checked)

    def _set_hover(self, row: int) -> None:
        if row != self.hover_row:
            self.hover_row = row
            self.viewport().setCursor(
                Qt.CursorShape.PointingHandCursor
                if self.checkable(row)
                else Qt.CursorShape.ArrowCursor
            )
            self.viewport().update()

    def mouseMoveEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        self._set_hover(self.rowAt(int(e.position().y())))
        super().mouseMoveEvent(e)

    def leaveEvent(self, e: Any) -> None:  # noqa: N802
        self._set_hover(-1)
        super().leaveEvent(e)

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            row = self.rowAt(int(e.position().y()))
            if row >= 0:
                self.setCurrentCell(row, 0)
                self.toggle(row)
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        if e.key() == Qt.Key.Key_Space and self.currentRow() >= 0:
            self.toggle(self.currentRow())
            return
        super().keyPressEvent(e)


class MetaRowDelegate(QStyledItemDelegate):
    def __init__(self, view: MetaTable) -> None:
        super().__init__(view)
        self.view = view

    def sizeHint(self, option: QStyleOptionViewItem, index: _Index) -> QSize:  # noqa: N802
        return QSize(60, ROW_H)

    def editorEvent(self, *_a: Any) -> bool:  # noqa: N802
        return False  # 勾选由表格的点击处理，免得默认的勾选框命中区再切一次

    def paint(self, p: QPainter, option: QStyleOptionViewItem, index: _Index) -> None:
        r = index.row()
        if not 0 <= r < len(self.view.plan_items):
            return
        it = self.view.plan_items[r]
        can = it.verdict == "new"
        rect = QRectF(option.rect)  # type: ignore[attr-defined]
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        hovered = r == self.view.hover_row
        if hovered:
            p.fillRect(rect, QColor(ROW_HOVER))
            if index.column() == 0:
                p.fillRect(QRectF(rect.left(), rect.top(), 3, rect.height()), QColor(ROW_HOVER_BAR))
        p.fillRect(QRectF(rect.left(), rect.bottom(), rect.width(), 1), QColor(ROW_LINE))
        cell = rect.adjusted(PAD, 0, -PAD, -1)
        col = index.column()
        left = Qt.AlignmentFlag.AlignLeft
        if col == 0:
            item = self.view.item(r, 0)
            on = item is not None and item.checkState() == Qt.CheckState.Checked
            paint_check(p, box_rect(rect.adjusted(2, 0, 0, -1)), on, enabled=can, hover=hovered)
        elif col == 1:
            if it.title:
                color = theme.INK if can else theme.INK_3
                draw_centered_text(p, cell, it.title, title_font(it.title), color, align=left)
            else:
                draw_centered_text(
                    p, cell, title_hint(it), theme.font(12.5), theme.INK_3, align=left
                )
        elif col == 2:
            text = str(it.year) if it.year else "—"
            color = CELL_INK if it.year and can else theme.INK_3
            draw_centered_text(p, cell, text, latin(13), color, align=left)
        elif col == 3:
            text = it.journal or "—"
            f = theme.font(12.5) if has_cjk(text) else latin(12.5)
            color = theme.INK_2 if it.journal and can else theme.INK_3
            draw_centered_text(p, cell, text, f, color, align=left)
        elif col == 4:
            if it.doi:
                color = theme.INK_2 if can else theme.INK_3
                draw_centered_text(p, cell, it.doi, latin(12), color, align=left)
            else:
                draw_centered_text(p, cell, "无 DOI", theme.font(12), theme.INK_3, align=left)
        else:
            self._paint_verdict(p, cell, it)
        p.restore()

    def _paint_verdict(self, p: QPainter, cell: QRectF, it: MetaPlanItem) -> None:
        label = VERDICT_TEXT.get(it.verdict, it.verdict)
        style = VERDICT_BADGE.get(it.verdict, NEUTRAL_BADGE)
        w = badge_width(label)
        y = math.floor(cell.top() + (cell.height() - BADGE_H) / 2)
        paint_badge(p, QRectF(cell.left(), y, w, BADGE_H), label, style)
        x = cell.left() + w + 6
        text = verdict_note(it)
        if not text or x >= cell.right():
            return
        f = theme.font(12) if has_cjk(text) else latin(12)
        draw_centered_text(
            p,
            QRectF(x, cell.top(), cell.right() - x, cell.height()),
            text,
            f,
            theme.INK_3,
            align=Qt.AlignmentFlag.AlignLeft,
        )


def title_hint(it: MetaPlanItem) -> str:
    """没有标题时的占位：粘贴的 DOI 入库时才查标题；其余（如文件里缺标题的无效条目）写"无标题"。"""
    return DOI_TITLE_HINT if it.verdict == "new" and it.key.startswith("doi:") else NO_TITLE


def verdict_note(it: MetaPlanItem) -> str:
    """判定色块后面的弱字：原因（已在库的原因里已带 citekey）；没有原因时写命中的 citekey。"""
    return it.reason or (it.match if it.verdict == "duplicate" else None) or ""


def verdict_col_width(items: list[MetaPlanItem]) -> int:
    """判定列按内容定宽：色块 + 原因，90–220；更长的省略，悬停看全文。"""
    widest = 0.0
    for it in items:
        note = verdict_note(it)
        w = badge_width(VERDICT_TEXT.get(it.verdict, it.verdict))
        if note:
            w += 6 + text_width(theme.font(12) if has_cjk(note) else latin(12), note)
        widest = max(widest, w)
    return max(90, min(220, math.ceil(widest) + PAD * 2 + 4))


class MetaImportDialog(QDialog):
    """题录导入预览：计数、逐条勾选、"按摘要写简版笔记"、入库。"""

    def __init__(self, plan: MetaPlan, *, source_name: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.plan = plan
        self.setWindowTitle("导入题录")
        self.setObjectName("meta-import")
        self.setStyleSheet(f"#meta-import {{ background: {theme.WINDOW_BG}; }}")
        self.resize(1000, 580)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)
        self.counts_label = TextLine(
            plan_counts(plan).text, theme.font(15, weight=QFont.Weight.DemiBold), height=24
        )
        lay.addWidget(self.counts_label)
        if source_name:
            lay.addWidget(TextLine(source_name, latin(12), theme.INK_3, height=18))

        card = RoundedCard(radius=theme.R_CARD)
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(8, 6, 8, 8)
        self.keys: list[str] = []
        self.table = MetaTable(list(plan.items))
        for r, it in enumerate(plan.items):
            self.keys.append(it.key)
            box = QTableWidgetItem()
            can = it.verdict == "new"
            flags = Qt.ItemFlag.ItemIsEnabled
            if can:
                flags |= Qt.ItemFlag.ItemIsUserCheckable
            box.setFlags(flags)
            box.setCheckState(
                Qt.CheckState.Checked if it.selected_default else Qt.CheckState.Unchecked
            )
            self.table.setItem(r, 0, box)
            cells = [
                it.title or title_hint(it),
                str(it.year) if it.year else "—",
                it.journal or "—",
                it.doi or "无 DOI",
                verdict_text(it.verdict, it.match, it.reason),
            ]
            for c, text in enumerate(cells, start=1):
                cell = QTableWidgetItem(text)
                cell.setFlags(Qt.ItemFlag.ItemIsEnabled)
                cell.setToolTip("；".join([text, *it.warnings]) if it.warnings else text)
                self.table.setItem(r, c, cell)
        card_lay.addWidget(self.table)
        lay.addWidget(card, 1)
        if plan.parse_errors:
            shown = "；".join(f"第 {e.line} 行：{e.message}" for e in plan.parse_errors[:3])
            more = len(plan.parse_errors) - 3
            tail = f"……另有 {more} 条" if more > 0 else ""
            lay.addWidget(
                _note(f"{len(plan.parse_errors)} 条没能解析，已跳过：{shown}{tail}", theme.DANGER)
            )

        self.notes_box: QCheckBox = CheckBox()
        self.notes_box.setChecked(plan.write_notes)
        self.notes_box.setToolTip("只存题录时不调 LLM；勾上则每条按摘要写一份简版笔记")
        lay.addWidget(self.notes_box)
        self.hint = _note("")
        lay.addWidget(self.hint)
        row, self.ok, cancel = _dialog_buttons("入库")
        lay.addLayout(row)
        cancel.clicked.connect(self.reject)
        self.ok.clicked.connect(self.accept)
        self.table.itemChanged.connect(lambda _i: self._refresh())
        self.notes_box.toggled.connect(lambda _on: self._refresh())
        self._refresh()

    # ---- 状态 ----

    def selected_keys(self) -> list[str]:
        out: list[str] = []
        for r, key in enumerate(self.keys):
            item = self.table.item(r, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                out.append(key)
        return out

    def write_notes(self) -> bool:
        return self.notes_box.isChecked()

    def llm_calls(self) -> int:
        return llm_calls(self.plan, set(self.selected_keys()), self.write_notes())

    def needs_llm_confirm(self) -> bool:
        return self.llm_calls() > LLM_CONFIRM_THRESHOLD

    def _refresh(self) -> None:
        picked = set(self.selected_keys())
        self.notes_box.setText(notes_label(self.plan, picked))
        self.ok.setEnabled(bool(picked))
        self.ok.setText(f"入库 {len(picked)} 条" if picked else "入库")
        self.table.viewport().update()
        calls = self.llm_calls()
        if calls > LLM_CONFIRM_THRESHOLD:
            self.hint.setText(
                f"将调用 LLM 约 {calls} 次（超过 {LLM_CONFIRM_THRESHOLD} 次，入库前会再确认一次）。"
            )
        elif self.write_notes():
            self.hint.setText(f"将调用 LLM 约 {calls} 次，笔记会标“仅据摘要，未读全文”。")
        else:
            self.hint.setText(
                "只存题录：不调 LLM，笔记标“只有题录，还没有笔记”，摘要（如有）存进“摘要”小节。"
            )


class DoiAddChoice(QWidget):
    """粘贴 DOI 预览里的单选："加入待下载"（默认）/"只入题录（直接入库）"。"""

    WANT = "want"
    META = "meta"

    def __init__(self, n_dois: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(6)
        self.want_radio = QRadioButton("加入待下载（之后用协助下载取 PDF）")
        self.meta_radio = QRadioButton("只入题录（直接入库，不要 PDF）")
        self.want_radio.setChecked(True)
        group = QButtonGroup(self)
        group.addButton(self.want_radio)
        group.addButton(self.meta_radio)
        lay.addWidget(self.want_radio)
        lay.addWidget(self.meta_radio)
        self.notes_box = QCheckBox(f"按摘要写简版笔记（约 {n_dois} 次 LLM）")
        self.notes_box.setChecked(True)
        self.notes_box.setEnabled(False)
        lay.addWidget(self.notes_box)
        self.meta_radio.toggled.connect(self.notes_box.setEnabled)

    def mode(self) -> str:
        return self.META if self.meta_radio.isChecked() else self.WANT

    def write_notes(self) -> bool:
        return self.meta_radio.isChecked() and self.notes_box.isChecked()
