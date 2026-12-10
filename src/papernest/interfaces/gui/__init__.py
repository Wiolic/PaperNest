"""PySide6 桌面界面（阶段 10c）。`papernest-gui` 调 main()，`papernest gui` 调 launch()。"""

from __future__ import annotations

import sys
from pathlib import Path


def launch(library: Path | None = None) -> int:
    """建 QApplication → 启动画面 → 打开库 → 主窗口。缺 PySide6 时给出安装提示。"""
    try:
        from papernest.interfaces.gui.app import run
    except ImportError as e:
        if "PySide6" not in str(e):
            raise
        print("桌面界面需要 PySide6：请运行 `uv sync --extra gui`。", file=sys.stderr)
        return 2
    return run(library)


def main() -> int:
    """`papernest-gui [库路径]`：第一个参数可指定库；缺省按 papernest.toml 发现规则。"""
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    return launch(Path(args[0]) if args else None)
