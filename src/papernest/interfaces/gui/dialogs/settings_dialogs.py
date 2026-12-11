"""设置页的对话框（规格 10c 第 5.5 节，第 6 段约定）。

对话框只收集输入与展示，不读写库；读写都由调用方在工作线程里走服务。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.dialogs.topic_dialogs import mono_font
from papernest.services.settings import ConfigChange, InitPlan, TextChange


def _label(
    text: str, *, size: float = 12.5, color: str = theme.INK_2, bold: bool = False
) -> QLabel:
    lab = QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(True)
    lab.setFont(theme.font(size, weight=QFont.Weight.DemiBold if bold else QFont.Weight.Normal))
    lab.setStyleSheet(f"color: {color};")
    return lab


def _buttons(
    ok_text: str, *, cancel_text: str = "取消"
) -> tuple[QHBoxLayout, QPushButton, QPushButton]:
    row = QHBoxLayout()
    row.addStretch(1)
    cancel = QPushButton(cancel_text)
    cancel.setFixedHeight(30)
    ok = QPushButton(ok_text)
    ok.setFixedHeight(30)
    ok.setDefault(True)
    ok.setProperty("primary", True)
    row.addWidget(cancel)
    row.addWidget(ok)
    return row, ok, cancel


def _diff_view(text: str) -> QPlainTextEdit:
    view = QPlainTextEdit()
    view.setReadOnly(True)
    view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    view.setStyleSheet(
        f"QPlainTextEdit {{ background: {theme.PANEL}; border: 1px solid {theme.LINE};"
        f" border-radius: 9px; padding: 6px 8px; {theme.qss_font(mono_font(12))} }}"
    )
    view.setPlainText(text)
    return view


def diff_counts(diff: str) -> tuple[int, int]:
    added = removed = 0
    for line in diff.splitlines():
        if line.startswith(("+++", "---")):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return added, removed


class TextDiffDialog(QDialog):
    """保存文本文件（课题说明、词表）前看改动。"""

    def __init__(self, change: TextChange, note: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"保存 {change.name}")
        self.resize(640, 480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        added, removed = diff_counts(change.diff)
        self.summary = _label(
            f"{change.name}：新增 {added} 行、删除 {removed} 行",
            size=14,
            color=theme.INK,
            bold=True,
        )
        lay.addWidget(self.summary)
        if note:
            lay.addWidget(_label(note))
        self.diff = _diff_view(change.diff)
        lay.addWidget(self.diff, 1)
        row, self.ok, cancel = _buttons("保存")
        lay.addLayout(row)
        cancel.clicked.connect(self.reject)
        self.ok.clicked.connect(self.accept)


class ConfigChangesDialog(QDialog):
    """库配置"保存更改"的预览：每项"键：旧 → 新"，下面是合并的 papernest.toml 改动。"""

    def __init__(
        self, changes: list[tuple[str, ConfigChange]], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("保存库配置")
        self.resize(620, 460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(
            _label(
                f"将修改 {len(changes)} 项（写入 papernest.toml）",
                size=14,
                color=theme.INK,
                bold=True,
            )
        )
        self.lines = [
            f"{label}（{c.key}）：{_show(c.old_value)} → {_show(c.new_value)}"
            for label, c in changes
        ]
        box = _label("\n".join(self.lines), color=theme.INK)
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(box)
        self.diff = _diff_view("\n".join(c.diff.rstrip("\n") for _l, c in changes))
        lay.addWidget(self.diff, 1)
        row, self.ok, cancel = _buttons("保存")
        lay.addLayout(row)
        cancel.clicked.connect(self.reject)
        self.ok.clicked.connect(self.accept)


def _show(v: object) -> str:
    if isinstance(v, bool):
        return "开" if v else "关"
    if isinstance(v, list):
        return "[" + ", ".join(str(x) for x in v) + "]"
    if v == "":
        return "（空）"
    return str(v)


class TokenDialog(QDialog):
    """扩展配对令牌：只显示这一次。令牌只在本对话框里，关闭即清空。"""

    def __init__(self, token: str, port: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("扩展配对令牌")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(_label("配对令牌已生成", size=14, color=theme.INK, bold=True))
        lay.addWidget(
            _label(
                "在 Edge 工具栏的 PaperNest 下载助手 → 扩展选项 里粘贴，点“测试连接”。"
                "这个令牌只显示这一次。"
            )
        )
        row = QHBoxLayout()
        self.field = QLineEdit(token)
        self.field.setReadOnly(True)
        self.field.setEchoMode(QLineEdit.EchoMode.Password)
        self.field.setFixedHeight(32)
        self.field.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        row.addWidget(self.field, 1)
        self.show_btn = QPushButton("显示")
        self.show_btn.setFixedHeight(32)
        self.show_btn.clicked.connect(self.toggle_visible)
        self.copy_btn = QPushButton("复制")
        self.copy_btn.setFixedHeight(32)
        self.copy_btn.clicked.connect(self.copy)
        row.addWidget(self.show_btn)
        row.addWidget(self.copy_btn)
        lay.addLayout(row)
        lay.addWidget(_label(f"端口：{port}"))
        done = QHBoxLayout()
        done.addStretch(1)
        close = QPushButton("完成")
        close.setFixedHeight(30)
        close.setProperty("primary", True)
        close.clicked.connect(self.accept)
        done.addWidget(close)
        lay.addLayout(done)
        self.finished.connect(self._forget)

    def visible(self) -> bool:
        return self.field.echoMode() == QLineEdit.EchoMode.Normal

    def toggle_visible(self) -> None:
        on = not self.visible()
        self.field.setEchoMode(QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password)
        self.show_btn.setText("隐藏" if on else "显示")

    def copy(self) -> None:
        # 第 6 段约定的例外：配对令牌本来就是要粘贴到扩展里的
        QGuiApplication.clipboard().setText(self.field.text())
        self.copy_btn.setText("已复制")

    def _forget(self, *_a: object) -> None:
        self.field.clear()


class NewLibraryDialog(QDialog):
    """新建库：位置（系统目录对话框选）与库名。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("新建文献库")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(_label("新建文献库", size=14, color=theme.INK, bold=True))
        lay.addWidget(_label("选一个空文件夹（或新建一个）放这个库；库名显示在侧栏顶部。"))
        lay.addWidget(_label("位置", color=theme.INK_2, bold=True))
        row = QHBoxLayout()
        self.path = QLineEdit()
        self.path.setFixedHeight(32)
        self.path.setPlaceholderText("例如 D:\\文献\\我的库")
        row.addWidget(self.path, 1)
        pick = QPushButton("选择…")
        pick.setFixedHeight(32)
        pick.clicked.connect(self.pick_folder)
        row.addWidget(pick)
        lay.addLayout(row)
        lay.addWidget(_label("库名", color=theme.INK_2, bold=True))
        self.name = QLineEdit("我的文献库")
        self.name.setFixedHeight(32)
        lay.addWidget(self.name)
        self.error = _label("", color=theme.DANGER)
        self.error.setVisible(False)
        lay.addWidget(self.error)
        row2, self.ok, cancel = _buttons("下一步")
        lay.addLayout(row2)
        cancel.clicked.connect(self.reject)
        self.ok.clicked.connect(self._accept)

    def pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择放文献库的文件夹")
        if folder:
            self.path.setText(str(Path(folder)))

    def _accept(self) -> None:
        if not self.path.text().strip():
            self.error.setText("请先选择位置")
            self.error.setVisible(True)
            return
        if not self.name.text().strip():
            self.error.setText("库名不能为空")
            self.error.setVisible(True)
            return
        self.accept()

    def value(self) -> tuple[Path, str]:
        return Path(self.path.text().strip()), self.name.text().strip()


class InitPlanDialog(QDialog):
    """建库预览：位置、库名、将创建的文件与文件夹。"""

    def __init__(self, plan: InitPlan, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("新建文献库")
        self.setMinimumWidth(500)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(_label(f"在这里新建“{plan.name}”", size=14, color=theme.INK, bold=True))
        lay.addWidget(_label(plan.path, color=theme.INK))
        lay.addWidget(_label("将创建：" + "、".join(plan.will_create)))
        row, self.ok, cancel = _buttons("新建")
        lay.addLayout(row)
        cancel.clicked.connect(self.reject)
        self.ok.clicked.connect(self.accept)
