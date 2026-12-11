"""开发者脚本：用虚构样例库打开界面并截图到 docs/screens/10c-seg{2,3,4}-*.png。

    uv run --no-sync python tools/gui_screens.py [--out docs/screens] [--seg 2|3|4]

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
from PySide6.QtGui import QPainter, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from papernest.interfaces.gui.app import Launcher, prepare_app  # noqa: E402
from papernest.interfaces.gui.main_window import MainWindow  # noqa: E402
from papernest.interfaces.gui.pages.library import LibraryPage  # noqa: E402
from tests.gui.sample_library import add_inbox_sample, make_sample_library  # noqa: E402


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
    ap.add_argument("--seg", type=int, default=2, choices=(2, 3, 4))
    args = ap.parse_args()
    prepare_app([])
    tmp = Path(tempfile.mkdtemp(prefix="papernest-screens-"))
    lib = make_sample_library(tmp / "示例库", args.n)
    if args.seg == 4:
        add_inbox_sample(lib)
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
    if args.seg == 4:
        seg4(win, args.out)
        win.close()
        launcher.shutdown()
        print("截图已存到", args.out)
        return 0
    if args.seg == 3:
        seg3(win, page, args.out)
        win.close()
        launcher.shutdown()
        print("截图已存到", args.out)
        return 0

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
    p = QPainter(shot)
    p.drawPixmap(pos, menu.grab())
    p.end()
    shot.save(str(args.out / "10c-seg2-tagmenu.png"))
    menu.close()

    win.close()
    launcher.shutdown()
    print("截图已存到", args.out)
    return 0


def _overlay(win: MainWindow, popup: QWidget, global_pos: QPoint) -> QPixmap:
    """不上屏的弹窗单独抓图，再贴到窗口截图上。"""
    shot = win.grab()
    p = QPainter(shot)
    p.drawPixmap(win.mapFromGlobal(global_pos), popup.grab())
    p.end()
    return shot


def seg3(win: MainWindow, page: LibraryPage, out: Path) -> None:
    """第 3 段：标签候选弹窗、研究笔记编辑、"更多"菜单、保存后（打星 + 降级警告）。"""
    page.detail.set_pinned(True)
    ck = page.model.rows()[0].citekey
    page.open_paper(ck)
    wait(900)

    # 1 "+ 标签"候选弹窗，输入"配位"
    page.open_tag_picker()
    picker = page.picker
    assert picker is not None
    picker.edit.setText("配位")
    wait(200)
    _overlay(win, picker, picker.pos()).save(str(out / "10c-seg3-picker.png"))
    picker.edit.clear()
    wait(100)
    _overlay(win, picker, picker.pos()).save(str(out / "10c-seg3-picker-common.png"))
    picker.close()
    wait(200)

    # 2 研究笔记编辑中
    note = page.detail.note
    note.start_edit()
    note.editor.setPlainText(
        note.text() + "\n\n## 待核实\n对照样品的 Ni 载量要去 SI 表 S2 查原始数据。"
    )
    wait(200)
    win.grab().save(str(out / "10c-seg3-note-edit.png"))

    # 3 保存（## 降级出警告）+ 打 5 星
    note.request_save()
    page.detail.stars.click_star(5)
    while not page.edits_idle():
        wait(50)
    wait(900)
    win.grab().save(str(out / "10c-seg3-saved.png"))

    # 4 "更多"菜单
    menu = page.build_more_menu(ck)
    pos = page.more_menu_pos(menu)
    menu.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    menu.popup(pos)
    wait(300)
    _overlay(win, menu, pos).save(str(out / "10c-seg3-more.png"))
    menu.close()


def seg4(win: MainWindow, out: Path) -> None:
    """收件页：新入库（全部）、疑似重复、元数据缺失、查新、待下载、入库失败、空状态。"""
    from papernest.interfaces.gui.pages.inbox import InboxPage

    win.show_page("inbox")
    page = win.pages["inbox"]
    assert isinstance(page, InboxPage)
    while page.snapshot is None or page.loading:
        wait(50)

    def shot(ident_kind: str, name: str, index: int = 0) -> None:
        assert page.snapshot is not None
        rows = [r for r in page.rows() if r.kind == ident_kind]
        page.select(rows[index].ident)
        for _ in range(100):
            wait(30)
            if (
                page.current == rows[index].ident
                and page.detail_stack.currentWidget() is not page.placeholder
            ):
                break
        wait(300)
        win.grab().save(str(out / f"10c-seg4-{name}.png"))

    shot("new", "new")
    review = [r for r in page.rows() if r.kind == "review"]
    dup = next(i for i, r in enumerate(review) if r.sub_kind == "疑似重复")
    meta = next(i for i, r in enumerate(review) if r.sub_kind == "元数据缺失")
    page.set_category("review")
    wait(200)
    shot("review", "review-dup", dup)
    shot("review", "review-meta", meta)
    page.set_category("all")
    wait(200)
    shot("hit", "hit")
    shot("want", "want", 1)
    shot("error", "error")
    page.set_category("want")
    wait(100)
    page.categories.hover = 3
    page.categories.update()
    wait(100)
    win.grab().save(str(out / "10c-seg4-category.png"))


if __name__ == "__main__":
    raise SystemExit(main())
