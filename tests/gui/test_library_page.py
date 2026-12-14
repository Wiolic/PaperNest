"""文献页（规格 10c 第 5.2 节、第 7 节）：空库、有数据、出错三种状态；筛选、排序、列宽记忆、
详情弹出/固定/收起与分隔条记忆、↑↓ 切换、标签管理（plan → apply）、千篇滚动。

数据全部来自 tests/gui/sample_library.py 的虚构样例库，不触网。
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QRectF, QSettings, Qt
from PySide6.QtWidgets import QApplication

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.gui import library_data
from papernest.interfaces.gui.app import Launcher
from papernest.interfaces.gui.main_window import MainWindow
from papernest.interfaces.gui.pages import library as library_page
from papernest.interfaces.gui.pages.library import LibraryPage
from papernest.interfaces.gui.widgets.paper_list import COLUMNS
from papernest.services.tag_manage import TagResult
from tests.gui.sample_library import FEATURED, make_sample_library

TIMEOUT = 20000
FIRST = FEATURED[0][0]


def _open(qtbot, lib: Path, settings: QSettings) -> tuple[MainWindow, Launcher]:  # type: ignore[no-untyped-def]
    launcher = Launcher(
        lib, adapters="none", settings=settings, interactive=False, min_show_ms=0, on_screen=False
    )
    with qtbot.waitSignal(launcher.ready, timeout=TIMEOUT) as blocker:
        launcher.start()
    win = blocker.args[0]
    assert isinstance(win, MainWindow)
    qtbot.addWidget(win)
    win.resize(1240, 800)
    return win, launcher


def _page(win: MainWindow) -> LibraryPage:
    page = win.pages["library"]
    assert isinstance(page, LibraryPage)
    return page


def _wait_list(qtbot, page: LibraryPage) -> None:  # type: ignore[no-untyped-def]
    qtbot.waitUntil(lambda: page.result is not None and not page.loading, timeout=TIMEOUT)


@pytest.fixture
def sample_lib(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_sample_library(tmp_path_factory.mktemp("s") / "lib", 60)


@pytest.fixture
def opened(
    qtbot, sample_lib: Path, gui_settings: QSettings
) -> Iterator[tuple[MainWindow, LibraryPage]]:  # type: ignore[no-untyped-def]
    win, launcher = _open(qtbot, sample_lib, gui_settings)
    page = _page(win)
    _wait_list(qtbot, page)
    qtbot.waitUntil(lambda: bool(page.tag_list.tag_model.tags()), timeout=TIMEOUT)
    yield win, page
    win.close()
    launcher.shutdown()


# ---- 三种状态 ----


def test_skeleton_before_session(qtbot) -> None:  # type: ignore[no-untyped-def]
    page = LibraryPage()
    qtbot.addWidget(page)
    assert page.list_stack.currentWidget() is page.skeleton


def test_list_loaded(opened: tuple[MainWindow, LibraryPage]) -> None:
    win, page = opened
    assert page.result is not None
    assert page.model.rowCount() == 60
    assert page.list_stack.currentWidget() is page.table
    assert page.count_line.text() == "共 60 篇"
    assert win.sidebar.brand.subtitle().endswith("60 篇")
    # 默认按入库时间倒序：设计稿的第一篇最新
    assert page.model.row_data(0).citekey == FIRST  # type: ignore[union-attr]
    first = page.model.row_data(0)
    assert first is not None and first.note.startswith("N3C 的结论")
    # 标题经 flatten_scripts，期刊用 ISO 缩写
    jacs = page.model.row_data(page.model.row_of(FEATURED[4][0]))
    assert jacs is not None and jacs.journal == "JACS"


def test_empty_library(qtbot, tmp_path: Path, gui_settings: QSettings) -> None:  # type: ignore[no-untyped-def]
    lib = make_sample_library(tmp_path / "lib", 0)
    for f in (lib / "notes").iterdir():
        f.unlink()
    win, launcher = _open(qtbot, lib, gui_settings)
    page = _page(win)
    _wait_list(qtbot, page)
    assert page.list_stack.currentWidget() is page.empty
    assert page.empty.title == "库里还没有文献"
    win.close()
    launcher.shutdown()


def test_error_state(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    win, page = opened

    def boom(_ctx: object, _f: object) -> None:
        raise PaperNestError(ErrorCode.INTERNAL, "索引坏了")

    monkeypatch.setattr(library_page, "load_rows", boom)
    page.result = None
    page.reload_list()
    qtbot.waitUntil(lambda: page.error is not None, timeout=TIMEOUT)
    assert page.list_stack.currentWidget() is page.empty
    assert page.empty.title == "读取失败" and page.empty.danger
    assert win.message_bar.message() == "索引坏了"


def test_no_results(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    page.search.setText("zzzqqqxxx")
    page._apply_search()
    qtbot.waitUntil(lambda: page.empty.title == "没有符合条件的文献", timeout=TIMEOUT)
    assert page.list_stack.currentWidget() is page.empty


# ---- 标签筛选与侧栏 ----


def test_tag_click_filters_and_toggles(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    info = page.tag_list.tag_model.info("析氧")
    assert info is not None and info.count > 0
    page.tag_list.tag_clicked.emit("析氧")
    qtbot.waitUntil(
        lambda: page.result is not None and page.result.total == info.count, timeout=TIMEOUT
    )
    assert all("析氧" in r.tags for r in page.model.rows())
    assert page.count_line.text() == f"标签：析氧 · {info.count} / 60 篇"
    assert page.tag_list.active == "析氧"
    page.tag_list.tag_clicked.emit("析氧")  # 再点取消
    qtbot.waitUntil(lambda: page.result is not None and page.result.total == 60, timeout=TIMEOUT)
    assert page.tag_list.active is None


def test_tag_filter_box(opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    page.tag_filter.setText("膜")
    names = [t.name for t in page.tag_list.tag_model.shown()]
    assert names and all("膜" in n for n in names)
    page.tag_filter.setText("")
    assert len(page.tag_list.tag_model.shown()) == len(page.tag_list.tag_model.tags())


def test_tag_row_click_and_dots(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    view = page.tag_list
    rect = view.visualRect(view.tag_model.index(0, 0))
    name = view.tag_model.shown()[0].name
    with qtbot.waitSignal(view.tag_clicked, timeout=2000) as b:
        qtbot.mouseClick(
            view.viewport(), Qt.MouseButton.LeftButton, pos=rect.center() - QPoint(40, 0)
        )
    assert b.args == [name]
    dots = view.dots_rect(QRectF(rect))
    view.menu_requested.disconnect(page._tag_menu)  # 只验信号，不弹阻塞的菜单
    with qtbot.waitSignal(view.menu_requested, timeout=2000) as b2:
        qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=dots.center().toPoint())
    assert b2.args[0] == name


# ---- 筛选胶囊与搜索 ----


def test_filter_chips(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened

    def wait_total() -> int:
        qtbot.waitUntil(lambda: not page.loading, timeout=TIMEOUT)
        assert page.result is not None
        return page.result.total

    qtbot.mouseClick(page.chip_star, Qt.MouseButton.LeftButton)
    wait_total()
    assert page.chip_star.is_checked() and not page.chip_all.is_checked()
    assert page.model.rows() and all(r.rating >= 4 for r in page.model.rows())
    qtbot.mouseClick(page.chip_note, Qt.MouseButton.LeftButton)
    wait_total()
    assert all(r.rating >= 4 and r.note for r in page.model.rows())
    qtbot.mouseClick(page.chip_all, Qt.MouseButton.LeftButton)
    assert wait_total() == 60
    assert page.chip_all.is_checked() and not page.chip_star.is_checked()
    qtbot.mouseClick(page.chip_pdf, Qt.MouseButton.LeftButton)
    assert wait_total() < 60
    assert all(r.has_pdf for r in page.model.rows())
    qtbot.mouseClick(page.chip_pdf, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(page.chip_top, Qt.MouseButton.LeftButton)
    n_top = wait_total()
    assert 0 < n_top < 60
    qtbot.mouseClick(page.chip_top, Qt.MouseButton.LeftButton)
    wait_total()
    page.set_year(2, "近 3 年")
    wait_total()
    assert page.chip_year.text() == "近 3 年 ▾" and page.chip_year.is_checked()
    from datetime import date

    assert all(r.year is not None and r.year >= date.today().year - 2 for r in page.model.rows())
    page.set_year(None, "年份")
    assert wait_total() == 60


def test_search_text(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    page.search.setText("ruthenium")
    page._apply_search()
    qtbot.waitUntil(
        lambda: not page.loading and page.result is not None and page.result.total < 60,
        timeout=TIMEOUT,
    )
    assert any("ruthenium" in r.title.lower() for r in page.model.rows())
    assert page.count_line.text().endswith(" / 60 篇")


def test_search_research_note(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    page.search.setText("载量换算")
    page._apply_search()
    qtbot.waitUntil(
        lambda: not page.loading and page.result is not None and page.result.total < 60,
        timeout=TIMEOUT,
    )
    assert FEATURED[3][0] in [r.citekey for r in page.model.rows()]


def test_paste_doi_opens_detail(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    assert page.session is not None
    doi = page.session.ctx.index.get(FEATURED[2][0]).doi  # type: ignore[union-attr]
    page.search.setText(f"https://doi.org/{doi}")
    page._apply_search()
    qtbot.waitUntil(lambda: page.detail.data is not None, timeout=TIMEOUT)
    assert page.detail_open and page.detail.citekey == FEATURED[2][0]
    assert page.model.rowCount() == 1


# ---- 排序与列宽 ----


def test_header_click_sorts_and_persists(qtbot, opened, gui_settings: QSettings) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    year_col = [k for k, _ in COLUMNS].index("year")
    page.table.header_view.sectionClicked.emit(year_col)
    years = [r.year for r in page.model.rows() if r.year]
    assert years == sorted(years, reverse=True)
    page.table.header_view.sectionClicked.emit(year_col)  # 再点反向
    years = [r.year for r in page.model.rows() if r.year]
    assert years == sorted(years)
    assert gui_settings.value("library/sort_key") == "year"
    assert gui_settings.value("library/sort_desc") == "false"
    # 星级：未打星的不论正反都在最后
    page.table.header_view.sectionClicked.emit([k for k, _ in COLUMNS].index("rating"))
    ratings = [r.rating for r in page.model.rows()]
    assert ratings[0] == 5 and ratings[-1] == 0
    # 新开一个页面读回排序
    p2 = LibraryPage()
    qtbot.addWidget(p2)
    p2.set_settings(gui_settings)
    assert (p2.model.sort_key, p2.model.sort_desc) == ("rating", True)


def test_note_sort_from_header_menu(opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    assert page.session is not None
    page.session.ctx.state.research_meta_touch(FEATURED[7][0])
    page.reload_list()
    page.model.set_sort("note", True)
    page.model.set_rows(page.result.rows, {FEATURED[7][0]: "2099-01-01T00:00:00"})  # type: ignore[union-attr]
    assert page.model.row_data(0).citekey == FEATURED[7][0]  # type: ignore[union-attr]


def test_column_widths_persist(qtbot, opened, gui_settings: QSettings) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    hh = page.table.header_view
    hh.resizeSection(1, 150)
    assert gui_settings.value("library/col_widths").split(",")[0] == "150"
    # 文献列填满剩余宽度
    total = sum(hh.sectionSize(i) for i in range(len(COLUMNS)))
    assert abs(total - page.table.viewport().width()) <= 1 or hh.sectionSize(0) == 160
    p2 = LibraryPage()
    qtbot.addWidget(p2)
    p2.set_settings(gui_settings)
    assert p2.table.column_widths()[0] == 150


def test_header_hover_and_drag_state(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    hh = page.table.header_view
    x = hh.sectionViewportPosition(2) + 10
    qtbot.mouseMove(hh.viewport(), QPoint(x, 10))
    edge = hh.sectionViewportPosition(1) + hh.sectionSize(1)
    assert hh._edge_at(edge) == 1
    assert hh._edge_at(x) == -1


# ---- 详情 ----


def _open_first(qtbot, page: LibraryPage) -> None:  # type: ignore[no-untyped-def]
    page.table.activated_row.emit(0)
    qtbot.waitUntil(
        lambda: page.detail.data is not None and page.detail.citekey == FIRST, timeout=TIMEOUT
    )
    qtbot.waitUntil(lambda: page.slider.anim is None, timeout=TIMEOUT)


def test_detail_content(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    _open_first(qtbot, page)
    d = page.detail
    assert page.detail_open and d.isVisible()
    assert page.list_stack.currentWidget() is page.compact
    assert d.title.text().startswith("Tuning the coordination shell")
    assert d.meta.text().startswith("Joule 2025, ") and d.meta.text().endswith(FIRST)
    assert d.stars.rating() == 4
    assert d.key.isVisible() and "N3C" in d.key.view.toPlainText()
    assert "对照样品" in d.note.view.toPlainText() and not d.note.placeholder.isVisible()
    assert [c.value.text() for c in d.facts][1] == "配位调控；DFT"
    assert d.section_headings() == ["研究问题与核心结论", "质疑与局限"]
    from papernest.interfaces.gui.widgets.chips import TagChip

    assert sorted(w.name for w in d.tag_holder.findChildren(TagChip)) == sorted(["单原子", "CO2RR"])


def test_detail_empty_note_placeholder(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    page.open_paper(FEATURED[1][0])
    qtbot.waitUntil(
        lambda: (
            page.detail.citekey == FEATURED[1][0]
            and page.detail.data is not None
            and page.detail.data.citekey == FEATURED[1][0]
        ),
        timeout=TIMEOUT,
    )
    assert page.detail.note.placeholder.isVisibleTo(page.detail)
    assert page.detail.stars.rating() == 0


def test_detail_escape_and_close(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    _open_first(qtbot, page)
    page.detail.set_pinned(False)
    page._on_escape()
    qtbot.waitUntil(lambda: not page.detail_open, timeout=TIMEOUT)
    assert not page.detail.isVisible()
    assert page.list_stack.currentWidget() is page.table
    # 固定后 Esc 不收起，× 仍可收起
    page.detail.set_pinned(True)
    _open_first(qtbot, page)
    page._on_escape()
    QApplication.processEvents()
    assert page.detail_open
    qtbot.mouseClick(page.detail.close_btn, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not page.detail_open, timeout=TIMEOUT)


def test_detail_arrow_keys(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    _open_first(qtbot, page)
    second = page.model.row_data(1)
    assert second is not None
    page.step(1)
    qtbot.waitUntil(
        lambda: page.detail.data is not None and page.detail.data.citekey == second.citekey,
        timeout=TIMEOUT,
    )
    assert page.compact_list.currentIndex().row() == 1
    page.step(-1)
    qtbot.waitUntil(
        lambda: page.detail.data is not None and page.detail.data.citekey == FIRST, timeout=TIMEOUT
    )
    page.step(-1)  # 第一篇再往上不动
    assert page.compact_list.currentIndex().row() == 0


def test_pin_and_splitter_widths_remembered(qtbot, opened, gui_settings: QSettings) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    page.detail.set_pinned(False)
    _open_first(qtbot, page)
    total = sum(page.splitter.sizes())
    page.splitter.setSizes([total - 500, 500])
    page._save_detail_width()
    assert int(gui_settings.value("library/detail_w_popup")) == page.splitter.sizes()[1]
    popup_w = page.splitter.sizes()[1]
    page.detail._toggle_pin()  # 固定：换成"固定"那一份宽度（默认值）
    assert gui_settings.value("library/pinned") == "true"
    page.splitter.setSizes([total - 420, 420])
    page._save_detail_width()
    pinned_w = int(gui_settings.value("library/detail_w_pinned"))
    assert pinned_w == page.splitter.sizes()[1] and pinned_w != popup_w
    page.detail._toggle_pin()
    assert page.splitter.sizes()[1] == popup_w
    p2 = LibraryPage()
    qtbot.addWidget(p2)
    p2.set_settings(gui_settings)
    assert not p2.detail.is_pinned()


def test_wiki_link_locates_paper(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    page.tag_list.tag_clicked.emit("燃料电池")
    qtbot.waitUntil(lambda: not page.loading and page.flt.tag == "燃料电池", timeout=TIMEOUT)
    page.locate(FIRST)  # 不在当前筛选里：先清筛选
    qtbot.waitUntil(
        lambda: page.detail.data is not None and page.detail.data.citekey == FIRST, timeout=TIMEOUT
    )
    assert page.flt == library_data.ListFilter()


# ---- 标签管理 ----


def test_merge_tag_plan_apply(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    seen: list[str] = []

    def confirm(plan, **_kw):  # type: ignore[no-untyped-def]
        seen.append(plan.op)
        return True

    monkeypatch.setattr(page, "confirm_plan", confirm)
    n_src = page.tag_list.tag_model.info("双极膜").count  # type: ignore[union-attr]
    page.merge_tag("双极膜", "水电解")
    qtbot.waitUntil(
        lambda: (
            page.tag_list.tag_model.info("双极膜") is None
            or page.tag_list.tag_model.info("双极膜").count == 0
        ),
        timeout=TIMEOUT,
    )  # type: ignore[union-attr]
    assert seen == ["merge"] and n_src > 0
    assert page.session is not None
    text = (page.session.path / "notes" / f"{FEATURED[5][0]}.md").read_text(encoding="utf-8")
    assert "双极膜" not in text and "水电解" in text


def test_rename_cancelled_by_preview(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    monkeypatch.setattr(page, "ask_name", lambda *a, **k: "氧析出")
    asked: list[str] = []

    def confirm(plan, **_kw):  # type: ignore[no-untyped-def]
        asked.append(f"{plan.old}->{plan.new}:{plan.affected}")
        return False

    monkeypatch.setattr(page, "confirm_plan", confirm)
    page.rename_tag("析氧")
    qtbot.waitUntil(lambda: bool(asked), timeout=TIMEOUT)
    QApplication.processEvents()
    assert asked[0].startswith("析氧->氧析出:")
    assert page.tag_list.tag_model.info("析氧") is not None  # 取消预览：什么都没改


def test_rename_follows_active_filter(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    page.tag_list.tag_clicked.emit("计算")
    qtbot.waitUntil(lambda: not page.loading and page.flt.tag == "计算", timeout=TIMEOUT)
    monkeypatch.setattr(page, "ask_name", lambda *a, **k: "理论计算")
    monkeypatch.setattr(page, "confirm_plan", lambda plan, **kw: True)
    page.rename_tag("计算")
    qtbot.waitUntil(lambda: page.tag_list.tag_model.info("理论计算") is not None, timeout=TIMEOUT)
    assert page.flt.tag == "理论计算" and page.tag_list.active == "理论计算"


def test_delete_tag(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    ops: list[str] = []
    monkeypatch.setattr(page, "confirm_plan", lambda plan, **kw: ops.append(plan.op) or True)
    page.delete_tag("阴离子膜")
    qtbot.waitUntil(lambda: page.tag_list.tag_model.info("阴离子膜") is None, timeout=TIMEOUT)
    assert ops == ["delete"]


def test_rename_failure_offers_finish_via_merge(opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, page = opened
    calls: list[tuple[str, str | None]] = []
    monkeypatch.setattr(page, "ask_finish", lambda res, can: can)
    monkeypatch.setattr(page, "merge_tag", lambda src, dst=None: calls.append((src, dst)))
    res = TagResult(
        op="rename",
        old="析氧",
        new="氧析出",
        written=["a"],
        failed=[{"citekey": "b", "reason": "文件被占用"}],
        retry_hint="把「析氧」合并到「氧析出」",
    )
    page.show_tag_failure(res)
    assert calls == [("析氧", "氧析出")]
    calls.clear()
    page.show_tag_failure(res.model_copy(update={"op": "delete", "new": None}))
    assert calls == []


def test_tag_color(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui import theme

    _win, page = opened
    dot = theme.TAG_PALETTE[theme.TAG_PICKER[3]][2]
    page.set_tag_color("析氧", dot)
    qtbot.waitUntil(lambda: page.tag_list.tag_model.styler("析氧").dot == dot, timeout=TIMEOUT)
    assert page.model.tag_styler()("析氧").dot == dot
    assert page.session is not None and page.session.ctx.state.tag_colors()["析氧"] == dot


def test_tag_menu_actions(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.dialogs.tags import TagMenu

    _win, page = opened
    m = TagMenu("析氧", 9, "#E8A088")
    qtbot.addWidget(m)
    texts = [a.text() for a in m.actions() if a.text()]
    assert texts[1:] == ["改名…", "合并到另一个标签…", "只看这个标签", "删除标签…（先预览）"]
    assert len(m.swatches.colors) == 7
    with qtbot.waitSignal(m.color, timeout=1000) as b:
        m.swatches.picked.emit(m.swatches.colors[2])
    assert b.args == ["析氧", m.swatches.colors[2]]


# ---- 千篇样例库：滚动流畅 ----


@pytest.fixture(scope="module")
def big_lib(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    root = tmp_path_factory.mktemp("big")
    yield make_sample_library(root / "lib", 1000)
    shutil.rmtree(root, ignore_errors=True)


def test_thousand_papers_scroll_smoothly(qtbot, big_lib: Path, gui_settings: QSettings) -> None:  # type: ignore[no-untyped-def]
    win, launcher = _open(qtbot, big_lib, gui_settings)
    page = _page(win)
    _wait_list(qtbot, page)
    assert page.model.rowCount() == 1000

    def frames(view) -> float:  # type: ignore[no-untyped-def]
        bar = view.verticalScrollBar()
        steps = 40
        t0 = time.perf_counter()
        for i in range(steps):
            bar.setValue(bar.maximum() * (i + 1) // steps)
            view.viewport().repaint()
        return (time.perf_counter() - t0) / steps * 1000

    full_ms = frames(page.table)
    page.table.verticalScrollBar().setValue(0)
    page.open_paper(page.model.row_data(0).citekey)  # type: ignore[union-attr]
    qtbot.waitUntil(
        lambda: page.slider.anim is None and page.detail.data is not None, timeout=TIMEOUT
    )
    compact_ms = frames(page.compact_list)
    # 一帧 16ms；留出测试机余量，平均每次滚动重绘不超过 30ms
    assert full_ms < 30, f"全宽列表每帧 {full_ms:.1f}ms"
    assert compact_ms < 30, f"紧凑列表每帧 {compact_ms:.1f}ms"
    # 排序与筛选在内存里，千篇也很快
    t0 = time.perf_counter()
    page.model.click_sort("title")
    assert (time.perf_counter() - t0) < 0.2
    win.close()
    launcher.shutdown()
