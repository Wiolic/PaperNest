"""全局快捷键（规格 10g 第 6.1 节）：Windows `RegisterHotKey` + 原生事件过滤器收 `WM_HOTKEY`。

键位串（如 `Ctrl+Alt+Shift+C`）的解析与规范化是纯函数；真正调系统接口的只有 `Win32Backend`，
测试里换成替身，不真的向系统注册。非 Windows 不注册（状态记为 `unsupported`）。

快捷键存在用户级界面设置 `gui.ini` 的 `selcite/hotkey`（属于这台机器上的用户，不进库配置）。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, QSettings, Signal

DEFAULT_HOTKEY = "Ctrl+Alt+Shift+C"
SHORTCUT_PREF = "selcite/hotkey"

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

_MODIFIERS = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "meta": MOD_WIN,
}
# 规范化输出时修饰键的固定顺序
_MOD_ORDER = (("Ctrl", MOD_CONTROL), ("Alt", MOD_ALT), ("Shift", MOD_SHIFT), ("Win", MOD_WIN))
_NAMED_KEYS = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "ins": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
}
_KEY_NAMES = {v: k.capitalize() for k, v in reversed(list(_NAMED_KEYS.items()))}


@dataclass(frozen=True)
class HotkeySpec:
    """修饰键位掩码 + 虚拟键码。"""

    mods: int
    vk: int

    def text(self) -> str:
        return format_hotkey(self)


def parse_hotkey(text: str) -> HotkeySpec:
    """`Ctrl+Alt+Shift+C` → 修饰键与 VK。大小写与空白不敏感；至少一个修饰键、恰好一个主键。

    主键支持 A–Z、0–9、F1–F24 与常见命名键（Space、Enter、Tab、Esc、方向键…）。
    不合规矩的抛 `ValueError`（消息是给用户看的中文）。
    """
    parts = [p.strip() for p in text.replace("＋", "+").split("+")]
    if not text.strip() or any(not p for p in parts):
        raise ValueError("快捷键写法不对，例如 Ctrl+Alt+Shift+C")
    mods = 0
    vk: int | None = None
    for p in parts:
        low = p.lower()
        if low in _MODIFIERS:
            bit = _MODIFIERS[low]
            if mods & bit:
                raise ValueError(f"修饰键重复：{p}")
            mods |= bit
            continue
        if vk is not None:
            raise ValueError("只能有一个主键")
        vk = _key_code(low)
    if vk is None:
        raise ValueError("缺少主键，例如 Ctrl+Alt+Shift+C")
    if not mods:
        raise ValueError("至少要有一个修饰键（Ctrl、Alt、Shift、Win）")
    return HotkeySpec(mods, vk)


def _key_code(low: str) -> int:
    if len(low) == 1 and "a" <= low <= "z":
        return ord(low.upper())
    if len(low) == 1 and "0" <= low <= "9":
        return ord(low)
    if low.startswith("f") and low[1:].isdigit() and 1 <= int(low[1:]) <= 24:
        return 0x6F + int(low[1:])
    if low in _NAMED_KEYS:
        return _NAMED_KEYS[low]
    raise ValueError(f"不认识的按键：{low}")


def hotkey_from_qt(key: int, mods: int) -> str | None:
    """录入框用：Qt 的键码 + 修饰键位（Ctrl=0x04000000、Shift=0x02000000、Alt=0x08000000、
    Meta=0x10000000）→ 规范键位串；只按了修饰键或不支持的主键返回 None。"""
    names = []
    if mods & 0x04000000:
        names.append("Ctrl")
    if mods & 0x08000000:
        names.append("Alt")
    if mods & 0x02000000:
        names.append("Shift")
    if mods & 0x10000000:
        names.append("Win")
    if 0x41 <= key <= 0x5A or 0x30 <= key <= 0x39:  # Qt::Key_A.. 与 ASCII 大写字母、数字同码
        main = chr(key)
    elif 0x01000030 <= key <= 0x01000047:  # Key_F1 .. Key_F24
        main = f"F{key - 0x01000030 + 1}"
    else:
        named = {
            0x20: "Space",
            0x01000000: "Esc",
            0x01000001: "Tab",
            0x01000004: "Enter",
            0x01000005: "Enter",
            0x01000006: "Insert",
            0x01000007: "Delete",
            0x01000010: "Home",
            0x01000011: "End",
            0x01000012: "Left",
            0x01000013: "Up",
            0x01000014: "Right",
            0x01000015: "Down",
            0x01000016: "PageUp",
            0x01000017: "PageDown",
        }
        if key not in named:
            return None
        main = named[key]
    if not names:
        return None
    return "+".join([*names, main])


def format_hotkey(spec: HotkeySpec) -> str:
    """规范写法：修饰键固定顺序（Ctrl、Alt、Shift、Win）+ 主键。"""
    names = [n for n, bit in _MOD_ORDER if spec.mods & bit]
    vk = spec.vk
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        key = chr(vk)
    elif 0x70 <= vk <= 0x87:
        key = f"F{vk - 0x6F}"
    else:
        key = _KEY_NAMES.get(vk, f"VK{vk:#x}")
    return "+".join([*names, key])


def normalize_hotkey(text: str) -> str:
    """能解析就返回规范写法，空串原样返回空串；不能解析抛 `ValueError`。"""
    return format_hotkey(parse_hotkey(text)) if text.strip() else ""


HotkeyState = Literal["off", "ok", "failed", "invalid", "unsupported"]


@dataclass(frozen=True)
class HotkeyStatus:
    state: HotkeyState
    text: str = ""  # 规范写法（state 为 ok / failed）
    message: str = ""  # state 为 failed / invalid / unsupported 时给用户看的红字


class HotkeyBackend(Protocol):
    def register(self, hotkey_id: int, mods: int, vk: int) -> bool: ...

    def unregister(self, hotkey_id: int) -> None: ...


class Win32Backend:
    """`RegisterHotKey(NULL, …)`：WM_HOTKEY 投到调用线程（主线程）的消息队列，由事件过滤器收。"""

    def register(self, hotkey_id: int, mods: int, vk: int) -> bool:
        import ctypes

        return bool(ctypes.windll.user32.RegisterHotKey(None, hotkey_id, mods | MOD_NOREPEAT, vk))  # type: ignore[attr-defined]

    def unregister(self, hotkey_id: int) -> None:
        import ctypes

        ctypes.windll.user32.UnregisterHotKey(None, hotkey_id)  # type: ignore[attr-defined]


class _NullBackend:
    def register(self, hotkey_id: int, mods: int, vk: int) -> bool:
        return False

    def unregister(self, hotkey_id: int) -> None:
        return None


def default_backend() -> HotkeyBackend:
    """测试里 monkeypatch 它，免得真的向系统注册。"""
    return Win32Backend() if sys.platform == "win32" else _NullBackend()


class _Filter(QAbstractNativeEventFilter):
    def __init__(self, owner: GlobalHotkey) -> None:
        super().__init__()
        self._owner = owner

    def nativeEventFilter(self, eventType: Any, message: Any) -> tuple[bool, int]:  # noqa: N802
        if sys.platform == "win32" and bytes(eventType) == b"windows_generic_MSG":
            from ctypes import wintypes

            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and msg.wParam == self._owner.hotkey_id:
                self._owner.fire()
                return True, 0
        return False, 0


class GlobalHotkey(QObject):
    """进程里唯一的全局快捷键：`set_key` 改键位（注销旧的、注册新的），按下发 `triggered`。"""

    triggered = Signal()

    def __init__(self, backend: HotkeyBackend | None = None, hotkey_id: int = 0x5047) -> None:
        super().__init__()
        self.backend = backend if backend is not None else default_backend()
        self.hotkey_id = hotkey_id
        self.status = HotkeyStatus("off")
        self._registered = False
        self._filter: _Filter | None = None

    def fire(self) -> None:
        self.triggered.emit()

    def _install_filter(self) -> None:
        app = QCoreApplication.instance()
        if self._filter is None and app is not None:
            self._filter = _Filter(self)
            app.installNativeEventFilter(self._filter)

    def set_key(self, text: str) -> HotkeyStatus:
        """空 = 关。同一键位且已注册成功时不重复注册。"""
        text = text.strip()
        if not text:
            self.unregister()
            self.status = HotkeyStatus("off")
            return self.status
        try:
            spec = parse_hotkey(text)
        except ValueError as e:
            self.unregister()
            self.status = HotkeyStatus("invalid", message=str(e))
            return self.status
        norm = format_hotkey(spec)
        if self._registered and self.status.state == "ok" and self.status.text == norm:
            return self.status
        self.unregister()
        if sys.platform != "win32" and isinstance(self.backend, _NullBackend):
            self.status = HotkeyStatus("unsupported", norm, "这个系统不支持全局快捷键")
            return self.status
        self._install_filter()
        if self.backend.register(self.hotkey_id, spec.mods, spec.vk):
            self._registered = True
            self.status = HotkeyStatus("ok", norm)
        else:
            self.status = HotkeyStatus("failed", norm, "这个快捷键被占用了")
        return self.status

    def unregister(self) -> None:
        if self._registered:
            self.backend.unregister(self.hotkey_id)
            self._registered = False

    def shutdown(self) -> None:
        self.unregister()
        app = QCoreApplication.instance()
        if self._filter is not None and app is not None:
            app.removeNativeEventFilter(self._filter)
        self._filter = None


_shared: GlobalHotkey | None = None


def shared() -> GlobalHotkey:
    """进程级单例：换库会重建主窗口，快捷键不能跟着窗口注册、注销。"""
    global _shared
    if _shared is None:
        _shared = GlobalHotkey()
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(_shared.shutdown)
    return _shared


def reset_shared() -> None:
    """测试用：丢掉单例（先注销）。"""
    global _shared
    if _shared is not None:
        _shared.shutdown()
        _shared = None


def configured_hotkey(settings: QSettings | None) -> str:
    """用户设置里的键位；从没设过用默认，设成空串表示关。"""
    if settings is None or not settings.contains(SHORTCUT_PREF):
        return DEFAULT_HOTKEY
    return str(settings.value(SHORTCUT_PREF, "") or "")


def save_shortcut(settings: QSettings, text: str) -> None:
    settings.setValue(SHORTCUT_PREF, text)
