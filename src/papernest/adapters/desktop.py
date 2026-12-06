"""在用户的默认浏览器里打开网址（对外部程序的调用只放在 adapters）。

只"打开"，不驱动、不读取浏览器的任何数据（规格 08 第 13.2 节）。
"""

from __future__ import annotations

import webbrowser


def open_url(url: str) -> None:  # pragma: no cover - 真的会弹出浏览器，测试里一律替身
    """new=2：尽量在新标签页打开。"""
    webbrowser.open(url, new=2)
