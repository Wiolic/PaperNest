"""设置 → 库配置（第 6 段约定）：按节分组的表单，改过的项高亮并显示"原为 …"。

保存：工作线程逐项 `plan_set_library_config` → 预览对话框 → 确认 → 逐项 `apply_set_library_config`；
某项失败就停下，报告已写的项与原因，表单重读。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDoubleValidator, QIntValidator
from PySide6.QtWidgets import QComboBox, QGridLayout, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from papernest.core.errors import PaperNestError
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.dialogs.settings_dialogs import ConfigChangesDialog
from papernest.interfaces.gui.pages.settings import SettingsPage, SettingsPanel
from papernest.interfaces.gui.settings_data import (
    CHOICE_LABELS,
    FieldSpec,
    config_form,
    parse_input,
    same_value,
    value_text,
    wire_value,
)
from papernest.interfaces.gui.widgets.buttons import ActionButton
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.settings import SettingsCard, Toggle
from papernest.services import settings as svc
from papernest.services.settings import ConfigChange, LibraryConfigInfo

INPUT_W = {"int": 140, "float": 140}
FORM_MAX_W = 820
_EDIT_QSS = (
    "QLineEdit {{ background: {bg}; border: 1px solid {line}; border-radius: 9px;"
    " padding: 0 10px; font-size: 13px; }}"
)


class FieldEditor(QWidget):
    """一项配置：中文名 + 小字键名/已改，控件，右侧"原为 …"。"""

    changed = Signal()

    def __init__(self, spec: FieldSpec) -> None:
        super().__init__()
        self.spec = spec
        self.error = ""
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        labels = QWidget()
        labels.setFixedWidth(190)
        ll = QGridLayout(labels)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setVerticalSpacing(0)
        self.label = TextLine(spec.label, theme.font(13.5), theme.INK_2, height=22)
        self.hint = TextLine(spec.hint or spec.key, theme.font(11.5), theme.INK_3, height=16)
        self.hint.setToolTip(spec.key)
        ll.addWidget(self.label, 0, 0)
        ll.addWidget(self.hint, 1, 0)
        lay.addWidget(labels)
        self.toggle: Toggle | None = None
        self.combo: QComboBox | None = None
        self.edit: QLineEdit | None = None
        self.readonly: TextLine | None = None
        if spec.kind == "bool":
            self.toggle = Toggle(bool(spec.value))
            self.toggle.toggled.connect(lambda _on: self._on_change())
            lay.addWidget(self.toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        elif spec.kind == "choice":
            self.combo = QComboBox()
            self.combo.setFixedHeight(32)
            for c in spec.choices:
                self.combo.addItem(CHOICE_LABELS.get(c, c), c)
            cur = str(spec.value)
            self.combo.setCurrentIndex(spec.choices.index(cur) if cur in spec.choices else 0)
            self.combo.currentIndexChanged.connect(lambda _i: self._on_change())
            lay.addWidget(self.combo)
        elif spec.kind == "readonly":
            self.readonly = TextLine(
                f"{value_text('readonly', spec.value)} · 在 papernest.toml 里改",
                theme.font(13),
                theme.INK_3,
                height=32,
            )
            lay.addWidget(self.readonly, 1)
        else:
            self.edit = QLineEdit(spec.text)
            self.edit.setFixedHeight(32)
            if spec.kind == "int":
                self.edit.setValidator(QIntValidator(self.edit))
            elif spec.kind == "float":
                v = QDoubleValidator(self.edit)
                v.setNotation(QDoubleValidator.Notation.StandardNotation)
                self.edit.setValidator(v)
            if spec.kind in INPUT_W:
                self.edit.setFixedWidth(INPUT_W[spec.kind])
            self.edit.textChanged.connect(lambda _t: self._on_change())
            lay.addWidget(self.edit, 1 if spec.kind not in INPUT_W else 0)
        self.old = TextLine("", theme.font(12), theme.INK_3, height=32)
        lay.addWidget(self.old, 1 if spec.kind in INPUT_W or spec.kind in ("bool", "choice") else 0)
        self._style()

    def value(self) -> Any:
        k = self.spec.kind
        if self.toggle is not None:
            return self.toggle.is_on()
        if self.combo is not None:
            return self.combo.currentData()
        if self.edit is not None:
            return parse_input(k, self.edit.text())
        return self.spec.value

    def is_changed(self) -> bool:
        if self.spec.kind == "readonly":
            return False
        return not same_value(self.spec.kind, self.value(), self.spec.value)

    def set_value(self, v: Any) -> None:
        """测试与"放弃"用：把控件设成某个值（同类型）。"""
        if self.toggle is not None:
            self.toggle.set_on(bool(v), emit=True)
        elif self.combo is not None:
            i = self.combo.findData(v)
            if i >= 0:
                self.combo.setCurrentIndex(i)
        elif self.edit is not None:
            self.edit.setText(value_text(self.spec.kind, v))

    def reset(self) -> None:
        self.set_value(self.spec.value)

    def wire(self) -> str:
        return wire_value(self.spec.kind, self.value())

    def _on_change(self) -> None:
        self.error = ""
        self._style()
        self.changed.emit()

    def set_error(self, text: str) -> None:
        self.error = text
        self._style()

    def _style(self) -> None:
        changed = self.is_changed()
        if self.error:
            self.old.set_text(self.error)
            self.old.set_color(theme.DANGER)
        elif changed:
            self.old.set_text(f"原为 {value_text(self.spec.kind, self.spec.value) or '（空）'}")
            self.old.set_color(theme.INK_3)
        else:
            self.old.set_text("")
        self.hint.set_text("已改" if changed else (self.spec.hint or self.spec.key))
        self.hint.set_color(theme.DEEP_BLUE if changed else theme.INK_3)
        if self.edit is not None:
            line = theme.DANGER if self.error else (theme.PRIMARY if changed else theme.LINE)
            bg = theme.CARD if changed or self.error else theme.PANEL
            self.edit.setStyleSheet(_EDIT_QSS.format(bg=bg, line=line))


class ConfigPanel(SettingsPanel):
    def __init__(self, page: SettingsPage) -> None:
        super().__init__(page)
        self.info: LibraryConfigInfo | None = None
        self.fields: dict[str, FieldEditor] = {}
        self.saving = False
        self.body = self.build_frame("库配置")
        self.discard_btn = ActionButton("放弃")
        self.save_btn = ActionButton("保存更改", primary=True)
        self.discard_btn.clicked.connect(self.discard)
        self.save_btn.clicked.connect(self.save)
        self.add_head_button(self.discard_btn)
        self.add_head_button(self.save_btn)
        self.form = QWidget()
        self.body.addWidget(self.form)
        self.body.addStretch(1)
        self._sync()

    # ---- 读 ----

    def load(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        self.run(lambda: svc.show_library_config(ctx), self._loaded)

    def _loaded(self, info: object) -> None:
        assert isinstance(info, LibraryConfigInfo)
        self.info = info
        lib = info.config.get("library", {})
        self.sub_line.set_text(
            f"{lib.get('name', '')} · {info.path} · 格式 v{lib.get('format_version', '')}"
        )
        self._build_form(info.config)

    def _build_form(self, config: dict[str, Any]) -> None:
        old = self.form
        self.form = QWidget()
        self.form.setMaximumWidth(FORM_MAX_W)
        v = QVBoxLayout(self.form)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        self.fields = {}
        for sec in config_form(config):
            card = SettingsCard(sec.label)
            for spec in sec.fields:
                ed = FieldEditor(spec)
                ed.changed.connect(self._sync)
                self.fields[spec.key] = ed
                card.body_layout.addWidget(ed)
            v.addWidget(card)
        idx = self.body.indexOf(old)
        self.body.insertWidget(idx, self.form)
        old.hide()
        old.deleteLater()
        self._sync()

    # ---- 改与存 ----

    def changed_fields(self) -> list[FieldEditor]:
        return [f for f in self.fields.values() if f.is_changed()]

    @property
    def dirty(self) -> bool:
        return bool(self.changed_fields())

    def _sync(self) -> None:
        n = len(self.changed_fields())
        self.save_btn.set_text(f"保存更改 · {n}" if n else "保存更改")
        self.save_btn.setEnabled(n > 0 and not self.saving)
        self.discard_btn.setEnabled(n > 0 and not self.saving)

    def discard(self) -> None:
        for f in self.fields.values():
            f.reset()
            f.set_error("")
        self._sync()

    def confirm_changes(self, changes: list[tuple[str, ConfigChange]]) -> bool:
        dlg = ConfigChangesDialog(changes, self.window())
        return dlg.exec() == ConfigChangesDialog.DialogCode.Accepted

    def save(self) -> None:
        if self.session is None or self.saving:
            return
        items = [(f.spec.key, f.wire(), f.spec.label) for f in self.changed_fields()]
        if not items:
            return
        ctx = self.session.ctx
        labels = {k: label for k, _v, label in items}

        def plan_all() -> list[ConfigChange]:
            out: list[ConfigChange] = []
            for key, value, _l in items:
                try:
                    out.append(svc.plan_set_library_config(ctx, key, value))
                except PaperNestError as e:
                    e.details.setdefault("key", key)
                    raise
            return out

        def planned(changes: object) -> None:
            assert isinstance(changes, list)
            real = [c for c in changes if isinstance(c, ConfigChange) and c.changed]
            if not real:
                self.notify("没有改动")
                self.load()
                return
            if not self.confirm_changes([(labels.get(c.key, c.key), c) for c in real]):
                return
            self.saving = True
            self._sync()
            self.run(lambda: apply_all(real), applied, apply_failed)

        def apply_all(changes: list[ConfigChange]) -> list[str]:
            done: list[str] = []
            for c in changes:
                value = next(v for k, v, _l in items if k == c.key)
                try:
                    svc.apply_set_library_config(ctx, c.key, value)
                except PaperNestError as e:
                    e.details["applied"] = list(done)
                    raise
                done.append(c.key)
            return done

        def applied(done: object) -> None:
            assert isinstance(done, list)
            self.saving = False
            self.notify(f"已保存 {len(done)} 项库配置")
            self.load()

        def apply_failed(e: BaseException) -> None:
            self.saving = False
            if isinstance(e, PaperNestError):
                applied_keys = e.details.get("applied") or []
                if applied_keys:
                    self.notify(f"已写入 {len(applied_keys)} 项，其余未写：{e.message}")
                self.load()
            self.report_error(e)
            self._sync()

        def plan_failed(e: BaseException) -> None:
            if isinstance(e, PaperNestError):
                key = e.details.get("key")
                if isinstance(key, str) and key in self.fields:
                    self.fields[key].set_error("值不合法")
            self.report_error(e)

        self.run(plan_all, planned, plan_failed)

    def can_leave(self) -> bool:
        if not self.loaded or not self.dirty:
            return True
        if self.ask_discard():
            self.discard()
            return True
        return False
