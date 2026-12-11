"""开发者脚本：用虚构样例库打开界面并截图到 docs/screens/10c-seg2-*.png。

    uv run --no-sync python tools/gui_screens.py [--out docs/screens]

只用 tests/gui/sample_library.py 生成的虚构数据，不碰真实库。界面状态写到临时目录。
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, QSettings, Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from papernest.interfaces.gui.app import Launcher, prepare_app  # noqa: E402
from papernest.interfaces.gui.main_window import MainWindow  # noqa: E402
from papernest.interfaces.gui.pages.library import LibraryPage  # noqa: E402
from tests.gui.sample_library import make_sample_library  # noqa: E402


def wait(ms: int) -> None:
    app = QApplication.instance()
    assert app is not None
    t = QTimer()
    t.setSingleShot(True)
    done = [False]
    t.timeout.connect(lambda: done.__setitem__(0, True))
    t.start(ms)
    while not done[0]:
        app.processEvents()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "screens")
    ap.add_argument("-n", type=int, default=412)
    args = ap.parse_args()
    prepare_app([])
    tmp = Path(tempfile.mkdtemp(prefix="papernest-screens-"))
    lib = make_sample_library(tmp / "示例库", args.n)
    settings = QSettings(str(tmp / "gui.ini"), QSettings.Format.IniFormat)
    launcher = Launcher(
        lib, adapters="none", settings=settings, interactive=False, min_show_ms=0, on_screen=False
    )
    got: list[MainWindow] = []
    launcher.ready.connect(lambda w: got.append(w))
    launcher.start()
    while not got:
        wait(50)
    win = got[0]
    win.resize(1240, 800)
    page = win.pages["library"]
    assert isinstance(page, LibraryPage)
    while page.result is None:
        wait(50)
    wait(400)
    args.out.mkdir(parents=True, exist_ok=True)

    # 1 全宽列表，悬停第 3 行与"年份"列头
    page.table.hover_row = 2
    page.table.header_view.hover = 2
    page.table.viewport().update()
    page.table.header_view.viewport().update()
    wait(100)
    win.grab().save(str(args.out / "10c-seg2-list.png"))
    page.table.hover_row = -1
    page.table.header_view.hover = -1

    # 2 按标签筛选
    page.set_tag("析氧")
    wait(600)
    win.grab().save(str(args.out / "10c-seg2-tag.png"))
    page.set_tag(None)
    wait(600)

    # 3 详情（固定）
    page.detail.set_pinned(True)
    page.open_paper(page.model.rows()[0].citekey)
    wait(800)
    win.grab().save(str(args.out / "10c-seg2-detail.png"))

    # 4 标签"⋯"菜单
    tl = page.tag_list
    idx = tl.tag_model.index(1, 0)
    tl.hover_row = 1
    tl.viewport().update()
    name = tl.tag_model.shown()[1].name
    from papernest.interfaces.gui.dialogs.tags import TagMenu

    menu = TagMenu(name, tl.tag_model.shown()[1].count, tl.tag_model.styler(name).dot, win)
    rect = tl.visualRect(idx)
    pos = tl.viewport().mapTo(win, QPoint(rect.right() - 24, rect.bottom() + 2))
    menu.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    menu.popup(win.mapToGlobal(pos))
    wait(300)
    shot = win.grab()
    from PySide6.QtGui import QPainter

    p = QPainter(shot)
    p.drawPixmap(pos, menu.grab())
    p.end()
    shot.save(str(args.out / "10c-seg2-tagmenu.png"))
    menu.close()

    win.close()
    launcher.shutdown()
    print("截图已存到", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
