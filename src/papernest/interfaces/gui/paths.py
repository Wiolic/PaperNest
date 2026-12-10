"""资源与用户目录的路径约定（阶段 11 的 PyInstaller 打包按这里找文件）。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_PKG_DIR = Path(__file__).resolve().parent


def assets_dir() -> Path:
    # PyInstaller 单文件运行时资源解到 sys._MEIPASS；打包配置须把 assets 放到同样的相对路径
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / "papernest" / "interfaces" / "gui" / "assets"
    return _PKG_DIR / "assets"


def asset_path(*parts: str) -> Path:
    return assets_dir().joinpath(*parts)


def config_dir() -> Path:
    """界面状态（gui.ini）所在目录：%APPDATA%\\PaperNest；不在库里存界面状态。"""
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / "PaperNest"


def log_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "state")
    return Path(base) / "PaperNest" / "logs"
