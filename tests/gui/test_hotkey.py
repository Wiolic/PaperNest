"""全局快捷键（规格 10g 第 6.1 节）：键位串解析、注册状态、WM_HOTKEY 事件过滤；不真向系统注册。"""

from __future__ import annotations

import ctypes
import sys

import pytest
from PySide6.QtCore import QByteArray, QSettings

from papernest.interfaces.gui import hotkey
from papernest.interfaces.gui.hotkey import (
    DEFAULT_HOTKEY,
    MOD_CONTROL,
    MOD_SHIFT,
    MOD_WIN,
    GlobalHotkey,
    format_hotkey,
    hotkey_from_qt,
    parse_hotkey,
)
from tests.gui.conftest import FakeHotkeyBackend


def test_parse_default_and_normalization() -> None:
    spec = parse_hotkey(DEFAULT_HOTKEY)
    assert spec.mods == MOD_CONTROL | MOD_SHIFT and spec.vk == ord("I")
    assert format_hotkey(spec) == "Ctrl+Shift+I"
    assert format_hotkey(parse_hotkey("ctrl+alt+shift+c")) == "Ctrl+Alt+Shift+C"
    assert hotkey.normalize_hotkey(" shift + alt+CTRL+c ") == "Ctrl+Alt+Shift+C"
    assert hotkey.normalize_hotkey("win+f5") == "Win+F5"
    assert parse_hotkey("Win+F5").mods == MOD_WIN and parse_hotkey("Win+F5").vk == 0x74
    assert hotkey.normalize_hotkey("ctrl+space") == "Ctrl+Space"
    assert hotkey.normalize_hotkey("Alt+9") == "Alt+9"
    assert hotkey.normalize_hotkey("") == ""


@pytest.mark.parametrize(
    "bad", ["C", "Ctrl+", "Ctrl+Alt", "Ctrl+C+D", "Ctrl+Ctrl+C", "Ctrl+Nope", "+", "Ctrl+F25"]
)
def test_parse_rejects(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_hotkey(bad)


def test_hotkey_from_qt() -> None:
    ctrl, alt, shift = 0x04000000, 0x08000000, 0x02000000
    assert hotkey_from_qt(ord("C"), ctrl | alt | shift) == "Ctrl+Alt+Shift+C"
    assert hotkey_from_qt(0x01000030, ctrl) == "Ctrl+F1"
    assert hotkey_from_qt(ord("C"), 0) is None  # 没有修饰键
    assert hotkey_from_qt(0x01000020, ctrl) is None  # 只按了 Shift/Ctrl 之类
    assert hotkey_from_qt(0x20, alt) == "Alt+Space"


def test_set_key_states(hotkey_backend: FakeHotkeyBackend) -> None:
    hk = GlobalHotkey(hotkey_backend)
    st = hk.set_key("Ctrl+Alt+Shift+C")
    assert (st.state, st.text) == ("ok", "Ctrl+Alt+Shift+C")
    assert hotkey_backend.registered == {hk.hotkey_id: (7, ord("C"))}
    n = len(hotkey_backend.log)
    assert (
        hk.set_key("shift+alt+ctrl+c").state == "ok" and len(hotkey_backend.log) == n
    )  # 不重复注册
    st = hk.set_key("Ctrl+Alt+F9")  # 换键：先注销旧的
    assert st.state == "ok" and hotkey_backend.registered == {hk.hotkey_id: (3, 0x78)}
    hotkey_backend.taken.add((MOD_CONTROL, ord("Q")))
    st = hk.set_key("Ctrl+Q")
    assert st.state == "failed" and st.message == "这个快捷键被占用了"
    assert hotkey_backend.registered == {}  # 旧键已注销，新键没占上
    assert hk.set_key("乱写").state == "invalid"
    assert hk.set_key("").state == "off" and hotkey_backend.registered == {}
    hk.shutdown()


def test_trigger_signal_and_native_filter(qtbot, hotkey_backend: FakeHotkeyBackend) -> None:  # type: ignore[no-untyped-def]
    hk = GlobalHotkey(hotkey_backend)
    hk.set_key(DEFAULT_HOTKEY)
    with qtbot.waitSignal(hk.triggered, timeout=1000):
        hk.fire()
    if sys.platform == "win32":
        from ctypes import wintypes

        assert hk._filter is not None
        msg = wintypes.MSG()
        msg.message, msg.wParam = hotkey.WM_HOTKEY, hk.hotkey_id
        with qtbot.waitSignal(hk.triggered, timeout=1000):
            handled, _ = hk._filter.nativeEventFilter(
                QByteArray(b"windows_generic_MSG"), ctypes.addressof(msg)
            )
        assert handled is True
        msg.wParam = hk.hotkey_id + 1  # 别的热键：不处理
        assert hk._filter.nativeEventFilter(
            QByteArray(b"windows_generic_MSG"), ctypes.addressof(msg)
        ) == (False, 0)
    hk.shutdown()


def test_configured_hotkey_default_and_off(tmp_path) -> None:  # type: ignore[no-untyped-def]
    s = QSettings(str(tmp_path / "x.ini"), QSettings.Format.IniFormat)
    assert hotkey.configured_hotkey(None) == DEFAULT_HOTKEY
    assert hotkey.configured_hotkey(s) == DEFAULT_HOTKEY  # 没设过
    s.setValue(hotkey.SHORTCUT_PREF, "")
    assert hotkey.configured_hotkey(s) == ""  # 设成空 = 关
    s.setValue(hotkey.SHORTCUT_PREF, "Ctrl+Alt+F9")
    assert hotkey.configured_hotkey(s) == "Ctrl+Alt+F9"
