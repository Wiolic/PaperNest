"""设置 → 浏览器扩展 → "自动登录学校账号"块（规格 08c 第 6 节，10d 第 3 段）。

非秘密配置经 `plan_/apply_autologin_config`；账号密码经 `set_/delete_institution_credentials`，
界面只见"已设置 / 未设置"。密码框不可复制；点保存时先取值、清空两个输入框，再在工作线程保存。
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from papernest.core.errors import PaperNestError
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.widgets.buttons import ActionButton
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.settings import (
    SettingsCard,
    StatusPill,
    Toggle,
    note_label,
)
from papernest.services import autologin as svc
from papernest.services.autologin import AutologinConfigPatch, AutologinStatus

if TYPE_CHECKING:
    from papernest.interfaces.gui.pages.settings import SettingsPanel

# 只有这三种结果算"可能是密码已改 / 授权没给"，要出提醒条（规格 6、STATUS 10d 裁决）
WARN_OUTCOMES = frozenset({"failed", "timeout", "no_permission"})
OUTCOME_TEXT = {
    "ok": "成功",
    "failed": "失败（账号或密码不对，或认证页结构变了）",
    "timeout": "超时（没有在时限内回到出版商页面）",
    "no_permission": "失败（扩展没有该认证主机的权限，请在扩展选项页授权）",
    "second_factor": "停在二次验证，等你手动完成",
    "captcha": "停在图形验证码，等你手动完成",
}
WARN_TEXT = "上次用学校账号自动登录失败，可能是密码已改"
SUBMIT_MODES = (
    ("auto", "自动找“登录”按钮"),
    ("form", "提交表单"),
    ("click", "点指定按钮"),
)


def last_text(last: Any) -> str:
    if last is None:
        return "上次自动登录：还没有记录"
    try:
        when = datetime.fromisoformat(last.at).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        when = last.at
    return f"上次自动登录：{when} {OUTCOME_TEXT.get(last.outcome, last.outcome)}"


def _lines(text: str) -> list[str]:
    return [s.strip() for s in text.splitlines() if s.strip()]


class _Field(QWidget):
    """左标签 + 右控件的一行。"""

    def __init__(self, label: str, control: QWidget, hint: str = "") -> None:
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        box = QVBoxLayout()
        box.setSpacing(0)
        box.addWidget(TextLine(label, theme.font(13), theme.INK, height=20))
        if hint:
            box.addWidget(TextLine(hint, theme.font(11.5), theme.INK_3, height=16))
        box.addStretch(1)
        left = QWidget()
        left.setFixedWidth(200)
        left.setLayout(box)
        lay.addWidget(left, 0, Qt.AlignmentFlag.AlignTop)
        if isinstance(control, QSpinBox):
            lay.addWidget(control, 0)
            lay.addStretch(1)
        else:
            lay.addWidget(control, 1)


class AutologinBlock(QWidget):
    def __init__(self, panel: SettingsPanel) -> None:
        super().__init__()
        self.panel = panel
        self.status: AutologinStatus | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)

        # 提醒条：只在上次结果是 failed / timeout / no_permission 时出现
        self.warn = QFrame()
        self.warn.setObjectName("autologin-warn")
        self.warn.setStyleSheet(
            f"#autologin-warn {{ background: {theme.NOTE_BG}; border: 1px solid {theme.NOTE_LINE};"
            f" border-radius: 12px; }}"
        )
        wl = QVBoxLayout(self.warn)
        wl.setContentsMargins(14, 10, 14, 10)
        wl.addWidget(note_label(WARN_TEXT, theme.NOTE_INK, 13))
        self.warn.setVisible(False)
        lay.addWidget(self.warn)

        card = SettingsCard(
            "自动登录学校账号",
            "协助下载时由扩展替你走一遍学校统一认证；账号密码只存系统凭据库，"
            "界面、命令行、日志里都不会再显示。只有你在扩展选项页授权过的认证主机才会被填写。",
        )
        row = QHBoxLayout()
        self.pill = StatusPill("读取中…", "off")
        row.addWidget(self.pill)
        row.addStretch(1)
        card.body_layout.addLayout(row)
        self.last_line = TextLine("", theme.font(12.5), theme.INK_2, height=20)
        card.body_layout.addWidget(self.last_line)

        self.host = QLineEdit()
        self.host.setFixedHeight(32)
        self.host.setPlaceholderText("authserver.example.edu.cn")
        card.body_layout.addWidget(_Field("认证主机", self.host, "认证页主机名，不带 https://"))
        self.idp = QLineEdit()
        self.idp.setFixedHeight(32)
        self.idp.setPlaceholderText("https://idp.example.edu.cn/idp/shibboleth")
        card.body_layout.addWidget(_Field("IdP entityID", self.idp, "以 https:// 或 urn: 开头"))

        en_row = QHBoxLayout()
        self.enable = Toggle(False)
        en_row.addWidget(self.enable, 0, Qt.AlignmentFlag.AlignVCenter)
        self.enable_note = TextLine("启用自动登录", theme.font(13), theme.INK, height=22)
        en_row.addWidget(self.enable_note, 1)
        card.body_layout.addLayout(en_row)
        self.missing_note = note_label("", theme.INK_3, 12)
        card.body_layout.addWidget(self.missing_note)

        self.advanced_btn = ActionButton("高级设置 ▸")
        self.advanced_btn.clicked.connect(self.toggle_advanced)
        arow = QHBoxLayout()
        arow.addWidget(self.advanced_btn)
        arow.addStretch(1)
        card.body_layout.addLayout(arow)
        self.advanced = self._build_advanced()
        self.advanced.setVisible(False)
        card.body_layout.addWidget(self.advanced)

        brow = QHBoxLayout()
        self.save_cfg_btn = ActionButton("保存设置", primary=True)
        self.save_cfg_btn.clicked.connect(self.save_config)
        brow.addWidget(self.save_cfg_btn)
        brow.addStretch(1)
        card.body_layout.addLayout(brow)
        lay.addWidget(card)

        cred = SettingsCard(
            "学校账号与密码",
            "只写不读：保存后输入框立即清空，之后只显示“已设置”。重新保存会覆盖。",
        )
        self.cred_line = TextLine("", theme.font(13), theme.INK_2, height=22)
        cred.body_layout.addWidget(self.cred_line)
        self.user = QLineEdit()
        self.user.setFixedHeight(32)
        self.user.setPlaceholderText("学号 / 工号")
        self.pw = QLineEdit()
        self.pw.setFixedHeight(32)
        self.pw.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.pw.setPlaceholderText("密码")
        self.pw.returnPressed.connect(self.save_credentials)
        cred.body_layout.addWidget(_Field("账号", self.user))
        cred.body_layout.addWidget(_Field("密码", self.pw))
        crow = QHBoxLayout()
        self.save_cred_btn = ActionButton("保存到系统凭据库", primary=True)
        self.save_cred_btn.clicked.connect(self.save_credentials)
        self.delete_cred_btn = ActionButton("删除账号密码")
        self.delete_cred_btn.clicked.connect(self.delete_credentials)
        crow.addWidget(self.save_cred_btn)
        crow.addWidget(self.delete_cred_btn)
        crow.addStretch(1)
        cred.body_layout.addLayout(crow)
        lay.addWidget(cred)

        for w in (self.host, self.idp):
            w.textChanged.connect(lambda _t: self.refresh_enable())
        self.mode.currentIndexChanged.connect(lambda _i: self.refresh_enable())
        self.submit_selector.textChanged.connect(lambda _t: self.refresh_enable())

    # ---- 构建 ----

    def _build_advanced(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(
            note_label(
                "默认值能覆盖常见的认证页；认证页改版或找不到框时再改这里。", theme.INK_3, 12
            )
        )
        self.username_selector = self._edit("空 = 自动找")
        self.password_selector = self._edit("空 = 自动找")
        self.mode = QComboBox()
        self.mode.setFixedHeight(32)
        for key, label in SUBMIT_MODES:
            self.mode.addItem(label, key)
        self.submit_selector = self._edit("提交方式为“点指定按钮”时必填")
        self.submit_texts = self._lines_edit()
        self.error_markers = self._lines_edit()
        self.second_factor_markers = self._lines_edit()
        self.login_wait = self._spin(10, 1800)
        self.form_wait = self._spin(1, 60)
        self.settle = self._spin(1, 120)
        rows: list[tuple[str, QWidget, str]] = [
            ("账号框选择器", self.username_selector, ""),
            ("密码框选择器", self.password_selector, ""),
            ("提交方式", self.mode, ""),
            ("按钮选择器", self.submit_selector, ""),
            ("按钮文字", self.submit_texts, "每行一条，整串相等才算"),
            ("错误提示片段", self.error_markers, "每行一条；只写提交前不会出现的字"),
            ("二次验证片段", self.second_factor_markers, "每行一条"),
            ("登录最长等待（秒）", self.login_wait, ""),
            ("等登录框渲染（秒）", self.form_wait, ""),
            ("提交后观察（秒）", self.settle, ""),
        ]
        for label, ctl, hint in rows:
            lay.addWidget(_Field(label, ctl, hint))
        return w

    @staticmethod
    def _edit(placeholder: str) -> QLineEdit:
        e = QLineEdit()
        e.setFixedHeight(32)
        e.setPlaceholderText(placeholder)
        return e

    @staticmethod
    def _lines_edit() -> QPlainTextEdit:
        e = QPlainTextEdit()
        e.setFixedHeight(96)
        e.setFont(theme.font(13))
        return e

    @staticmethod
    def _spin(lo: int, hi: int) -> QSpinBox:
        s = QSpinBox()
        s.setRange(lo, hi)
        s.setFixedHeight(32)
        s.setFixedWidth(110)
        return s

    def toggle_advanced(self) -> None:
        show = not self.advanced.isVisibleTo(self)
        self.advanced.setVisible(show)
        self.advanced_btn.set_text("高级设置 ▾" if show else "高级设置 ▸")

    # ---- 读 ----

    def load(self) -> None:
        self.panel.run(svc.autologin_status, self.show_status)
        self.panel.run(self._read_cfg, self._fill_cfg)

    @staticmethod
    def _read_cfg() -> Any:
        from papernest.core.library import load_user_config

        return load_user_config().autologin

    def _fill_cfg(self, cfg: object) -> None:
        self.host.setText(cfg.auth_host)  # type: ignore[attr-defined]
        self.idp.setText(cfg.idp_entity_id)  # type: ignore[attr-defined]
        self.username_selector.setText(cfg.username_selector)  # type: ignore[attr-defined]
        self.password_selector.setText(cfg.password_selector)  # type: ignore[attr-defined]
        i = self.mode.findData(cfg.submit_mode)  # type: ignore[attr-defined]
        self.mode.setCurrentIndex(max(i, 0))
        self.submit_selector.setText(cfg.submit_selector)  # type: ignore[attr-defined]
        self.submit_texts.setPlainText("\n".join(cfg.submit_texts))  # type: ignore[attr-defined]
        self.error_markers.setPlainText("\n".join(cfg.error_markers))  # type: ignore[attr-defined]
        self.second_factor_markers.setPlainText("\n".join(cfg.second_factor_markers))  # type: ignore[attr-defined]
        self.login_wait.setValue(cfg.login_wait_seconds)  # type: ignore[attr-defined]
        self.form_wait.setValue(cfg.form_wait_seconds)  # type: ignore[attr-defined]
        self.settle.setValue(cfg.submit_settle_seconds)  # type: ignore[attr-defined]
        self.enable.set_on(bool(cfg.enabled))  # type: ignore[attr-defined]
        self.refresh_enable()

    def show_status(self, st: object) -> None:
        assert isinstance(st, AutologinStatus)
        self.status = st
        if st.ready:
            self.pill.set_status("已就绪", "ok")
        elif st.enabled:
            self.pill.set_status("已启用，缺 " + "、".join(st.missing), "off")
        else:
            self.pill.set_status("未启用", "off")
        self.last_line.set_text(last_text(st.last))
        self.warn.setVisible(st.last is not None and st.last.outcome in WARN_OUTCOMES)
        self.cred_line.set_text(
            f"账号：{'已设置' if st.username_set else '未设置'}　"
            f"密码：{'已设置' if st.password_set else '未设置'}"
        )
        self.delete_cred_btn.setEnabled(st.username_set or st.password_set)

    def config_missing(self) -> list[str]:
        """按表单当前值判断配置还缺什么（不含账号密码）。"""
        miss: list[str] = []
        if not self.host.text().strip():
            miss.append("认证主机")
        if not self.idp.text().strip():
            miss.append("IdP entityID")
        if self.mode.currentData() == "click" and not self.submit_selector.text().strip():
            miss.append("按钮选择器")
        return miss

    def refresh_enable(self) -> None:
        miss = self.config_missing()
        self.enable.setEnabled(not miss)
        if miss and self.enable.is_on():
            self.enable.set_on(False)
        self.missing_note.setText("要启用，先填：" + "、".join(miss) if miss else "")
        self.missing_note.setVisible(bool(miss))

    # ---- 写 ----

    def patch(self) -> AutologinConfigPatch:
        return AutologinConfigPatch(
            enabled=self.enable.is_on(),
            auth_host=self.host.text(),
            idp_entity_id=self.idp.text(),
            username_selector=self.username_selector.text().strip(),
            password_selector=self.password_selector.text().strip(),
            submit_mode=self.mode.currentData(),
            submit_selector=self.submit_selector.text().strip(),
            submit_texts=_lines(self.submit_texts.toPlainText()),
            error_markers=_lines(self.error_markers.toPlainText()),
            second_factor_markers=_lines(self.second_factor_markers.toPlainText()),
            login_wait_seconds=self.login_wait.value(),
            form_wait_seconds=self.form_wait.value(),
            submit_settle_seconds=self.settle.value(),
        )

    def save_config(self) -> None:
        try:
            patch = self.patch()
        except ValueError as e:  # 表单值不合规（pydantic 校验）
            self.panel.notify(f"设置不合法：{e}")
            return

        def work() -> tuple[AutologinStatus, list[str]]:
            plan = svc.plan_autologin_config(patch)
            return svc.apply_autologin_config(patch), plan.warnings

        def done(r: object) -> None:
            st, warnings = r  # type: ignore[misc]
            self.show_status(st)
            self.panel.notify(
                "自动登录设置已保存" + ("；" + "；".join(warnings) if warnings else "")
            )

        self.panel.run(work, done, self._fail)

    def _fail(self, e: BaseException) -> None:
        if isinstance(e, PaperNestError):
            self.panel.notify(e.message)
        else:
            self.panel.report_error(e)

    def save_credentials(self) -> None:
        user, pw = self.user.text(), self.pw.text()
        if not user.strip() or not pw:
            self.panel.notify("账号与密码都要填")
            return
        # 先清空输入框：密码不在界面上多停一刻
        self.user.clear()
        self.pw.clear()

        def done(_r: object) -> None:
            self.panel.run(svc.autologin_status, self.show_status)
            self.panel.notify("学校账号密码已保存到系统凭据库")

        self.panel.run(lambda: svc.set_institution_credentials(user, pw), done, self._fail)

    def delete_credentials(self) -> None:
        if not self.panel.confirm(
            "删除账号密码",
            "从系统凭据库删除已保存的学校账号与密码？之后自动登录不再生效。",
            "删除",
        ):
            return

        def done(_r: object) -> None:
            self.panel.run(svc.autologin_status, self.show_status)
            self.panel.notify("已删除学校账号密码")

        self.panel.run(svc.delete_institution_credentials, done)


__all__ = ["AutologinBlock", "WARN_OUTCOMES", "last_text"]
