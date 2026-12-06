"""在用户的默认浏览器里打开网址（对外部程序的调用只放在 adapters）。

只"打开"，不驱动、不读取浏览器的任何数据（规格 08 第 13.2 节）。
"""

from __future__ import annotations

import os
import sys
import webbrowser
from pathlib import Path


def open_url(url: str) -> None:  # pragma: no cover - 真的会弹出浏览器，测试里一律替身
    """new=2：尽量在新标签页打开。"""
    webbrowser.open(url, new=2)


# Windows 的"下载"文件夹可被用户移到别处（如 D:\Downloads），以注册表里的已知文件夹为准
_DOWNLOADS_GUID = "{374DE290-123F-4565-9164-39C4925E467B}"
_SHELL_FOLDERS = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"


def downloads_dir() -> Path:
    """用户的下载文件夹：Windows 读已知文件夹设置，其他系统或读不到时用 `~/Downloads`。"""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _SHELL_FOLDERS) as key:
                raw, _ = winreg.QueryValueEx(key, _DOWNLOADS_GUID)
            if isinstance(raw, str) and raw.strip():
                return Path(os.path.expandvars(raw))
        except OSError:
            pass
    return Path.home() / "Downloads"
