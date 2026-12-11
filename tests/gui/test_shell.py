"""骨架冒烟（规格 10c 第 8 节第 1 段）：打开示例库，四个入口可切换，任务卡能显示一个假任务。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QImage

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.app import Launcher, SingleInstance, instance_name
from papernest.interfaces.gui.dialogs.jobs_dialog import JobsDialog, order_jobs
from papernest.interfaces.gui.main_window import MainWindow
from papernest.interfaces.gui.splash import Splash
from papernest.interfaces.gui.text import CREDIT
from papernest.interfaces.gui.widgets.job_card import summarize
from tests.conftest import copy_small_library

TIMEOUT = 15000


@pytest.fixture
def window(qtbot, tmp_path: Path, gui_settings: QSettings) -> Iterator[MainWindow]:  # type: ignore[no-untyped-def]
    lib = copy_small_library(tmp_path / "lib")
    launcher = Launcher(
        lib,
        adapters="none",
        settings=gui_settings,
        interactive=False,
        min_show_ms=0,
        on_screen=False,
    )
    with qtbot.waitSignal(launcher.ready, timeout=TIMEOUT) as blocker:
        launcher.start()
    win = blocker.args[0]
    assert isinstance(win, MainWindow)
    qtbot.addWidget(win)
    yield win
    win.close()
    launcher.shutdown()


def test_opens_sample_library(window: MainWindow) -> None:
    assert window.session is not None
    assert window.session.paper_count > 0
    sub = window.sidebar.brand.subtitle()
    assert sub.startswith("lib · ") and sub.endswith(" 篇")
    assert window.current_page() == "library"
    assert window.windowTitle() == "PaperNest — 文献"
    assert window.sidebar.credit.accessibleName() == CREDIT


def test_four_entries_switch(qtbot, window: MainWindow) -> None:  # type: ignore[no-untyped-def]
    for key, title in (("inbox", "收件"), ("writing", "写作"), ("settings", "设置")):
        qtbot.mouseClick(window.sidebar.nav[key], Qt.MouseButton.LeftButton)
        assert window.current_page() == key
        assert window.sidebar.nav[key].is_checked()
        assert sum(b.is_checked() for b in window.sidebar.nav.values()) == 1
        page = window.pages[key]
        assert window.sidebar.categories.currentWidget() is page.side_widget()
        assert window.windowTitle() == f"PaperNest — {title}"
    window.show_page("library")
    assert window.current_page() == "library"


def test_shortcuts_registered(window: MainWindow) -> None:
    from PySide6.QtGui import QShortcut

    keys = {sc.key().toString() for sc in window.findChildren(QShortcut)}
    assert {"Ctrl+1", "Ctrl+2", "Ctrl+3", "Ctrl+4"} <= keys


def _fake_running_job(window: MainWindow) -> str:
    assert window.session is not None
    state = window.session.ctx.state
    rec = state.job_create("ingest", {"paths": []})
    state.job_update(
        rec.id, status="running", progress_done=2, progress_total=5, message="抽取元数据"
    )
    state.job_heartbeat(rec.id)
    return rec.id


def test_job_card_shows_fake_job(qtbot, window: MainWindow) -> None:  # type: ignore[no-untyped-def]
    card = window.sidebar.job_card
    qtbot.waitUntil(lambda: window.bridge.last is not None, timeout=TIMEOUT)
    # 没有任务时也显示，能点开看任务记录（10c 第 7 段验收改）
    assert card.isVisibleTo(window) and card.idle and card.line1 == "没有进行中的任务"

    _fake_running_job(window)
    window.bridge.poll()
    qtbot.waitUntil(lambda: not card.idle, timeout=TIMEOUT)
    assert card.line1 == "入库 2 / 5"
    assert card.line2 == "抽取元数据"
    assert card.fraction == pytest.approx(0.4)
    img = card.grab().toImage()
    assert not img.isNull() and img.width() > 100


def test_jobs_dialog_lists_and_details(qtbot, window: MainWindow) -> None:  # type: ignore[no-untyped-def]
    job_id = _fake_running_job(window)
    assert window.session is not None
    window.bridge.poll()
    qtbot.waitUntil(lambda: bool(window.bridge.last and window.bridge.last.active), timeout=TIMEOUT)
    dlg = JobsDialog(window.session, window.bridge, window)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    qtbot.addWidget(dlg)
    assert dlg.job_ids()[0] == job_id
    assert dlg.title.text() == "入库"
    assert "2 / 5" in dlg.status_line.text()
    assert dlg.cancel_btn.isVisibleTo(dlg) and not dlg.resume_btn.isVisibleTo(dlg)
    window.session.ctx.state.job_log(job_id, "第 1 篇完成")
    dlg.on_snapshot(window.bridge.last)
    qtbot.waitUntil(lambda: "第 1 篇完成" in dlg.log.toPlainText(), timeout=TIMEOUT)


def test_empty_jobs_dialog(qtbot, window: MainWindow) -> None:  # type: ignore[no-untyped-def]
    qtbot.waitUntil(lambda: window.bridge.last is not None, timeout=TIMEOUT)
    assert window.session is not None
    dlg = JobsDialog(window.session, window.bridge, window)
    qtbot.addWidget(dlg)
    assert dlg.job_ids() == []
    assert dlg.title.text() == "没有任务"


def test_summarize_and_order() -> None:
    from papernest.core.state import JobRecord

    now = datetime.now().isoformat()

    def rec(i: str, status: str, created: str, **kw: object) -> JobRecord:
        return JobRecord(id=i, kind="cite", params={}, status=status, created_at=created, **kw)  # type: ignore[arg-type]

    a = rec("a", "succeeded", "2026-01-01T00:00:00")
    b = rec("b", "running", "2025-01-01T00:00:00")
    c = rec("c", "queued", now)
    assert [j.id for j in order_jobs([a, b, c], [b, c])] == ["c", "b", "a"]
    line1, line2, frac = summarize([c, b])
    assert line1 == "引文献 · 进行中" and frac is None and line2 == "另有 1 个任务"
    assert summarize([]) == ("", "", None)


def test_missing_library_fails_cleanly(qtbot, tmp_path: Path, gui_settings: QSettings) -> None:  # type: ignore[no-untyped-def]
    launcher = Launcher(
        tmp_path / "nope",
        adapters="none",
        settings=gui_settings,
        interactive=False,
        min_show_ms=0,
        on_screen=False,
    )
    with qtbot.waitSignal(launcher.failed, timeout=TIMEOUT) as blocker:
        launcher.start()
    err = blocker.args[0]
    assert isinstance(err, PaperNestError)
    assert err.code == ErrorCode.LIBRARY_NOT_FOUND
    assert launcher.window is None


_NOTIFY = """
import sys
from PySide6.QtCore import QCoreApplication
from papernest.interfaces.gui.app import SingleInstance
app = QCoreApplication([])
sys.exit(0 if SingleInstance(sys.argv[1]).notify_existing(3000) else 3)
"""


def test_single_instance(qtbot, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """第二个进程连上已有实例：它返回"已通知"，已有实例收到 activated。"""
    import subprocess
    import sys

    from PySide6.QtCore import QProcess

    name = f"papernest-test-{tmp_path.name}"
    first = SingleInstance(name)
    assert not first.notify_existing(100)  # 没人监听
    assert first.listen()
    proc = QProcess()
    with qtbot.waitSignal(first.activated, timeout=TIMEOUT):
        proc.start(sys.executable, ["-c", _NOTIFY, name])
    assert proc.waitForFinished(TIMEOUT)
    assert proc.exitCode() == 0
    first.close()
    # 监听关闭后再通知：没人接
    r = subprocess.run([sys.executable, "-c", _NOTIFY, name], timeout=60, check=False)
    assert r.returncode == 3


def test_instance_name_hides_user() -> None:
    n = instance_name("某用户")
    assert n.startswith("papernest-gui-") and "某用户" not in n
    assert n == instance_name("某用户") != instance_name("另一人")


def test_splash_renders(qtbot) -> None:  # type: ignore[no-untyped-def]
    s = Splash()
    s.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    qtbot.addWidget(s)
    s.set_step(1, "打开库")
    s.set_library("示例库 · 12 篇")
    assert s.fraction == pytest.approx(0.5)
    img = s.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
    assert (img.width(), img.height()) == (560, 340)
    # 中部是米白底（点阵之间），不是空白
    c = img.pixelColor(30, 170)
    assert (c.red(), c.green(), c.blue()) in {(0xF0, 0xEE, 0xE6), (0xE2, 0xDD, 0xD1)}


def test_tag_style() -> None:
    dot = theme.TAG_PALETTE[3][2]
    assert theme.tag_style("任意", dot) == theme.TagStyle(*theme.TAG_PALETTE[3])
    assert theme.tag_style("任意", dot.lower()) == theme.TagStyle(*theme.TAG_PALETTE[3])
    a, b = theme.tag_style("析氧", None), theme.tag_style("析氧", None)
    assert a == b and (a.bg, a.fg, a.dot) in theme.TAG_PALETTE
    custom = theme.tag_style("x", "#336699")
    assert custom.dot == "#336699" and custom.bg != custom.dot


def test_gui_opens_last_used_library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 不带参数启动：打开最近列表里第一个还在的库，而不是只认 default_library（10c 第 7 段验收）
    from papernest.interfaces.gui.session import gui_library_path
    from papernest.services.context import remember_library

    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)
    a = copy_small_library(tmp_path / "a")
    b = copy_small_library(tmp_path / "b")
    remember_library(a)
    remember_library(b)
    remember_library(tmp_path / "gone")  # 最近的一个已不存在：跳过
    assert gui_library_path(None) == b.resolve()
    assert gui_library_path(a) == a  # 显式参数优先
    monkeypatch.setenv("PAPERNEST_LIBRARY", str(a))
    assert gui_library_path(None) == a
