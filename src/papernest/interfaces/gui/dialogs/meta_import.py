"""导入题录对话框与粘贴 DOI 的"待下载 / 只入题录"选项（规格 10e 第 8 节）。

对话框只显示 `MetaPlan` 并回报用户的勾选；调服务（plan、apply）由收件页在工作线程里做。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QHeaderView,
    QLabel,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.dialogs.tags import _dialog_buttons
from papernest.interfaces.gui.meta_data import (
    LLM_CONFIRM_THRESHOLD,
    llm_calls,
    notes_label,
    plan_counts,
    verdict_text,
)
from papernest.services.ingest_meta import MetaPlan

COLUMNS = ("", "标题", "年", "出处", "DOI", "判定")
DOI_TITLE_HINT = "（入库时向 Crossref 查询）"


def _note(text: str, color: str = theme.INK_2) -> QLabel:
    lab = QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(True)
    lab.setFont(theme.font(12.5))
    lab.setStyleSheet(f"color: {color};")
    return lab


class MetaImportDialog(QDialog):
    """题录导入预览：计数、逐条勾选、"按摘要写简版笔记"、入库。"""

    def __init__(self, plan: MetaPlan, *, source_name: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.plan = plan
        self.setWindowTitle("导入题录")
        self.resize(860, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        self.counts_label = QLabel(plan_counts(plan).text)
        self.counts_label.setFont(theme.font(14, weight=QFont.Weight.DemiBold))
        lay.addWidget(self.counts_label)
        if source_name:
            lay.addWidget(_note(source_name, theme.INK_3))

        self.table = QTableWidget(len(plan.items), len(COLUMNS))
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        head.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        head.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        head.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(3, 150)
        self.table.setColumnWidth(4, 170)
        self.table.setColumnWidth(5, 190)
        self.keys: list[str] = []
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
                it.title or DOI_TITLE_HINT,
                str(it.year) if it.year else "—",
                it.journal or "—",
                it.doi or "无 DOI",
                verdict_text(it.verdict, it.match, it.reason),
            ]
            for c, text in enumerate(cells, start=1):
                cell = QTableWidgetItem(text)
                cell.setToolTip("；".join([text, *it.warnings]) if it.warnings else text)
                if not can:
                    cell.setForeground(Qt.GlobalColor.gray)
                self.table.setItem(r, c, cell)
        lay.addWidget(self.table, 1)
        if plan.parse_errors:
            shown = "；".join(f"第 {e.line} 行：{e.message}" for e in plan.parse_errors[:3])
            more = len(plan.parse_errors) - 3
            tail = f"……另有 {more} 条" if more > 0 else ""
            lay.addWidget(
                _note(f"{len(plan.parse_errors)} 条没能解析，已跳过：{shown}{tail}", theme.DANGER)
            )

        self.notes_box = QCheckBox()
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
