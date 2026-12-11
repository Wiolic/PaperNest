"""生成使用说明的配图（src/papernest/interfaces/gui/assets/help/img/*.png）。

只用 tests/gui/sample_library 的虚构样例库，离屏渲染，不碰真实库、不触网。
界面改了以后重跑一次：

    uv run --no-sync python scripts/make_help_shots.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "src/papernest/interfaces/gui/assets/help/img"
SCALE = 2.0  # 按 2 倍像素渲染，高分屏上也清楚
W, H = 1280, 800


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="pn-shots-"))
    os.environ["PAPERNEST_CONFIG_DIR"] = str(tmp / "cfg")  # 不写真实 %APPDATA%
    os.environ.pop("PAPERNEST_LIBRARY", None)

    from PySide6.QtCore import QPoint, QRect, QRectF, QSettings, Qt
    from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
    from PySide6.QtWidgets import QWidget

    from papernest.interfaces.gui import theme
    from papernest.interfaces.gui.app import Launcher, prepare_app
    from papernest.interfaces.gui.main_window import MainWindow
    from papernest.interfaces.gui.pages.inbox import InboxPage
    from papernest.interfaces.gui.pages.library import LibraryPage
    from papernest.interfaces.gui.widgets.text import draw_centered_text
    from tests.gui.sample_library import add_inbox_sample, make_sample_library

    app = prepare_app([])

    def wait(cond: Callable[[], bool], timeout: float = 30) -> None:
        end = time.monotonic() + timeout
        while not cond():
            app.processEvents()
            if time.monotonic() > end:
                raise TimeoutError
            time.sleep(0.01)

    def settle(sec: float = 0.4) -> None:
        end = time.monotonic() + sec
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)

    lib = make_sample_library(tmp / "lib", 30)
    add_inbox_sample(lib)
    settings = QSettings(str(tmp / "gui.ini"), QSettings.Format.IniFormat)
    settings.setValue("help/seen", True)
    launcher = Launcher(
        lib, adapters="none", settings=settings, interactive=False, min_show_ms=0, on_screen=False
    )
    got: list[MainWindow] = []
    launcher.ready.connect(got.append)
    launcher.start()
    wait(lambda: bool(got))
    win = got[0]
    win.resize(W, H)
    settle()

    def grab(w: QWidget, rect: QRect | None = None) -> QPixmap:
        r = rect or w.rect()
        pm = QPixmap(round(r.width() * SCALE), round(r.height() * SCALE))
        pm.setDevicePixelRatio(SCALE)
        pm.fill(QColor(theme.WINDOW_BG))
        w.render(pm, QPoint(0, 0), r)
        return pm

    def box(w: QWidget) -> QRectF:
        """部件在主窗口里的位置。"""
        p = w.mapTo(win, QPoint(0, 0))
        return QRectF(p.x(), p.y(), w.width(), w.height())

    def callouts(pm: QPixmap, marks: list[tuple[int, QRectF]]) -> QPixmap:
        """在区域外框画虚线框，左上角放编号圆点（正文按编号讲）。"""
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for n, r in marks:
            pen = QPen(QColor(theme.ACCENT), 2, Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(2, 2, -2, -2), 8, 8)
            # 圆点骑在框的左上角外沿，不压住内容
            c = QRectF(max(2.0, r.left() - 13), max(2.0, r.top() - 13), 26, 26)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.ACCENT))
            p.drawEllipse(c)
            draw_centered_text(
                p, c, str(n), theme.font(13, weight=QFont.Weight.Bold, kind="latin"), "#FFFFFF"
            )
        p.end()
        return pm

    def save(pm: QPixmap, name: str) -> None:
        OUT.mkdir(parents=True, exist_ok=True)
        pm.save(str(OUT / f"{name}.png"), "PNG")
        print("写入", name)

    # ---- 文献页：总览（四块编号）与详情 ----
    library = win.pages["library"]
    assert isinstance(library, LibraryPage)
    win.show_page("library")
    wait(lambda: library.result is not None and not library.loading)
    settle()
    sb = win.sidebar
    save(
        callouts(
            grab(win),
            [
                (1, box(sb.nav["library"]).united(box(sb.nav["settings"]))),
                (2, box(sb.categories)),
                (3, box(library.search).united(box(library.table))),
                (4, box(sb.job_card).united(box(sb.help_link))),
            ],
        ),
        "overview",
    )
    library.table.activated_row.emit(0)
    wait(lambda: library.detail.data is not None)
    settle(0.8)
    # 详情是盖在列表上面的抽屉：列表框只画到详情左边，两框不重叠
    detail = box(library.detail)
    table = box(library.table)
    table.setRight(detail.left() - 8)
    save(callouts(grab(win), [(1, table), (2, detail.adjusted(4, 0, 0, 0))]), "library")

    # ---- 收件页：添加条、一条新入库、多选 ----
    inbox = win.pages["inbox"]
    assert isinstance(inbox, InboxPage)
    win.show_page("inbox")
    wait(lambda: inbox.snapshot is not None and not inbox.loading)
    settle()
    save(grab(win, box(inbox.add_bar).adjusted(-12, -12, 12, 12).toRect()), "addbar")
    inbox.set_category("new")
    wait(lambda: inbox.list.model().rowCount() > 0 and not inbox.loading)
    first = inbox.rows()[0]
    inbox.select(first.ident)
    wait(lambda: inbox.current == first.ident and not inbox.busy)
    wait(lambda: inbox.detail_stack.currentWidget() is not inbox.placeholder)
    settle(0.8)
    save(
        callouts(
            grab(win),
            [
                (1, box(inbox.add_bar)),
                (2, box(sb.categories)),
                (3, box(inbox.list)),
                (4, box(inbox.detail_stack)),
            ],
        ),
        "inbox",
    )
    inbox.set_category("all")
    wait(lambda: not inbox.loading)
    settle()
    inbox.list.selectAll()
    wait(lambda: inbox.detail_stack.currentWidget() is inbox.batch_panel)
    settle(0.6)
    save(grab(win), "inbox_batch")
    inbox.clear_batch()

    # ---- 写作页、设置页 ----
    win.show_page("writing")
    settle(1.5)
    save(grab(win), "writing")
    win.show_page("settings")
    settle(1.0)
    save(grab(win), "settings")
    settings_page = win.pages["settings"]
    settings_page.request_section("key")  # type: ignore[attr-defined]
    settle(1.0)
    save(grab(win), "settings_key")

    # ---- 侧栏底部：任务卡 + 使用说明 ----
    bottom = box(sb.job_card).united(box(sb.credit)).adjusted(-8, -8, 8, 8)
    save(grab(win, bottom.toRect()), "sidebar_bottom")

    win.close()
    launcher.shutdown()


if __name__ == "__main__":
    main()
