"""界面测试：没装 PySide6 时整目录跳过。

Windows 上用原生平台（DirectWrite 渲染与系统字体，量居中才有意义；离屏平台在 Windows
上读不到雅黑），窗口一律 WA_DontShowOnScreen 不上屏；其他系统用 offscreen。
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import QSettings, QThreadPool  # noqa: E402
from PySide6.QtGui import QFontDatabase  # noqa: E402

from papernest.interfaces.gui import theme  # noqa: E402

CJK_FONT = "Microsoft YaHei UI"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    here = Path(__file__).parent
    for item in items:
        if here in Path(str(item.fspath)).parents:
            item.add_marker(pytest.mark.gui)


@pytest.fixture(autouse=True)
def _qt_setup(qapp: object) -> Iterator[None]:
    theme.load_fonts()
    yield
    # 等工作线程里的服务调用都结束，免得下一个测试的临时目录被占着
    QThreadPool.globalInstance().waitForDone(5000)


@pytest.fixture(autouse=True)
def _no_real_word(monkeypatch: pytest.MonkeyPatch) -> None:
    """界面测试不起真 Word（规格 10c 第 7 节）：没注入 ctx.word 的会话拿到一个没有文档的 FakeWord。

    否则点到写作页时 Word 块会经 COM 读本机正开着的 Word，卡住线程池（第 6 段发现）。
    """
    from tests.fakes.word import FakeWord

    try:
        from papernest.services.word import com
    except ImportError:
        return
    monkeypatch.setattr(com, "get_word_port", lambda: FakeWord([]))


class FakeHotkeyBackend:
    """全局快捷键替身：记下注册与注销，不碰系统；`taken` 里的键位注册失败（模拟被占用）。"""

    def __init__(self) -> None:
        self.registered: dict[int, tuple[int, int]] = {}
        self.taken: set[tuple[int, int]] = set()
        self.log: list[str] = []

    def register(self, hotkey_id: int, mods: int, vk: int) -> bool:
        self.log.append(f"register {mods:#x} {vk:#x}")
        if (mods, vk) in self.taken:
            return False
        self.registered[hotkey_id] = (mods, vk)
        return True

    def unregister(self, hotkey_id: int) -> None:
        self.log.append("unregister")
        self.registered.pop(hotkey_id, None)


@pytest.fixture(autouse=True)
def hotkey_backend(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeHotkeyBackend]:
    """界面测试绝不向系统真注册全局快捷键（10g）：单例用替身后端，用完丢掉。"""
    from papernest.interfaces.gui import hotkey

    backend = FakeHotkeyBackend()
    hotkey.reset_shared()
    monkeypatch.setattr(hotkey, "default_backend", lambda: backend)
    yield backend
    hotkey.reset_shared()


@pytest.fixture
def gui_settings(tmp_path: Path) -> QSettings:
    return QSettings(str(tmp_path / "gui.ini"), QSettings.Format.IniFormat)


@pytest.fixture
def need_cjk_font() -> None:
    if CJK_FONT not in QFontDatabase.families():
        pytest.skip(f"系统没有 {CJK_FONT}")
