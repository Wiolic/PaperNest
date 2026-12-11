"""设置 → LLM 密钥、课题说明、词表（第 6 段约定）。

密钥只显示来源（已设置/未设置），输入框点保存即清空，值只交给 `services.settings.set_llm_key`；
课题说明与词表的保存都先 `plan_*` 看 diff 再 `apply_*`。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QTextCursor, QTextFormat
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.dialogs.settings_dialogs import TextDiffDialog
from papernest.interfaces.gui.dialogs.topic_dialogs import mono_font
from papernest.interfaces.gui.pages.settings import SettingsPage, SettingsPanel
from papernest.interfaces.gui.settings_data import VOCABS, error_line, short_error, vocab_preview
from papernest.interfaces.gui.widgets.buttons import ActionButton
from papernest.interfaces.gui.widgets.chips import FilterChip
from papernest.interfaces.gui.widgets.markdown import MarkdownView
from papernest.interfaces.gui.widgets.settings import SettingsCard, StatusPill, note_label
from papernest.services import settings as svc
from papernest.services.settings import KeyStatus, TextChange, TextFile

PREVIEW_DELAY_MS = 300
CHECK_DELAY_MS = 500

KEY_STATUS = {
    "keyring": ("已设置（系统凭据库）", "ok"),
    "env": ("已设置（环境变量 PAPERNEST_LLM_API_KEY）", "ok"),
    "none": ("未设置", "off"),
}


# ---- LLM 密钥 ----


class KeyPanel(SettingsPanel):
    def __init__(self, page: SettingsPage) -> None:
        super().__init__(page)
        self.status: KeyStatus | None = None
        body = self.build_frame("LLM 密钥")
        self.sub_line.set_text("密钥只存在系统凭据库里，这里从不显示内容")
        card = SettingsCard("当前状态")
        self.pill = StatusPill("读取中…", "off")
        card.body_layout.addWidget(self.pill)
        self.env_note = note_label(
            "密钥来自环境变量，界面里改不了；要改请改环境变量，或删掉它后在这里保存。"
        )
        self.env_note.setVisible(False)
        card.body_layout.addWidget(self.env_note)
        body.addWidget(card)

        edit = SettingsCard(
            "设置密钥", "粘贴 DeepSeek 等兼容接口的 API 密钥，保存到 Windows 凭据库。"
        )
        row = QHBoxLayout()
        self.field = QLineEdit()
        self.field.setEchoMode(QLineEdit.EchoMode.Password)
        self.field.setFixedHeight(32)
        self.field.setPlaceholderText("sk-…")
        self.field.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.field.returnPressed.connect(self.save)
        row.addWidget(self.field, 1)
        self.save_btn = ActionButton("保存到系统凭据库", primary=True)
        self.save_btn.clicked.connect(self.save)
        row.addWidget(self.save_btn)
        edit.body_layout.addLayout(row)
        row2 = QHBoxLayout()
        self.delete_btn = ActionButton("删除已保存的密钥")
        self.delete_btn.clicked.connect(self.delete)
        row2.addWidget(self.delete_btn)
        row2.addStretch(1)
        edit.body_layout.addLayout(row2)
        body.addWidget(edit)
        body.addStretch(1)

    def load(self) -> None:
        self.run(svc.key_status, self._show)

    def _show(self, st: object) -> None:
        assert isinstance(st, KeyStatus)
        self.status = st
        text, tone = KEY_STATUS[st.source]
        self.pill.set_status(text, tone)
        self.env_note.setVisible(st.source == "env")
        self.delete_btn.setEnabled(st.source == "keyring")

    def save(self) -> None:
        if self.session is None:
            return
        value = self.field.text()
        # 先清空输入框：密钥不在界面上多停一刻
        self.field.clear()
        if not value.strip():
            return
        ctx = self.session.ctx

        def done(st: object) -> None:
            self._show(st)
            self.notify("密钥已保存到系统凭据库")

        self.run(lambda: svc.set_llm_key(ctx, value), done)

    def delete(self) -> None:
        if self.session is None:
            return
        text = "从系统凭据库删除已保存的 LLM 密钥？之后入库等需要 LLM 的操作会失败。"
        if not self.confirm("删除密钥", text, "删除"):
            return
        ctx = self.session.ctx

        def done(st: object) -> None:
            self._show(st)
            self.notify("已删除保存的密钥")

        self.run(lambda: svc.delete_llm_key(ctx), done)


# ---- 文本编辑的共同部分 ----


class CodeEditor(QPlainTextEdit):
    """等宽编辑器；可把某一行标红底（YAML 错误）。"""

    def __init__(self) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFont(mono_font(13))
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setStyleSheet(
            f"QPlainTextEdit {{ background: {theme.CARD}; border: none; padding: 10px 14px;"
            f" color: {theme.INK}; {theme.qss_font(mono_font(13))} }}"
        )
        self.setTabStopDistance(28)
        self.error_line: int | None = None

    def mark_line(self, line: int | None) -> None:
        """line 从 1 起；None 清掉。"""
        self.error_line = line
        sels: list[QTextEdit.ExtraSelection] = []
        if line is not None:
            block = self.document().findBlockByNumber(line - 1)
            if block.isValid():
                sel = QTextEdit.ExtraSelection()
                sel.format.setBackground(QColor(theme.DANGER_BG))
                sel.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
                cur = QTextCursor(block)
                cur.clearSelection()
                sel.cursor = cur
                sels.append(sel)
        self.setExtraSelections(sels)


def _split_card() -> tuple[QWidget, QHBoxLayout]:
    card = QWidget()
    card.setObjectName("split-card")
    card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    card.setStyleSheet(
        f"#split-card {{ background: {theme.CARD}; border: 1px solid {theme.LINE};"
        f" border-radius: 12px; }}"
    )
    lay = QHBoxLayout(card)
    lay.setContentsMargins(1, 1, 1, 1)
    lay.setSpacing(0)
    return card, lay


def _divider() -> QFrame:
    line = QFrame()
    line.setFixedWidth(1)
    line.setStyleSheet(f"background: {theme.LINE_2}; border: none;")
    return line


class TextFilePanel(SettingsPanel):
    """一个文本文件：编辑 → 保存（plan → diff → apply）/ 放弃。子类给读、plan、apply。"""

    title = ""
    save_note = ""

    def __init__(self, page: SettingsPage) -> None:
        super().__init__(page)
        self.loaded_text = ""
        self.file: TextFile | None = None
        self._loading = False
        self.body = self.build_frame(self.title, scroll=False)
        self.discard_btn = ActionButton("放弃")
        self.save_btn = ActionButton("保存", primary=True)
        self.discard_btn.clicked.connect(self.discard)
        self.save_btn.clicked.connect(self.save)
        self.add_head_button(self.discard_btn)
        self.add_head_button(self.save_btn)
        self.editor = CodeEditor()
        self.editor.textChanged.connect(self._on_edit)
        self._sync_buttons()

    # 子类覆盖
    def read(self, ctx: Any) -> TextFile:
        raise NotImplementedError

    def plan(self, ctx: Any, text: str) -> TextChange:
        raise NotImplementedError

    def apply(self, ctx: Any, text: str) -> TextChange:
        raise NotImplementedError

    def on_text(self) -> None:
        """编辑器内容变了（预览、校验）。"""

    @property
    def dirty(self) -> bool:
        return self.editor.toPlainText() != self.loaded_text

    def _on_edit(self) -> None:
        if not self._loading:
            self._sync_buttons()
            self.on_text()

    def _sync_buttons(self) -> None:
        d = self.loaded and self.dirty
        self.save_btn.setEnabled(d)
        self.discard_btn.setEnabled(d)

    def load(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        self.run(lambda: self.read(ctx), self._loaded)

    def _loaded(self, f: object) -> None:
        assert isinstance(f, TextFile)
        self.file = f
        self.set_text(f.text)
        self.sub_line.set_text(f.path if f.exists else f"{f.path}（还没有这个文件，保存后创建）")

    def set_text(self, text: str) -> None:
        self.loaded_text = text
        self._loading = True
        self.editor.setPlainText(text)
        self._loading = False
        self._sync_buttons()
        self.on_text()

    def discard(self) -> None:
        self.set_text(self.loaded_text)

    def confirm_save(self, change: TextChange) -> bool:
        dlg = TextDiffDialog(change, self.save_note, self.window())
        return dlg.exec() == TextDiffDialog.DialogCode.Accepted

    def save(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        text = self.editor.toPlainText()

        def planned(change: object) -> None:
            assert isinstance(change, TextChange)
            if not change.changed:
                self.notify("没有改动")
                self.set_text(text)
                return
            if not self.confirm_save(change):
                return
            self.run(lambda: self.apply(ctx, text), applied, self.save_failed)

        def applied(change: object) -> None:
            assert isinstance(change, TextChange)
            self.after_save(text)
            self.notify(f"已保存 {change.name}")

        self.run(lambda: self.plan(ctx, text), planned, self.save_failed)

    def save_failed(self, e: BaseException) -> None:
        self.report_error(e)

    def after_save(self, text: str) -> None:
        self.set_text(text)
        if self.file is not None:
            self.sub_line.set_text(self.file.path)

    def can_leave(self) -> bool:
        if not self.loaded or not self.dirty:
            return True
        if self.ask_discard():
            self.discard()
            return True
        return False


# ---- 课题说明 ----


class ProfilePanel(TextFilePanel):
    title = "课题说明"
    save_note = "保存后下次入库生效；留空则笔记里写“未配置课题背景”。"

    def __init__(self, page: SettingsPage) -> None:
        super().__init__(page)
        self.body.addWidget(note_label(self.save_note))
        card, lay = _split_card()
        lay.addWidget(self.editor, 1)
        lay.addWidget(_divider())
        self.preview = MarkdownView(size=14)
        holder = QWidget()
        holder.setObjectName("profile-preview")
        holder.setStyleSheet(f"#profile-preview {{ background: {theme.PANEL_2}; }}")
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(16, 12, 16, 12)
        hl.addWidget(self.preview)
        hl.addStretch(1)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        area.setWidget(holder)
        lay.addWidget(area, 1)
        self.body.addWidget(card, 1)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(PREVIEW_DELAY_MS)
        self.timer.timeout.connect(self._preview)

    def read(self, ctx: Any) -> TextFile:
        return svc.show_profile(ctx)

    def plan(self, ctx: Any, text: str) -> TextChange:
        return svc.plan_set_profile(ctx, text)

    def apply(self, ctx: Any, text: str) -> TextChange:
        return svc.apply_set_profile(ctx, text)

    def on_text(self) -> None:
        self.timer.start()

    def _preview(self) -> None:
        self.preview.set_markdown(self.editor.toPlainText())


# ---- 词表 ----


class VocabPanel(TextFilePanel):
    title = "词表"
    save_note = "保存后索引会按新词表重新解析全部笔记。"

    def __init__(self, page: SettingsPage) -> None:
        super().__init__(page)
        self.name = VOCABS[0][0]
        self.check_error = ""
        self._gen = 0
        chips = QHBoxLayout()
        chips.setSpacing(6)
        self.chips: dict[str, FilterChip] = {}
        for key, label in VOCABS:
            chip = FilterChip(label, checked=key == self.name)
            chip.clicked.connect(lambda k=key: self.request_vocab(k))
            self.chips[key] = chip
            chips.addWidget(chip)
        chips.addStretch(1)
        self.body.addLayout(chips)
        card, lay = _split_card()
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(0)
        left.addWidget(self.editor, 1)
        self.error_label = note_label("", theme.DANGER, 12.5)
        self.error_label.setContentsMargins(14, 6, 14, 8)
        self.error_label.setVisible(False)
        left.addWidget(self.error_label)
        holder = QWidget()
        holder.setLayout(left)
        lay.addWidget(holder, 1)
        lay.addWidget(_divider())
        self.table = QTableWidget()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.setFrameShape(QFrame.Shape.NoFrame)
        self.table.setWordWrap(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setStyleSheet(f"QTableWidget {{ background: {theme.PANEL_2}; }}")
        lay.addWidget(self.table, 1)
        self.body.addWidget(card, 1)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(CHECK_DELAY_MS)
        self.timer.timeout.connect(self._check)

    def read(self, ctx: Any) -> TextFile:
        return svc.show_vocab(ctx, self.name)

    def plan(self, ctx: Any, text: str) -> TextChange:
        return svc.plan_set_vocab(ctx, self.name, text)

    def apply(self, ctx: Any, text: str) -> TextChange:
        change = svc.apply_set_vocab(ctx, self.name, text)
        ctx.reload_vocab_if_changed()
        return change

    def request_vocab(self, key: str) -> None:
        if key == self.name:
            self.chips[key].set_checked(True)
            return
        if not self.can_leave():
            self.chips[key].set_checked(False)
            return
        self.name = key
        for k, c in self.chips.items():
            c.set_checked(k == key)
        self.load()

    def on_text(self) -> None:
        self.timer.start()

    def _check(self) -> None:
        if self.session is None:
            return
        self._gen += 1
        gen = self._gen
        ctx = self.session.ctx
        name = self.name
        text = self.editor.toPlainText()

        def ok(_c: object) -> None:
            if gen == self._gen:
                self.show_check(None)
                try:
                    self.fill_table(text)
                except Exception:  # noqa: BLE001 - 预览只是辅助
                    self.table.setRowCount(0)

        def bad(e: BaseException) -> None:
            if gen != self._gen:
                return
            if isinstance(e, PaperNestError):
                self.show_check(e)
            else:
                self.report_error(e)

        self.run(lambda: svc.plan_set_vocab(ctx, name, text), ok, bad)

    def show_check(self, e: PaperNestError | None) -> None:
        if e is None:
            self.check_error = ""
            self.error_label.setVisible(False)
            self.editor.mark_line(None)
            return
        line = error_line(e.details)
        self.check_error = e.message
        prefix = f"第 {line} 行：" if line else ""
        self.error_label.setText(prefix + short_error(e.message))
        self.error_label.setVisible(True)
        self.editor.mark_line(line)

    def save_failed(self, e: BaseException) -> None:
        if isinstance(e, PaperNestError) and e.code == ErrorCode.CONFIG_INVALID:
            self.show_check(e)
            line = error_line(e.details)
            if line is not None:
                block = self.editor.document().findBlockByNumber(line - 1)
                if block.isValid():
                    self.editor.setTextCursor(QTextCursor(block))
                    self.editor.ensureCursorVisible()
        self.report_error(e)

    def fill_table(self, text: str) -> None:
        t = vocab_preview(text)
        self.table.clear()
        self.table.setColumnCount(len(t.columns))
        self.table.setHorizontalHeaderLabels(t.columns)
        self.table.setRowCount(len(t.rows))
        for r, row in enumerate(t.rows):
            for c, v in enumerate(row):
                item = QTableWidgetItem(v)
                item.setToolTip(v)
                self.table.setItem(r, c, item)
        self.table.resizeColumnsToContents()

    def preview_rows(self) -> int:
        return self.table.rowCount()

    def _loaded(self, f: object) -> None:
        super()._loaded(f)
        self.timer.stop()
        self._check()
