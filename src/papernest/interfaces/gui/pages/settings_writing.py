"""设置 → 写作（规格 10g 第 6.1 节）：Word 选中文字引文献的全局快捷键。

键位存在用户级界面设置 `gui.ini` 的 `selcite/hotkey`（不进库配置）；空 = 关。注册由主窗口做
（`apply_hotkey`），被别的程序占用时这里红字提示"这个快捷键被占用了"，不弹窗。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QHBoxLayout, QLineEdit

from papernest.interfaces.gui import hotkey, theme
from papernest.interfaces.gui.pages.settings import SettingsPage, SettingsPanel
from papernest.interfaces.gui.widgets.buttons import ActionButton
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.settings import SettingsCard, note_label

NOTE = (
    "在 Word 里选中一句话（或把光标放在句子里），按下这个快捷键，会弹出小窗列出支持这句的文献，"
    "回车就插到这句话的末尾。只在 PaperNest 桌面界面运行时有效。"
)


class HotkeyEdit(QLineEdit):
    """点进去按一下想要的组合键即可录入；单独按 Backspace / Delete 清空（= 关）。"""

    def __init__(self) -> None:
        super().__init__()
        self.setReadOnly(True)
        self.setFixedHeight(32)
        self.setFixedWidth(230)
        self.setPlaceholderText("未设置（已关闭）")
        self.setStyleSheet(
            f"QLineEdit {{ background: {theme.CARD}; border: 1px solid {theme.LINE};"
            f" border-radius: 9px; padding: 0 10px; {theme.qss_font(theme.font(13))} }}"
        )

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        key = e.key()
        mods = int(e.modifiers().value)
        if key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete) and not mods:
            self.setText("")
            self.editingFinished.emit()
            return
        text = hotkey.hotkey_from_qt(key, mods)
        if text is not None:
            self.setText(text)
            self.editingFinished.emit()
            return
        e.ignore()


class WritingPrefsPanel(SettingsPanel):
    def __init__(self, page: SettingsPage) -> None:
        super().__init__(page)
        body = self.build_frame("写作")
        self.sub_line.set_text("Word 里选中文字直接引文献")
        card = SettingsCard("全局快捷键", NOTE)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(TextLine("快捷键", theme.font(13.5), theme.INK_2, height=22))
        self.edit = HotkeyEdit()
        self.edit.editingFinished.connect(self.commit)
        row.addWidget(self.edit)
        self.reset_btn = ActionButton("恢复默认")
        self.reset_btn.clicked.connect(self.restore_default)
        row.addWidget(self.reset_btn)
        row.addStretch(1)
        card.body_layout.addLayout(row)
        self.state_line = note_label("", theme.DANGER, 12.5)
        card.body_layout.addWidget(self.state_line)
        body.addWidget(card)
        body.addStretch(1)
        self.show_status()

    def load(self) -> None:
        win = self.window()
        settings = self.page.settings
        self.edit.setText(hotkey.configured_hotkey(settings))
        status = getattr(win, "hotkey_status", None)
        self.show_status(status if isinstance(status, hotkey.HotkeyStatus) else None)

    def show_status(self, status: hotkey.HotkeyStatus | None = None) -> None:
        if status is None or status.state in ("ok", "off"):
            self.state_line.setText("")
            self.state_line.setVisible(False)
            return
        self.state_line.setText(status.message)
        self.state_line.setVisible(True)

    def commit(self) -> None:
        """录入框内容变了：交给主窗口注册并保存，按结果显示红字。"""
        win = self.window()
        apply = getattr(win, "apply_hotkey", None)
        if not callable(apply):
            return
        status = apply(self.edit.text())
        assert isinstance(status, hotkey.HotkeyStatus)
        if status.text and status.state != "invalid":
            self.edit.setText(status.text)
        self.show_status(status)

    def restore_default(self) -> None:
        self.edit.setText(hotkey.DEFAULT_HOTKEY)
        self.commit()
