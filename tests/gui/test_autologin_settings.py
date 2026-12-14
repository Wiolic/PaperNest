"""10d 第 3 段：设置页"自动登录学校账号"块、协助下载对话框复选、暂停横幅 login_failed。

学校、账号、密码都是虚构值；凭据库是 tests/conftest.py 的内存替身。
"""

# ruff: noqa: F811
from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QLabel

from papernest.adapters import secrets
from papernest.core.library import load_user_config
from papernest.interfaces.gui.dialogs.tags import PlanDialog
from papernest.interfaces.gui.pages.settings_autologin import WARN_TEXT
from papernest.interfaces.gui.widgets.inbox_detail import AssistPanel
from papernest.services import autologin as svc
from papernest.services.acquire_assist import AssistPlan, AssistPlanItem
from tests.gui.test_inbox_page import inbox_lib, opened  # noqa: F401  夹具
from tests.gui.test_library_page import TIMEOUT
from tests.gui.test_settings_page import Env, env  # noqa: F401  夹具

FAKE_USER = "stu-0000-fictional"
FAKE_PW = "pw-not-real-9f3a"


def _block(qtbot: Any, env: Env) -> Any:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "extension")
    qtbot.waitUntil(lambda: p.autologin.status is not None, timeout=TIMEOUT)
    return p.autologin


def _all_text(widget: Any) -> str:
    return "\n".join(lab.text() for lab in widget.findChildren(QLabel))


