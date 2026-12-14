"""设置页（规格 10c 第 5.5 节、第 6 段约定、第 7 节）。

库用 tests/gui/sample_library.py 的虚构样例；凭据库是 tests/conftest.py 的内存替身；
不触网。对话框都经面板上可替换的方法（confirm_* / ask_* / pick_*），测试里换成记录器。
注意：QTest.keyClicks 不能输入中文，中文一律 setText / setPlainText。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import keyring
import pytest
from PySide6.QtCore import QSettings

from papernest.adapters import secrets
from papernest.core.library import load_user_config
from papernest.interfaces.gui.app import Launcher
from papernest.interfaces.gui.main_window import MainWindow
from papernest.interfaces.gui.pages.settings import SettingsPage
from papernest.services import maintenance as mt
from tests.gui.sample_library import FEATURED, make_sample_library
from tests.gui.test_library_page import TIMEOUT, _open

SECRET_VALUE = "sk-test-not-a-real-key-0123456789"


class Env:
    def __init__(self, win: MainWindow, launcher: Launcher, settings: QSettings, tmp: Path) -> None:
        self.win = win
        self.launcher = launcher
        self.settings = settings
        self.tmp = tmp
        self.notices: list[str] = []
        self.errors: list[BaseException] = []
        self.opened: list[Path] = []
        self.hook(win)

    def hook(self, win: MainWindow) -> None:
        self.win = win
        win.show_notice = self.notices.append  # type: ignore[method-assign]
        win.show_error = self.errors.append  # type: ignore[method-assign]
        assert win.session is not None
        win.session.ctx.opener = self.opened.append  # type: ignore[misc]

    @property
    def page(self) -> SettingsPage:
        p = self.win.pages["settings"]
        assert isinstance(p, SettingsPage)
        return p

    @property
    def ctx(self) -> Any:
        assert self.win.session is not None
        return self.win.session.ctx

    def panel(self, key: str) -> Any:
        return self.page.panel(key)

    def show(self, qtbot: Any, key: str) -> Any:
        self.win.show_page("settings")
        self.page.set_section(key)
        p = self.panel(key)
        qtbot.waitUntil(lambda: p.loaded, timeout=TIMEOUT)
        return p


@pytest.fixture
def env(
    qtbot,  # type: ignore[no-untyped-def]
    tmp_path_factory: pytest.TempPathFactory,
    gui_settings: QSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Env]:
    monkeypatch.delenv(secrets.ENV_LLM_KEY, raising=False)
    tmp = tmp_path_factory.mktemp("s")
    lib = make_sample_library(tmp / "lib", 10)
    win, launcher = _open(qtbot, lib, gui_settings)
    e = Env(win, launcher, gui_settings, tmp)
    # pytest-qt 先关窗再收尾：默认放弃未保存修改，免得关窗时弹模态框
    for p in e.page.panels.values():
        p.ask_discard = lambda: True  # type: ignore[method-assign]
    yield e
    e.win.close()
    launcher.shutdown()


# ---- 结构 ----


def test_all_sections_render(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    page = env.page
    assert [i.label for i in page.sections.items] == [
        "文献库",
        "LLM 密钥",
        "课题说明",
        "词表",
        "库配置",
        "写作",
        "浏览器扩展",
        "维护",
        "用量",
    ]
    for key in page.panels:
        p = env.show(qtbot, key)
        assert page.stack.currentWidget() is p
        assert page.sections.active == key
    assert env.settings.value("settings/section") == "usage"
    assert not env.errors


def test_library_section(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "library")
    qtbot.waitUntil(lambda: p.info is not None, timeout=TIMEOUT)
    assert p.facts["papers"].text() == "10 篇"
    assert p.facts["format"].text().startswith("v")
    assert p.info.root.endswith("lib")
    # 当前库在最近列表里，没有"切换"按钮
    assert p.recent_rows and p.recent_rows[0][1] is None


def test_recent_remove_only_drops_the_entry(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    from papernest.services.context import remember_library

    other = make_sample_library(env.tmp / "other", 2)
    remember_library(other)
    p = env.show(qtbot, "library")
    qtbot.waitUntil(lambda: str(other.resolve()) in p.remove_buttons, timeout=TIMEOUT)
    # 当前库没有"移除"
    assert all(not Path(k).samefile(env.ctx.library.root) for k in p.remove_buttons)
    p.remove_buttons[str(other.resolve())].click()
    qtbot.waitUntil(lambda: str(other.resolve()) not in p.remove_buttons, timeout=TIMEOUT)
    recent = [Path(x).resolve() for x in load_user_config().recent_libraries]
    assert other.resolve() not in recent
    assert (other / "papernest.toml").is_file()  # 文件夹不动
    assert not env.errors


# ---- 库配置 ----


def _toml(env: Env) -> str:
    return (env.ctx.library.root / "papernest.toml").read_text(encoding="utf-8")


def test_config_save_two_fields_via_preview(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "config")
    qtbot.waitUntil(lambda: bool(p.fields), timeout=TIMEOUT)
    assert not p.save_btn.isEnabled()
    p.fields["llm.model_summarize"].set_value("deepseek-v4-flash")
    p.fields["ingest.skip_non_journal"].set_value(False)
    assert p.save_btn.text() == "保存更改 · 2"
    assert p.fields["llm.model_summarize"].old.text() == "原为 deepseek-v4-pro"
    assert p.fields["llm.model_summarize"].hint.text() == "已改"
    seen: list[list[tuple[str, Any]]] = []

    def confirm(changes: list[tuple[str, Any]]) -> bool:
        seen.append(changes)
        return True

    p.confirm_changes = confirm  # type: ignore[method-assign]
    p.save()
    qtbot.waitUntil(
        lambda: not p.saving and env.ctx.library.config.ingest.skip_non_journal is False,
        timeout=TIMEOUT,
    )
    assert [(label, c.key) for label, c in seen[0]] == [
        ("总结档模型", "llm.model_summarize"),
        ("跳过非期刊材料", "ingest.skip_non_journal"),
    ]
    text = _toml(env)
    assert 'model_summarize = "deepseek-v4-flash"' in text
    assert "skip_non_journal = false" in text
    # 表单重读后没有改动
    qtbot.waitUntil(lambda: p.save_btn.text() == "保存更改", timeout=TIMEOUT)
    assert env.notices[-1] == "已保存 2 项库配置"


def test_config_cancel_and_discard(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "config")
    qtbot.waitUntil(lambda: bool(p.fields), timeout=TIMEOUT)
    before = _toml(env)
    p.fields["llm.max_concurrency"].set_value(9)
    asked: list[int] = []
    p.confirm_changes = lambda ch: asked.append(len(ch)) or False  # type: ignore[method-assign]
    p.save()
    qtbot.waitUntil(lambda: bool(asked), timeout=TIMEOUT)
    qtbot.wait(200)
    assert _toml(env) == before
    assert p.dirty
    p.discard()
    assert not p.dirty
    assert p.fields["llm.max_concurrency"].edit.text() == "4"
    assert p.save_btn.text() == "保存更改"


def test_config_invalid_value_marked(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "config")
    qtbot.waitUntil(lambda: bool(p.fields), timeout=TIMEOUT)
    before = _toml(env)
    p.fields["acquire.extension_port"].set_value(70000)  # 超出 1–65535
    p.confirm_changes = lambda ch: pytest.fail("不该走到预览")  # type: ignore[method-assign]
    p.save()
    qtbot.waitUntil(lambda: bool(env.errors), timeout=TIMEOUT)
    assert p.fields["acquire.extension_port"].error == "值不合法"
    assert _toml(env) == before


def test_config_readonly_and_choice(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "config")
    qtbot.waitUntil(lambda: bool(p.fields), timeout=TIMEOUT)
    assert p.fields["note.sections"].readonly is not None
    combo = p.fields["word.cite_position"].combo
    assert combo is not None and combo.currentText() == "标点前"
    assert p.fields["ingest.exclude_folder_names"].spec.kind == "list"


# ---- 密钥 ----


def test_key_save_clears_field_and_never_stored_in_settings(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "key")
    qtbot.waitUntil(lambda: p.status is not None, timeout=TIMEOUT)
    assert p.pill.label == "未设置"
    p.field.setText(SECRET_VALUE)
    p.save()
    assert p.field.text() == ""  # 点下就清空
    qtbot.waitUntil(lambda: p.status is not None and p.status.source == "keyring", timeout=TIMEOUT)
    assert p.pill.label == "已设置（系统凭据库）"
    assert keyring.get_password(secrets.SERVICE, secrets.LLM_KEY_NAME) == SECRET_VALUE
    env.settings.sync()
    ini = Path(env.settings.fileName())
    assert not ini.exists() or SECRET_VALUE not in ini.read_text(encoding="utf-8", errors="ignore")
    assert all(SECRET_VALUE not in n for n in env.notices)


def test_key_delete_asks_first(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    secrets.set_secret(secrets.LLM_KEY_NAME, SECRET_VALUE)
    p = env.show(qtbot, "key")
    qtbot.waitUntil(lambda: p.status is not None and p.status.source == "keyring", timeout=TIMEOUT)
    p.confirm = lambda *a, **k: False  # type: ignore[method-assign]
    p.delete()
    qtbot.wait(200)
    assert secrets.get_secret(secrets.LLM_KEY_NAME) == SECRET_VALUE
    p.confirm = lambda *a, **k: True  # type: ignore[method-assign]
    p.delete()
    qtbot.waitUntil(lambda: p.status is not None and p.status.source == "none", timeout=TIMEOUT)
    assert secrets.get_secret(secrets.LLM_KEY_NAME) is None


# ---- 课题说明与词表 ----


def test_profile_save_via_diff(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "profile")
    qtbot.waitUntil(lambda: p.file is not None, timeout=TIMEOUT)
    path = env.ctx.library.root / "profile.md"
    before = path.read_text(encoding="utf-8") if path.exists() else ""
    p.editor.setPlainText("# 课题\n\n阴离子交换膜电解水。\n")
    assert p.dirty and p.save_btn.isEnabled()
    diffs: list[str] = []
    p.confirm_save = lambda ch: diffs.append(ch.diff) or False  # type: ignore[method-assign]
    p.save()
    qtbot.waitUntil(lambda: bool(diffs), timeout=TIMEOUT)
    qtbot.wait(200)
    assert (path.read_text(encoding="utf-8") if path.exists() else "") == before
    assert "+阴离子交换膜电解水。" in diffs[0]
    p.confirm_save = lambda ch: True  # type: ignore[method-assign]
    p.save()
    qtbot.waitUntil(lambda: not p.dirty, timeout=TIMEOUT)
    assert path.read_text(encoding="utf-8") == "# 课题\n\n阴离子交换膜电解水。\n"
    qtbot.waitUntil(lambda: "阴离子交换膜" in p.preview.source_text(), timeout=TIMEOUT)


def test_vocab_error_marks_line_and_blocks_save(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "vocab")
    qtbot.waitUntil(lambda: p.file is not None and p.preview_rows() > 0, timeout=TIMEOUT)
    good = p.editor.toPlainText()
    lines = good.splitlines()
    p.editor.setPlainText("\n".join([*lines, "  - name: [未闭合"]) + "\n")
    qtbot.waitUntil(lambda: p.editor.error_line is not None, timeout=TIMEOUT)
    assert p.error_label.isVisible() or not p.isVisible()
    assert p.error_label.text().startswith(f"第 {p.editor.error_line} 行：")
    assert "\n" not in p.error_label.text()
    assert p.editor.error_line >= len(lines)
    p.confirm_save = lambda ch: pytest.fail("YAML 错误不该到 diff")  # type: ignore[method-assign]
    p.save()
    qtbot.waitUntil(lambda: bool(env.errors), timeout=TIMEOUT)
    # 改回去：错误消失
    p.editor.setPlainText(good)
    qtbot.waitUntil(lambda: p.editor.error_line is None, timeout=TIMEOUT)


def test_vocab_save_and_tab_switch_asks(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "vocab")
    qtbot.waitUntil(lambda: p.file is not None, timeout=TIMEOUT)
    path = env.ctx.library.root / "vocab" / "tags.yaml"
    text = p.editor.toPlainText() + "- name: 测试新标签\n  aliases: []\n"
    p.editor.setPlainText(text)
    # 未保存时切到"期刊与顶刊"：选"取消"留在原处
    p.ask_discard = lambda: False  # type: ignore[method-assign]
    p.request_vocab("journals")
    assert p.name == "tags" and p.chips["tags"].is_checked()
    p.confirm_save = lambda ch: True  # type: ignore[method-assign]
    p.save()
    qtbot.waitUntil(lambda: not p.dirty, timeout=TIMEOUT)
    assert "测试新标签" in path.read_text(encoding="utf-8")
    qtbot.waitUntil(lambda: "测试新标签" in [t.name for t in env.ctx.vocab.tags], timeout=TIMEOUT)
    p.request_vocab("journals")
    qtbot.waitUntil(lambda: p.file is not None and p.file.name == "journals.yaml", timeout=TIMEOUT)


def test_leaving_dirty_section_asks(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "profile")
    qtbot.waitUntil(lambda: p.file is not None, timeout=TIMEOUT)
    p.editor.setPlainText("改了没存")
    p.ask_discard = lambda: False  # type: ignore[method-assign]
    env.page.request_section("usage")
    assert env.page.section == "profile"
    env.win.show_page("library")
    assert env.win.current_page() == "settings"
    p.ask_discard = lambda: True  # type: ignore[method-assign]
    env.page.request_section("usage")
    assert env.page.section == "usage"
    assert not p.dirty


# ---- 浏览器扩展 ----


def test_extension_pair_and_reset(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "extension")
    qtbot.waitUntil(lambda: p.status is not None, timeout=TIMEOUT)
    assert p.pill.label == "未配对" and p.pair_btn.text() == "生成配对令牌"
    tokens: list[tuple[str, int]] = []
    p.show_token = lambda t, port: tokens.append((t, port))  # type: ignore[method-assign]
    p.pair()
    qtbot.waitUntil(lambda: bool(tokens), timeout=TIMEOUT)
    assert tokens[0][0] == secrets.get_extension_token()
    assert tokens[0][1] == env.ctx.library.config.acquire.extension_port
    qtbot.waitUntil(lambda: p.status is not None and p.status.paired, timeout=TIMEOUT)
    assert p.pair_btn.text() == "重新配对…"
    assert not p.steps_card.isVisibleTo(p)
    # 重新配对：确认框取消就不换
    p.confirm = lambda *a, **k: False  # type: ignore[method-assign]
    p.pair()
    qtbot.wait(300)
    assert len(tokens) == 1
    p.confirm = lambda *a, **k: True  # type: ignore[method-assign]
    p.pair()
    qtbot.waitUntil(lambda: len(tokens) == 2, timeout=TIMEOUT)
    assert tokens[1][0] != tokens[0][0]
    assert tokens[1][0] == secrets.get_extension_token()


def test_token_dialog_masks_and_forgets(qtbot) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.dialogs.settings_dialogs import TokenDialog

    dlg = TokenDialog("tok-123", 47615)
    qtbot.addWidget(dlg)
    assert not dlg.visible()
    dlg.toggle_visible()
    assert dlg.visible() and dlg.show_btn.text() == "隐藏"
    dlg.done(0)
    assert dlg.field.text() == ""


# ---- 维护 ----


def test_doctor_groups(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "maintenance")
    p.run_doctor()
    qtbot.waitUntil(lambda: p.report is not None, timeout=TIMEOUT)
    rep = p.report
    shown = p.issue_lines()
    infos = [i for i in rep.issues if i.severity == "info"]
    if any(i.severity != "info" for i in rep.issues):
        assert shown and not shown[0].startswith("提示")
    assert all(not ln.startswith("提示 ") for ln in shown)
    p.show_all.set_on(True, emit=True)
    if infos:
        assert any(ln.startswith("提示 ") for ln in p.issue_lines())


def test_rebuild_index(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "maintenance")
    p.rebuild()
    qtbot.waitUntil(lambda: p.rebuild_result.text().startswith("已重建：10 篇"), timeout=TIMEOUT)


def test_trash_restore_via_plan(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    ctx = env.ctx
    key = FEATURED[1][0]
    mt.apply_delete(ctx, mt.plan_delete(ctx, [key]))
    note = ctx.library.root / "notes" / f"{key}.md"
    assert not note.exists()
    p = env.show(qtbot, "maintenance")
    qtbot.waitUntil(lambda: len(p.trash) == 1, timeout=TIMEOUT)
    assert p.trash_table.item(0, 1).text() == "删除"
    assert not p.restore_btn.isEnabled()
    p.trash_table.selectRow(0)
    assert p.restore_btn.isEnabled()
    asked: list[tuple[str, list[str]]] = []

    def confirm(title: str, summary: str, items: list[str], **kw: Any) -> bool:
        asked.append((summary, items))
        return True

    p.confirm_plan = confirm  # type: ignore[method-assign]
    p.restore_selected()
    qtbot.waitUntil(lambda: note.exists() and not p.trash, timeout=TIMEOUT)
    assert asked[0][0].startswith("恢复 ")
    assert any(f.endswith(f"{key}.md") for f in asked[0][1])


def test_export_bib_then_reveal(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "maintenance")
    assert not p.reveal_btn.isEnabled()
    p.export_kind.setCurrentIndex(0)  # BibTeX
    p.export()
    qtbot.waitUntil(lambda: p.last_export_dir is not None, timeout=TIMEOUT)
    assert p.reveal_btn.isEnabled()
    assert p.export_result.text().startswith("已导出：")
    exported = list(p.last_export_dir.glob("*.bib"))
    assert exported
    p.reveal_export()
    qtbot.waitUntil(lambda: bool(env.opened), timeout=TIMEOUT)
    assert env.opened[0] == p.last_export_dir


def test_export_folder_cancel_writes_nothing(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "maintenance")
    dest = env.tmp / "out"
    p.pick_folder = lambda: dest  # type: ignore[method-assign]
    p.export_kind.setCurrentIndex(3)
    p.export()  # 没填标签：只提示
    assert env.notices[-1] == "复制到文件夹要先填标签"
    p.export_tags.setText("单原子")
    asked: list[str] = []
    p.confirm_plan = lambda title, summary, items, **kw: asked.append(summary) or False  # type: ignore[method-assign]
    p.export()
    qtbot.waitUntil(lambda: bool(asked), timeout=TIMEOUT)
    qtbot.wait(200)
    assert asked[0].startswith("把 ")
    assert not dest.exists() or not any(dest.iterdir())
    assert p.export_btn.isEnabled()


# ---- 用量 ----


def test_usage_table(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    from datetime import datetime, timedelta

    st = env.ctx.state
    now = datetime.now()
    st.usage_add(
        at=now,
        job_id=None,
        tier="extract",
        model="m-flash",
        prompt_tokens=1000,
        completion_tokens=100,
    )
    st.usage_add(
        at=now,
        job_id=None,
        tier="summarize",
        model="m-flash",
        prompt_tokens=2000,
        completion_tokens=300,
    )
    st.usage_add(
        at=now - timedelta(days=60),
        job_id=None,
        tier="extract",
        model="m-flash",
        prompt_tokens=5,
        completion_tokens=5,
    )
    p = env.show(qtbot, "usage")
    qtbot.waitUntil(lambda: bool(p.rows), timeout=TIMEOUT)
    assert p.rows[0] == ["抽取档", "m-flash", "1", "1,000", "100"]
    assert p.rows[-1] == ["合计", "", "2", "3,000", "400"]
    p.set_range("all")
    qtbot.waitUntil(lambda: p.rows and p.rows[-1][2] == "3", timeout=TIMEOUT)
    p.set_range("7d")
    qtbot.waitUntil(lambda: p.rows and p.rows[-1][2] == "2", timeout=TIMEOUT)


# ---- 库切换与新建 ----


def _switched(qtbot, env: Env, path: Path, force: bool = False) -> MainWindow:  # type: ignore[no-untyped-def]
    with qtbot.waitSignal(env.launcher.switched, timeout=TIMEOUT) as blocker:
        env.page.request_switch(path, force)
    win = blocker.args[0]
    assert isinstance(win, MainWindow)
    qtbot.addWidget(win)
    env.hook(win)
    for p in env.page.panels.values():
        p.ask_discard = lambda: True  # type: ignore[method-assign]
    return win


def test_switch_library_rebuilds_window(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    other = make_sample_library(env.tmp / "other", 4)
    old_win, old_session = env.win, env.win.session
    win = _switched(qtbot, env, other)
    assert win is not old_win
    assert win.session is not None and win.session.path == other
    assert env.launcher.window is win and env.launcher.session is win.session
    assert old_session is not None and old_session._closed
    assert win.current_page() == "settings"
    assert win.sidebar.brand.subtitle().startswith("other")
    recent = load_user_config().recent_libraries
    assert Path(recent[0]).resolve() == other.resolve()


def test_switch_with_running_job_asks(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    other = make_sample_library(env.tmp / "other", 4)
    st = env.ctx.state
    rec = st.job_create("ingest", {"paths": []})
    st.job_update(rec.id, status="running")
    asked: list[int] = []
    env.win.ask_force_switch = lambda n: asked.append(n) or False  # type: ignore[method-assign]
    env.page.request_switch(other)
    qtbot.waitUntil(lambda: bool(asked), timeout=TIMEOUT)
    qtbot.wait(200)
    assert asked == [1]
    assert env.launcher.window is env.win  # 没换
    env.win.ask_force_switch = lambda n: True  # type: ignore[method-assign]
    with qtbot.waitSignal(env.launcher.switched, timeout=TIMEOUT) as blocker:
        env.page.request_switch(other)
    win = blocker.args[0]
    qtbot.addWidget(win)
    env.hook(win)
    assert win.session.path == other


def test_switch_to_bad_folder_keeps_window(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    bad = env.tmp / "empty"
    bad.mkdir()
    old = env.win
    env.page.request_switch(bad)
    qtbot.waitUntil(lambda: bool(env.errors), timeout=TIMEOUT)
    assert env.launcher.window is old and old.session is not None and not old.session._closed


def test_switch_blocked_by_unsaved_changes(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    other = make_sample_library(env.tmp / "other", 4)
    p = env.show(qtbot, "profile")
    qtbot.waitUntil(lambda: p.file is not None, timeout=TIMEOUT)
    p.editor.setPlainText("没存")
    p.ask_discard = lambda: False  # type: ignore[method-assign]
    env.page.request_switch(other)
    qtbot.wait(400)
    assert env.launcher.window is env.win


def test_new_library_via_plan(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    p = env.show(qtbot, "library")
    target = env.tmp / "新库"
    p.ask_new_library = lambda: (target, "新的库")  # type: ignore[method-assign]
    plans: list[Any] = []
    p.confirm_init = lambda plan: plans.append(plan) or False  # type: ignore[method-assign]
    p.new_library()
    qtbot.waitUntil(lambda: bool(plans), timeout=TIMEOUT)
    qtbot.wait(200)
    assert not (target / "papernest.toml").exists()
    assert "papernest.toml" in plans[0].will_create
    p.confirm_init = lambda plan: True  # type: ignore[method-assign]
    p.confirm = lambda *a, **k: False  # type: ignore[method-assign]  # 不切换
    p.new_library()
    qtbot.waitUntil(lambda: (target / "papernest.toml").exists(), timeout=TIMEOUT)
    qtbot.waitUntil(lambda: any("新的库" in n for n in env.notices), timeout=TIMEOUT)
    assert env.launcher.window is env.win


def test_open_other_switches(qtbot, env: Env) -> None:  # type: ignore[no-untyped-def]
    other = make_sample_library(env.tmp / "other", 3)
    p = env.show(qtbot, "library")
    p.pick_folder = lambda: other  # type: ignore[method-assign]
    with qtbot.waitSignal(env.launcher.switched, timeout=TIMEOUT) as blocker:
        p.open_other()
    win = blocker.args[0]
    qtbot.addWidget(win)
    env.hook(win)
    assert win.session.path == other


# ---- 首次无库 ----


def test_first_run_open_existing(qtbot, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.dialogs.first_run import FirstRunDialog

    lib = make_sample_library(tmp_path / "lib", 2)
    dlg = FirstRunDialog("未指定文献库")
    qtbot.addWidget(dlg)
    empty = tmp_path / "empty"
    empty.mkdir()
    dlg.pick_folder = lambda: empty  # type: ignore[method-assign]
    dlg.open_existing()
    assert dlg.chosen is None and dlg.error.text().startswith("这个文件夹里没有文献库")
    dlg.pick_folder = lambda: lib  # type: ignore[method-assign]
    dlg.open_existing()
    assert dlg.chosen == lib


def test_first_run_new_library(qtbot, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.dialogs.first_run import FirstRunDialog

    dlg = FirstRunDialog()
    qtbot.addWidget(dlg)
    target = tmp_path / "库"
    dlg.ask_new_library = lambda: (target, "我的库")  # type: ignore[method-assign]
    dlg.confirm_init = lambda plan: False  # type: ignore[method-assign]
    dlg.new_library()
    assert dlg.chosen is None and not (target / "papernest.toml").exists()
    dlg.confirm_init = lambda plan: True  # type: ignore[method-assign]
    dlg.new_library()
    assert dlg.chosen is not None and (dlg.chosen / "papernest.toml").exists()


def test_first_run_lists_recent(qtbot, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.dialogs.first_run import FirstRunDialog
    from papernest.services.context import remember_library

    lib = make_sample_library(tmp_path / "lib", 2)
    remember_library(lib)
    remember_library(tmp_path / "gone")
    dlg = FirstRunDialog()
    qtbot.addWidget(dlg)
    assert list(dlg.recent_buttons) == [str(lib.resolve())]
    dlg.recent_buttons[str(lib.resolve())].click()
    assert dlg.chosen == lib.resolve()


def test_launcher_uses_first_run_dialog(
    qtbot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gui_settings: QSettings
) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.dialogs import first_run

    lib = make_sample_library(tmp_path / "lib", 2)
    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)
    monkeypatch.setattr(first_run.FirstRunDialog, "choose", lambda self: lib)
    launcher = Launcher(
        None,
        adapters="none",
        settings=gui_settings,
        interactive=True,
        min_show_ms=0,
        on_screen=False,
    )
    with qtbot.waitSignal(launcher.ready, timeout=TIMEOUT) as blocker:
        launcher.start()
    win = blocker.args[0]
    qtbot.addWidget(win)
    assert win.session.path == lib
    win.close()
    launcher.shutdown()
