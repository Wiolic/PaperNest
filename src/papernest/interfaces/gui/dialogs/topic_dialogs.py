"""综述块的对话框（规格 10c 第 5.4 节，第 5 段约定）：新建 / LLM 起草、保存前的 diff。

对话框只收集输入与展示，不做任何读写；校验与保存都在 `services.topics`。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.writing_data import split_list
from papernest.services.topics import TopicSavePlan

MONO_FAMILIES = ["Cascadia Mono", "Consolas", "Microsoft YaHei UI"]


@dataclass(frozen=True)
class NewTopicInput:
    name: str
    tags: list[str]
    keyword_regex: str
    draft: bool


def mono_font(px: float = 13) -> QFont:
    f = QFont()
    f.setFamilies(MONO_FAMILIES)
    f.setPointSizeF(px * 0.75)
    return f


def _buttons(ok_text: str) -> tuple[QHBoxLayout, QPushButton, QPushButton]:
    row = QHBoxLayout()
    row.addStretch(1)
    cancel = QPushButton("取消")
    cancel.setFixedHeight(30)
    ok = QPushButton(ok_text)
    ok.setFixedHeight(30)
    ok.setDefault(True)
    ok.setProperty("primary", True)
    row.addWidget(cancel)
    row.addWidget(ok)
    return row, ok, cancel


def _caption(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setFont(theme.font(12.5, weight=QFont.Weight.DemiBold))
    lab.setStyleSheet(f"color: {theme.INK_2};")
    return lab


class NewTopicDialog(QDialog):
    """新建综述：主题名、标签、关键词正则、是否让 LLM 起草。

    fixed_name 给了就是"LLM 起草…"：名字固定为当前主题，且一定起草。
    """

    def __init__(
        self,
        *,
        fixed_name: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.fixed = fixed_name is not None
        self.setWindowTitle("LLM 起草综述" if self.fixed else "新建综述")
        self.setMinimumWidth(440)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(8)
        lay.addWidget(_caption("主题名"))
        self.name = QLineEdit(fixed_name or "")
        self.name.setFixedHeight(32)
        self.name.setReadOnly(self.fixed)
        lay.addWidget(self.name)
        lay.addWidget(_caption("标签（逗号分隔，命中任一即可）"))
        self.tags = QLineEdit()
        self.tags.setFixedHeight(32)
        lay.addWidget(self.tags)
        lay.addWidget(_caption("关键词正则（匹配标题、体系与关键词）"))
        self.regex = QLineEdit()
        self.regex.setFixedHeight(32)
        lay.addWidget(self.regex)
        self.draft = QCheckBox("让 LLM 起草")
        self.draft.setChecked(self.fixed)
        self.draft.setEnabled(not self.fixed)
        lay.addWidget(self.draft)
        row, self.ok, cancel = _buttons("下一步：预览")
        lay.addLayout(row)
        cancel.clicked.connect(self.reject)
        self.ok.clicked.connect(self.accept)

    def value(self) -> NewTopicInput:
        return NewTopicInput(
            name=self.name.text().strip(),
            tags=split_list(self.tags.text()),
            keyword_regex=self.regex.text().strip(),
            draft=self.draft.isChecked(),
        )


class SaveDiffDialog(QDialog):
    """保存前显示改动：增删行数、diff 文本、缺失 citekey 与服务端警告。"""

    def __init__(self, plan: TopicSavePlan, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("保存综述")
        self.resize(640, 480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        head = QLabel(f"新增 {plan.added_lines} 行、删除 {plan.removed_lines} 行")
        head.setFont(theme.font(14, weight=QFont.Weight.DemiBold))
        lay.addWidget(head)
        self.summary = head
        notes: list[str] = []
        if not plan.exists:
            notes.append("这是新综述，保存后才会创建文件。")
        if plan.check.missing:
            notes.append("库里找不到：" + "、".join(plan.check.missing))
        notes.extend(plan.warnings)
        for n in notes:
            lab = QLabel(n)
            lab.setTextFormat(Qt.TextFormat.PlainText)
            lab.setWordWrap(True)
            lab.setFont(theme.font(12.5))
            lab.setStyleSheet(f"color: {theme.INK_2};")
            lay.addWidget(lab)
        self.notes = notes
        self.diff = QPlainTextEdit()
        self.diff.setReadOnly(True)
        self.diff.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.diff.setStyleSheet(
            f"QPlainTextEdit {{ background: {theme.PANEL}; border: 1px solid {theme.LINE};"
            f" border-radius: 9px; padding: 6px 8px; {theme.qss_font(mono_font(12))} }}"
        )
        self.diff.setPlainText("\n".join(line.rstrip("\n") for line in plan.diff))
        lay.addWidget(self.diff, 1)
        row, self.ok, cancel = _buttons("保存")
        lay.addLayout(row)
        cancel.clicked.connect(self.reject)
        self.ok.clicked.connect(self.accept)