def test_enable_needs_host_and_idp(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    b = _block(qtbot, env)
    assert not b.enable.isEnabled()
    assert "认证主机" in b.missing_note.text() and "IdP entityID" in b.missing_note.text()
    b.host.setText("authserver.example.edu.cn")
    assert not b.enable.isEnabled()
    b.idp.setText("https://idp.example.edu.cn/idp/shibboleth")
    assert b.enable.isEnabled() and not b.missing_note.isVisibleTo(b)
    # 提交方式选"点指定按钮"又要求按钮选择器
    b.mode.setCurrentIndex(b.mode.findData("click"))
    assert not b.enable.isEnabled() and "按钮选择器" in b.missing_note.text()


def test_save_config_writes_user_config(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    b = _block(qtbot, env)
    b.host.setText("authserver.example.edu.cn")
    b.idp.setText("https://idp.example.edu.cn/idp/shibboleth")
    b.enable.set_on(True, emit=True)
    b.submit_texts.setPlainText("登录\nsign in\n")
    b.error_markers.setPlainText("用户名或密码错误")
    b.save_config()
    qtbot.waitUntil(lambda: load_user_config().autologin.enabled, timeout=TIMEOUT)
    cfg = load_user_config().autologin
    assert cfg.auth_host == "authserver.example.edu.cn"
    assert cfg.submit_texts == ["登录", "sign in"]
    assert cfg.error_markers == ["用户名或密码错误"]
    # 账号密码还没存：已启用但缺凭据
    qtbot.waitUntil(lambda: b.pill.label.startswith("已启用，缺"), timeout=TIMEOUT)
    assert "学校账号" in b.pill.label


def test_credentials_cleared_at_once_and_never_shown(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    b = _block(qtbot, env)
    assert b.pw.echoMode().name == "Password"
    assert b.pw.contextMenuPolicy() == Qt.ContextMenuPolicy.NoContextMenu
    b.user.setText(FAKE_USER)
    b.pw.setText(FAKE_PW)
    b.save_credentials()
    assert b.user.text() == "" and b.pw.text() == ""  # 点保存的当下已清空
    qtbot.waitUntil(lambda: b.status is not None and b.status.password_set, timeout=TIMEOUT)
    assert "账号：已设置" in b.cred_line.text() and "密码：已设置" in b.cred_line.text()
    assert secrets.get_institution_credentials() == (FAKE_USER, FAKE_PW)
    shown = _all_text(b) + b.cred_line.text() + "".join(env.notices)
    assert FAKE_USER not in shown and FAKE_PW not in shown
    assert not env.errors


def test_credentials_both_required(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    b = _block(qtbot, env)
    b.user.setText(FAKE_USER)
    b.save_credentials()
    assert env.notices[-1] == "账号与密码都要填"
    assert b.user.text() == FAKE_USER  # 没保存就不清空
    assert not svc.autologin_status().username_set


def test_delete_credentials_confirms(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    svc.set_institution_credentials(FAKE_USER, FAKE_PW)
    p = env.show(qtbot, "extension")
    qtbot.waitUntil(lambda: p.autologin.status is not None, timeout=TIMEOUT)
    b = p.autologin
    assert b.delete_cred_btn.isEnabled()
    p.confirm = lambda *a, **k: False  # type: ignore[method-assign]
    b.delete_credentials()
    qtbot.wait(200)
    assert svc.autologin_status().password_set
    p.confirm = lambda *a, **k: True  # type: ignore[method-assign]
    b.delete_credentials()
    qtbot.waitUntil(lambda: not svc.autologin_status().password_set, timeout=TIMEOUT)
    qtbot.waitUntil(lambda: b.status is not None and not b.status.username_set, timeout=TIMEOUT)


@pytest.mark.parametrize(
    ("outcome", "visible"),
    [
        ("failed", True),
        ("timeout", True),
        ("no_permission", True),
        ("ok", False),
        ("second_factor", False),
        ("captcha", False),
    ],
)
def test_warning_bar_only_for_failures(qtbot, env: Env, outcome: str, visible: bool) -> None:  # type: ignore[no-untyped-def]
    svc.write_last_login(
        at=datetime(2026, 12, 14, 9, 30),
        auth_host="authserver.example.edu.cn",
        outcome=outcome,  # type: ignore[arg-type]
    )
    b = _block(qtbot, env)
    assert b.warn.isVisibleTo(b) is visible
    assert "2026-12-14 09:30" in b.last_line.text()
    if visible:
        assert WARN_TEXT in _all_text(b.warn)


def test_no_record_hides_bar(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    b = _block(qtbot, env)
    assert not b.warn.isVisibleTo(b)
    assert "还没有记录" in b.last_line.text()


def test_advanced_folded_by_default(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    b = _block(qtbot, env)
    assert not b.advanced.isVisibleTo(b)
    b.toggle_advanced()
    assert b.advanced.isVisibleTo(b)
    assert b.mode.currentData() == "auto"
    assert "登录" in b.submit_texts.toPlainText()


# ---- 协助下载对话框 ----


def _plan(autologin: str, extension: str = "ready") -> AssistPlan:
    return AssistPlan(
        items=[
            AssistPlanItem(
                wanted_id="w1",
                doi="10.1000/x",
                title="示例论文",
                landing_url="https://doi.org/10.1000/x",
            )
        ],
        skipped=[],
        watch_dir="",
        extension=extension,  # type: ignore[arg-type]
        autologin=autologin,  # type: ignore[arg-type]
        batch_limit=20,
        min_interval_seconds=20,
        today_remaining=50,
    )


def _run_dialog(
    page: Any, monkeypatch: pytest.MonkeyPatch, plan: AssistPlan
) -> tuple[Any, list[PlanDialog]]:
    seen: list[PlanDialog] = []

    def fake_exec(self: PlanDialog) -> Any:
        seen.append(self)
        return PlanDialog.DialogCode.Accepted

    monkeypatch.setattr(PlanDialog, "exec", fake_exec)
    return page.confirm_assist(plan), seen


def test_assist_dialog_login_checkbox_default_on_when_ready(opened, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    result, _seen = _run_dialog(page, monkeypatch, _plan("ready"))
    assert result == (True, True, True)
    assert page.assist_login_box.text() == "自动登录学校账号"


@pytest.mark.parametrize("state", ["off", "incomplete"])
def test_assist_dialog_login_checkbox_greyed_when_not_ready(
    opened, monkeypatch, state: str
) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    result, seen = _run_dialog(page, monkeypatch, _plan(state))
    assert result == (True, True, False)
    assert not page.assist_login_box.isEnabled() and not page.assist_login_box.isChecked()
    texts = " ".join(lab.text() for lab in seen[0].findChildren(QLabel))
    assert "自动登录学校账号" in texts


def test_assist_dialog_no_extension_no_login(opened, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    result, _seen = _run_dialog(page, monkeypatch, _plan("ready", extension="unpaired"))
    assert result == (True, False, False)


def test_assist_dialog_unticking_extension_disables_login(opened, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    seen: list[PlanDialog] = []

    def fake_exec(self: PlanDialog) -> Any:
        box = next(c for c in self.findChildren(QCheckBox) if c.text() == "使用浏览器扩展")
        box.setChecked(False)
        seen.append(self)
        return PlanDialog.DialogCode.Accepted

    monkeypatch.setattr(PlanDialog, "exec", fake_exec)
    assert page.confirm_assist(_plan("ready")) == (True, False, False)


def test_start_assist_passes_autologin(qtbot, opened, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _win, page, keys, _n = opened
    page.set_category("want")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 2, timeout=TIMEOUT)
    page.confirm_assist = lambda plan: (True, True, True)  # type: ignore[method-assign]
    submitted: list[dict[str, Any]] = []
    assert page.session is not None
    monkeypatch.setattr(
        page.session.runner, "submit", lambda kind, p: submitted.append(p) or "job-1"
    )
    page.start_assist([keys["want"]])
    qtbot.waitUntil(lambda: bool(submitted), timeout=TIMEOUT)
    assert submitted[0]["extension"] is True and submitted[0]["autologin"] is True


# ---- 暂停横幅 ----


def _live(reason: str | None) -> dict[str, Any]:
    paused = {"reason": reason, "at_wanted_id": "w1", "hint": f"提示-{reason}"} if reason else False
    return {"phase": "paused", "paused": paused, "items": [], "extension": {"status": "listening"}}


def test_banner_login_failed_has_open_settings(qtbot) -> None:  # type: ignore[no-untyped-def]
    panel = AssistPanel()
    qtbot.addWidget(panel)
    panel.show()
    got: list[bool] = []
    panel.open_settings.connect(lambda: got.append(True))
    panel.set_live(_live("login_failed"))
    assert panel.paused.isVisible() and "login_failed" in panel.paused.text()
    assert panel.settings_btn.isVisible()
    assert "已暂停" in panel.light.text()  # 扩展暂停后不再来问，不说"等待扩展连接"
    panel.settings_btn.clicked.emit()
    assert got == [True]
    panel.set_live(_live("challenge"))
    assert not panel.settings_btn.isVisible()
    panel.set_live(_live(None))
    assert not panel.paused.isVisible() and not panel.settings_btn.isVisible()


def test_open_settings_navigates_to_extension(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    win, page, _keys, _n = opened
    page.want_panel.assist.open_settings.emit()
    assert win.current_page() == "settings"
    assert win.pages["settings"].section == "extension"
