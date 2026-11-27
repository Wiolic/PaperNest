"""用系统默认程序打开文件（对外部程序的调用只放在 adapters）。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def open_path(path: Path) -> None:
    """Windows 用 os.startfile，macOS 用 open，其余用 xdg-open；不等待程序退出。"""
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined,unused-ignore]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])
