"""收件页（规格 10c 第 5.3 节、第 7 节）：空库、有数据、出错三种状态；分类与计数；
"通过"跳同类下一条；审核提交；查新加入待下载/忽略；入库失败移到回收区；
拖入 PDF 与粘贴 DOI 走 plan 再执行；协助下载的确认与实时状态。

数据全部来自 tests/gui/sample_library.py 的虚构样例库，不触网（adapters="none"）。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QSettings

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import JobRecord
from papernest.interfaces.gui import inbox_data
from papernest.interfaces.gui.main_window import MainWindow
from papernest.interfaces.gui.pages import inbox as inbox_page
from papernest.interfaces.gui.pages.inbox import InboxPage, split_paste
from tests.gui.sample_library import (
    ERROR_FILE,
    FEATURED,
    add_inbox_sample,
    make_sample_library,
)
from tests.gui.test_library_page import TIMEOUT, _open


def _page(win: MainWindow) -> InboxPage:
    page = win.pages["inbox"]
    assert isinstance(page, InboxPage)
    return page


def _wait(qtbot, page: InboxPage) -> None:  # type: ignore[no-untyped-def]
    qtbot.waitUntil(lambda: page.snapshot is not None and not page.loading, timeout=TIMEOUT)


def _wait_detail(qtbot, page: InboxPage, ident: tuple[str, str]) -> None:  # type: ignore[no-untyped-def]
    qtbot.waitUntil(lambda: page.current == ident and not page.busy, timeout=TIMEOUT)
    qtbot.waitUntil(
        lambda: page.detail_stack.currentWidget() is not page.placeholder, timeout=TIMEOUT
    )


@pytest.fixture
def inbox_lib(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, str]]:
    lib = make_sample_library(tmp_path_factory.mktemp("s") / "lib", 30)
    keys = add_inbox_sample(lib)
    return lib, keys


@pytest.fixture
def opened(
    qtbot, inbox_lib: tuple[Path, dict[str, str]], gui_settings: QSettings
) -> Iterator[tuple[MainWindow, InboxPage, dict[str, str], list[str]]]:  # type: ignore[no-untyped-def]
    lib, keys = inbox_lib
    win, launcher = _open(qtbot, lib, gui_settings)
    win.show_page("inbox")
    page = _page(win)
    _wait(qtbot, page)
    notices: list[str] = []
    page.notify = notices.append  # type: ignore[method-assign]
    yield win, page, keys, notices
    win.close()
    launcher.shutdown()


def _confirm_all(page: InboxPage, seen: list[tuple[str, list[str]]]) -> None:
    def confirm(title: str, summary: str, items: list[str], **_kw: Any) -> bool:
        seen.append((title, list(items)))
        return True

    page.confirm_plan = confirm  # type: ignore[method-assign]


# ---- 纯函数 ----


def test_split_paste() -> None:
    dois, urls = split_paste(
        "10.1000/abc.1 https://doi.org/10.1000/ABC.2\nhttps://example.org/post  垃圾"
    )
    assert [d.lower() for d in dois] == ["10.1000/abc.1", "10.1000/abc.2"]
    assert urls == ["https://example.org/post"]


def test_relative_time() -> None:
    from datetime import datetime, timedelta

    now = datetime(2026, 3, 10, 12, 0, 0)
    assert inbox_data.relative_time((now - timedelta(seconds=20)).isoformat(), now) == "刚刚"
    assert inbox_data.relative_time((now - timedelta(minutes=12)).isoformat(), now) == "12 分钟前"
    assert "昨天" in inbox_data.relative_time((now - timedelta(days=1)).isoformat(), now)


# ---- 三种状态 ----


def test_skeleton_before_session(qtbot) -> None:  # type: ignore[no-untyped-def]
    page = InboxPage()
    qtbot.addWidget(page)
    assert page.list_stack.currentWidget() is page.skeleton


def test_empty_library(qtbot, tmp_path: Path, gui_settings: QSettings) -> None:  # type: ignore[no-untyped-def]
    lib = make_sample_library(tmp_path / "lib", 5)
    win, launcher = _open(qtbot, lib, gui_settings)
    try:
        win.show_page("inbox")
        page = _page(win)
        _wait(qtbot, page)
        assert page.list_stack.currentWidget() is page.empty
        assert "空" in page.empty.title
        assert page.detail_stack.currentWidget() is page.placeholder
    finally:
        win.close()
        launcher.shutdown()


def test_load_error_state(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened

    def boom(_ctx: object) -> object:
        raise PaperNestError(ErrorCode.CONFIG_INVALID, "状态库读不出来")

    monkeypatch.setattr(inbox_page, "load_inbox", boom)
    # 已有数据时再读失败：保留旧列表，只报错
    page.reload()
    qtbot.waitUntil(lambda: page.error is not None and not page.loading, timeout=TIMEOUT)
    assert page.list_stack.currentWidget() is page.list
    # 第一次就读失败：列表区显示"读取失败"
    page.snapshot = None
    page.error = None
    page.reload()
    qtbot.waitUntil(lambda: page.error is not None and not page.loading, timeout=TIMEOUT)
    assert page.list_stack.currentWidget() is page.empty
    assert "读取失败" in page.empty.title


def test_with_data_counts_and_categories(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    win, page, _keys, _n = opened
    snap = page.snapshot
    assert snap is not None
    by = snap.counts.by_kind
    assert (by.get("new"), by.get("review"), by.get("hit"), by.get("want"), by.get("error")) == (
        3,
        3,
        2,
        2,
        1,
    )
    assert page.list.model().rowCount() == 11
    qtbot.waitUntil(lambda: page.current == page.rows()[0].ident, timeout=TIMEOUT)  # 自动选第一条
    page.set_category("review")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 3, timeout=TIMEOUT)
    assert {r.kind for r in page.rows()} == {"review"}
    qtbot.waitUntil(lambda: page.current == page.rows()[0].ident, timeout=TIMEOUT)
    page.set_category("error")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 1, timeout=TIMEOUT)
    assert page.rows()[0].title == ERROR_FILE


# ---- 新入库 ----


def test_new_approve_jumps_to_next_same_kind(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    win, page, _keys, _n = opened
    page.set_category("new")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 3, timeout=TIMEOUT)
    first = page.rows()[0]
    second = page.rows()[1]
    assert page.select(first.ident)
    _wait_detail(qtbot, page, first.ident)
    assert page.detail_stack.currentWidget() is page.new_view
    assert page.detail.citekey == first.key
    page.act("enter")
    qtbot.waitUntil(lambda: page.current == second.ident and not page.loading, timeout=TIMEOUT)
    assert first.key not in {r.key for r in page.rows()}
    assert page.list.model().rowCount() == 2
    assert page.session is not None
    assert first.key not in {t.citekey for t in page.session.ctx.state.triage_list()}


def test_later_moves_without_writing(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    page.set_category("new")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 3, timeout=TIMEOUT)
    rows = page.rows()
    page.select(rows[0].ident)
    _wait_detail(qtbot, page, rows[0].ident)
    page.act("later")
    _wait_detail(qtbot, page, rows[1].ident)
    assert page.list.model().rowCount() == 3


def test_finish_kind_shows_done_placeholder(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    page.set_category("error")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 1, timeout=TIMEOUT)
    seen: list[tuple[str, list[str]]] = []
    _confirm_all(page, seen)
    row = page.rows()[0]
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)
    page.act("discard")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 0 and not page.loading, timeout=TIMEOUT)
    assert seen and seen[0][0] == "移到回收区"
    assert page.detail_stack.currentWidget() is page.placeholder
    assert "都处理完了" in page.placeholder.title
    assert page.session is not None
    lib = page.session.ctx.library
    assert not (lib.root / "inbox" / ERROR_FILE).exists()
    assert page.session.ctx.state.ledger_get(row.key) is None


# ---- 待审核 ----


def _review_row(page: InboxPage, review_id: str) -> inbox_data.InboxRow:
    return next(r for r in page.rows() if r.kind == "review" and r.key == review_id)


def test_review_duplicate_skip_submits_and_jumps(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, keys, notices = opened
    page.set_category("review")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 3, timeout=TIMEOUT)
    row = _review_row(page, keys["dup"])
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)
    panel = page.review_panel
    assert page.detail_stack.currentWidget() is panel
    assert list(panel.choices) == ["skip", "ingest", "exclude"]
    assert panel.chosen == "skip"
    page.act("enter")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 2 and not page.loading, timeout=TIMEOUT)
    assert page.current is not None and page.current[0] == "review"
    assert page.session is not None
    item = page.session.ctx.state.review_get(keys["dup"])
    assert item is not None and item.status != "pending"
    assert item.decided_by == "user:gui"
    assert notices


def test_review_metadata_form_validates_year(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, keys, _n = opened
    page.set_category("review")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 3, timeout=TIMEOUT)
    row = _review_row(page, keys["meta"])
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)
    panel = page.review_panel
    panel.pick("ingest")
    panel.inputs["journal"].setText("虚构催化学报")
    panel.inputs["year"].setText("二〇二五")
    page.act("enter")
    assert panel.error_line.isVisibleTo(panel)
    assert "年份" in panel.error_line.text()
    panel.inputs["year"].setText("2025")
    d = panel.decision()
    assert d == {"action": "ingest", "year": 2025, "journal": "虚构催化学报"}


def test_review_service_error_shown_inline(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, page, keys, _n = opened
    page.set_category("review")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 3, timeout=TIMEOUT)
    row = _review_row(page, keys["si"])
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)

    def bad(*_a: object, **_k: object) -> None:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "条目已被别处处理")

    monkeypatch.setattr(inbox_page, "preview_resolve", bad)
    page.act("enter")
    qtbot.waitUntil(lambda: "别处" in page.review_panel.error_line.text(), timeout=TIMEOUT)
    assert not page.busy
    assert page.list.model().rowCount() == 3


# ---- 查新 ----


def test_hit_dismiss_and_open(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    opened_urls: list[str] = []
    page.open_url = opened_urls.append  # type: ignore[method-assign]
    page.set_category("hit")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 2, timeout=TIMEOUT)
    row = page.rows()[0]
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)
    assert page.detail_stack.currentWidget() is page.hit_panel
    page.act("open")
    assert opened_urls and opened_urls[0].startswith("https://doi.org/10.0000/fict.hit.")
    page.act("dismiss")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 1 and not page.loading, timeout=TIMEOUT)
    assert page.current is not None and page.current[0] == "hit"


def test_hit_want_adds_wanted(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    page.set_category("hit")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 2, timeout=TIMEOUT)
    row = page.rows()[0]
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)
    page.act("enter")
    # 10e 验收确认：加入后跳到待下载那条（待下载原有 2 条 + 新加 1 条）
    qtbot.waitUntil(
        lambda: page.category == "want" and page.list.model().rowCount() == 3 and not page.loading,
        timeout=TIMEOUT,
    )
    assert page.session is not None
    dois = {w.doi for w in page.session.ctx.state.wanted_list()}
    assert any(d and d.startswith("10.0000/fict.hit.") for d in dois)


# ---- 待下载 ----


def test_want_assist_goes_through_plan(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, page, keys, _n = opened
    page.set_category("want")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 2, timeout=TIMEOUT)
    row = next(r for r in page.rows() if r.key == keys["want"])
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)
    assert page.detail_stack.currentWidget() is page.want_panel
    plans: list[Any] = []

    def confirm(plan: Any) -> tuple[bool, bool, bool]:
        plans.append(plan)
        return True, False, True

    page.confirm_assist = confirm  # type: ignore[method-assign]
    submitted: list[tuple[str, dict[str, Any]]] = []
    assert page.session is not None
    monkeypatch.setattr(
        page.session.runner, "submit", lambda kind, p: submitted.append((kind, p)) or "job-1"
    )
    page.act("enter")
    qtbot.waitUntil(lambda: bool(submitted), timeout=TIMEOUT)
    assert plans and [it.wanted_id for it in plans[0].items] == [keys["want"]]
    kind, params = submitted[0]
    assert kind == "acquire_assist"
    assert params["wanted_ids"] == [keys["want"]] and params["extension"] is False
    assert params["autologin"] is False  # 没用扩展就不会自动登录


def test_want_live_panel_from_jobs(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, keys, _n = opened
    page.set_category("want")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 2, timeout=TIMEOUT)
    row = next(r for r in page.rows() if r.key == keys["want"])
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)
    live = {
        "phase": "waiting",
        "total": 2,
        "done": 1,
        "caught": 1,
        "paused": False,
        "items": [],
    }
    job = JobRecord.model_construct(id="j1", kind="acquire_assist", status="running", live=live)
    page.on_jobs([job])
    assert page.assist_job == "j1"
    assert page.want_panel.assist.isVisibleTo(page.want_panel)
    page.on_jobs([])
    assert page.assist_job is None
    assert not page.want_panel.assist.isVisibleTo(page.want_panel)


# ---- 添加文献 ----


def test_dropped_pdf_goes_through_plan(
    qtbot, opened, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    pdf = tmp_path / "外部" / "fresh_paper.pdf"
    pdf.parent.mkdir()
    pdf.write_bytes(b"%PDF-1.4 fresh (fictional)")
    seen: list[tuple[str, list[str]]] = []
    _confirm_all(page, seen)
    submitted: list[tuple[str, dict[str, Any]]] = []
    assert page.session is not None
    monkeypatch.setattr(
        page.session.runner, "submit", lambda kind, p: submitted.append((kind, p)) or "job-2"
    )
    page.add_bar.files_dropped.emit([pdf])
    qtbot.waitUntil(lambda: bool(submitted), timeout=TIMEOUT)
    assert seen[0] == ("入库", ["fresh_paper.pdf"])
    kind, params = submitted[0]
    assert kind == "ingest"
    assert [Path(s).name for s in params["sources"]] == ["fresh_paper.pdf"]
    assert pdf.exists()  # 库外文件原地不动


def test_dropped_pdf_cancel_submits_nothing(
    qtbot, opened, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4 x (fictional)")
    asked: list[str] = []

    def no(title: str, *_a: Any, **_k: Any) -> bool:
        asked.append(title)
        return False

    page.confirm_plan = no  # type: ignore[method-assign]
    submitted: list[str] = []
    assert page.session is not None
    monkeypatch.setattr(page.session.runner, "submit", lambda kind, p: submitted.append(kind))
    page.add_files([pdf])
    qtbot.waitUntil(lambda: bool(asked), timeout=TIMEOUT)
    qtbot.wait(100)
    assert submitted == []


def test_paste_doi_adds_wanted_after_confirm(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, notices = opened
    seen: list[tuple[str, list[str]]] = []
    _confirm_all(page, seen)
    page.add_text("看这篇 10.0000/fict.paste.1 ")
    qtbot.waitUntil(lambda: any("待下载" in n for n in notices), timeout=TIMEOUT)
    assert seen[0][0] == "添加文献"
    assert seen[0][1] == ["DOI 10.0000/fict.paste.1 → 加入待下载"]
    assert page.session is not None
    assert "10.0000/fict.paste.1" in {w.doi for w in page.session.ctx.state.wanted_list()}


def test_paste_garbage_notifies(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, notices = opened
    page.add_text("没有链接的一段话")
    assert notices == ["没认出 DOI 或网址"]


# ---- 入库失败 ----


def test_error_retry_needs_source(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, keys, _n = opened
    page.set_category("error")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 1, timeout=TIMEOUT)
    row = page.rows()[0]
    assert row.key == keys["error"]
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)
    assert page.error_panel.ok.buttons["retry"].isEnabled()
    assert page.session is not None
    (page.session.ctx.library.root / "inbox" / ERROR_FILE).unlink()
    page.show_row(row)
    _wait_detail(qtbot, page, row.ident)
    qtbot.waitUntil(lambda: not page.error_panel.ok.buttons["retry"].isEnabled(), timeout=TIMEOUT)


def test_new_detail_has_featured_title(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    page.set_category("new")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 3, timeout=TIMEOUT)
    assert {r.key for r in page.rows()} == {FEATURED[i][0] for i in range(3)}


# ---- 多选批量（10c 第 7 段验收时用户要求） ----


def _select_all(qtbot, page: InboxPage, kind: str, n: int) -> None:  # type: ignore[no-untyped-def]
    page.set_category(kind)
    qtbot.waitUntil(lambda: page.list.model().rowCount() == n and not page.loading, timeout=TIMEOUT)
    page.list.selectAll()
    qtbot.waitUntil(lambda: page.detail_stack.currentWidget() is page.batch_panel, timeout=TIMEOUT)


def test_multi_select_shows_batch_panel_grouped(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 11, timeout=TIMEOUT)
    page.list.selectAll()
    qtbot.waitUntil(lambda: page.detail_stack.currentWidget() is page.batch_panel, timeout=TIMEOUT)
    assert len(page.batch_rows) == 11
    assert page.batch_panel.title.text() == "已选 11 项"
    keys = set(page.batch_panel.buttons)
    assert ("hit", "want") in keys and ("new", "approve") in keys and ("error", "discard") in keys
    assert not any(k == "review" for k, _ in keys)  # 待审核不给批量
    before = page.list.model().rowCount()
    page.act("enter")  # 多选时 Enter 不作用到某一条
    assert page.list.model().rowCount() == before and not page.busy
    # 取消选择：回到单条详情
    page.batch_panel.clear_requested.emit()
    qtbot.waitUntil(
        lambda: page.detail_stack.currentWidget() is not page.batch_panel, timeout=TIMEOUT
    )
    assert not page.batch_rows


def test_batch_new_approve(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, notices = opened
    seen: list[tuple[str, list[str]]] = []
    _confirm_all(page, seen)
    _select_all(qtbot, page, "new", 3)
    page.batch_act("new", "approve")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 0 and not page.loading, timeout=TIMEOUT)
    assert seen and len(seen[0][1]) == 3
    assert page.session is not None and page.session.ctx.state.triage_list() == []
    assert any("3" in n for n in notices)


def test_batch_hit_want_and_cancel(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    page.confirm_plan = lambda *a, **k: False  # type: ignore[method-assign]
    _select_all(qtbot, page, "hit", 2)
    page.batch_act("hit", "want")
    assert page.list.model().rowCount() == 2  # 取消：什么也没写
    seen: list[tuple[str, list[str]]] = []
    _confirm_all(page, seen)
    page.batch_act("hit", "want")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 0 and not page.loading, timeout=TIMEOUT)
    assert page.session is not None
    dois = {w.doi for w in page.session.ctx.state.wanted_list()}
    assert {"10.0000/fict.hit.1", "10.0000/fict.hit.2"} <= dois


def test_batch_hit_dismiss(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    _confirm_all(page, [])
    _select_all(qtbot, page, "hit", 2)
    page.batch_act("hit", "dismiss")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 0 and not page.loading, timeout=TIMEOUT)


def test_batch_error_discard_goes_through_plan(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, keys, _n = opened
    seen: list[tuple[str, list[str]]] = []
    _confirm_all(page, seen)
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 11, timeout=TIMEOUT)
    page.list.selectAll()
    qtbot.waitUntil(lambda: page.detail_stack.currentWidget() is page.batch_panel, timeout=TIMEOUT)
    page.batch_act("error", "discard")
    qtbot.waitUntil(lambda: not page.busy and page.snapshot is not None, timeout=TIMEOUT)
    qtbot.waitUntil(lambda: page.snapshot.counts.by_kind.get("error", 0) == 0, timeout=TIMEOUT)
    assert seen and seen[0][0].endswith("移到回收区")
    assert page.session is not None
    assert not (page.session.ctx.library.root / "inbox" / ERROR_FILE).exists()
    # 其他类没动
    assert page.snapshot.counts.by_kind.get("hit") == 2


def test_list_journal_uses_short_name() -> None:
    from types import SimpleNamespace

    from papernest.services.inbox_feed import InboxEntry

    long_name = SimpleNamespace(name="Advanced Materials", abbr="AdvMater", iso_abbr=None)
    iso = SimpleNamespace(name="Angewandte Chemie", abbr="ACIE", iso_abbr="Angew. Chem.")
    table = {"Advanced Materials": long_name, "Angewandte Chemie": iso}
    ctx: Any = SimpleNamespace(vocab=SimpleNamespace(journal=table.get))

    def sub(journal: str | None, year: int | None, subtitle: str = "x") -> str:
        e = InboxEntry(
            kind="hit", key="k", title="t", subtitle=subtitle, when="", journal=journal, year=year
        )
        return inbox_data._subtitle(ctx, e)

    assert sub("Advanced Materials", 2026) == "AdvMater · 2026"
    assert sub("Angewandte Chemie", 2025) == "Angew. Chem. · 2025"
    assert sub("Unknown J", None) == "Unknown J"  # 词表里没有：原样
    assert sub(None, None, "服务拼好的") == "服务拼好的"  # 没给原值：用服务的


def test_esc_clears_multi_select_and_hint_shown(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    from PySide6.QtCore import Qt

    _win, page, _keys, _n = opened
    assert "多选" in page.multi_hint.text()
    _select_all(qtbot, page, "hit", 2)
    page.list.setFocus()
    qtbot.keyClick(page.list, Qt.Key.Key_Escape)
    qtbot.waitUntil(
        lambda: page.detail_stack.currentWidget() is not page.batch_panel, timeout=TIMEOUT
    )
    assert len(page.list.selected_rows()) == 1 and not page.batch_rows


# ---- 详情同文献页：弹出 / 固定 / × / Esc（10e 验收时用户要求） ----


def _settled(qtbot, page: InboxPage) -> None:  # type: ignore[no-untyped-def]
    qtbot.waitUntil(lambda: page.slider.anim is None, timeout=TIMEOUT)


def _click_current(qtbot, page: InboxPage) -> None:  # type: ignore[no-untyped-def]
    from PySide6.QtCore import Qt

    idx = page.list.currentIndex()
    assert idx.isValid()
    rect = page.list.visualRect(idx)
    qtbot.mouseClick(page.list.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    _settled(qtbot, page)


def test_detail_closed_by_default_list_full_width(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    assert not page.detail_open and page.detail_host.isHidden()
    assert page.list.current_row() is not None  # 有当前条，但读完列表不自动打开
    assert page.list_col.width() >= page.splitter.width() - 2
    page.reload()
    _wait(qtbot, page)
    assert not page.detail_open and page.detail_host.isHidden()


def test_click_opens_and_close_button_closes(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    from PySide6.QtCore import Qt

    _win, page, _keys, _n = opened
    full = page.list_col.width()
    _click_current(qtbot, page)
    assert page.detail_open and page.detail_host.isVisible()
    assert page.corner.pin.isVisible() and page.corner.close_btn.isVisible()
    assert page.corner.close_btn.toolTip() == "收起（Esc）"
    assert page.list_col.width() < full
    # 右上角贴着整块详情的右上角，各面板头部右侧留了位
    assert page.corner.close_btn.geometry().right() == page.detail_host.width() - 15
    qtbot.mouseClick(page.corner.close_btn, Qt.MouseButton.LeftButton)
    _settled(qtbot, page)
    assert not page.detail_open and page.detail_host.isHidden()
    qtbot.waitUntil(lambda: page.list_col.width() >= page.splitter.width() - 2, timeout=TIMEOUT)
    # 换一条（上下键 / 点选）就滑出
    page.step(1)
    _settled(qtbot, page)
    assert page.detail_open and page.detail_host.isVisible()


def test_escape_closes_unpinned_detail(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    _click_current(qtbot, page)
    page._on_escape()
    _settled(qtbot, page)
    assert not page.detail_open and page.detail_host.isHidden()


def test_pinned_stays_and_close_button_still_closes(  # type: ignore[no-untyped-def]
    qtbot, opened, gui_settings: QSettings
) -> None:
    from PySide6.QtCore import Qt

    _win, page, _keys, _n = opened
    _click_current(qtbot, page)
    page.corner.toggle_pin()
    assert page.corner.pin.label == "已固定"
    assert gui_settings.value("inbox/pinned") == "true"
    assert gui_settings.value("library/pinned") in (None, "false")  # 不与文献页共用
    page._on_escape()  # 固定后 Esc 不收起
    _settled(qtbot, page)
    assert page.detail_open
    qtbot.mouseClick(page.corner.close_btn, Qt.MouseButton.LeftButton)  # × 仍可收起
    _settled(qtbot, page)
    assert not page.detail_open
    # 固定 = 常驻：新开的收件页一进来就开着，没选中时显示"从左边选一条"
    p2 = InboxPage()
    qtbot.addWidget(p2)
    p2.set_settings(gui_settings)
    assert p2.detail_open and not p2.detail_host.isHidden()
    assert p2.corner.is_pinned()
    assert p2.detail_stack.currentWidget() is p2.placeholder


def test_detail_widths_remembered_separately(  # type: ignore[no-untyped-def]
    qtbot, opened, gui_settings: QSettings
) -> None:
    _win, page, _keys, _n = opened
    _click_current(qtbot, page)
    total = sum(page.splitter.sizes())
    page.splitter.setSizes([total - 500, 500])
    page.slider.save_width()
    popup_w = page.splitter.sizes()[1]
    assert int(gui_settings.value("inbox/detail_w_popup")) == popup_w
    assert gui_settings.value("library/detail_w_popup") is None
    page.corner.toggle_pin()
    page.splitter.setSizes([total - 420, 420])
    page.slider.save_width()
    pinned_w = int(gui_settings.value("inbox/detail_w_pinned"))
    assert pinned_w == page.splitter.sizes()[1] and pinned_w != popup_w
    page.corner.toggle_pin()
    assert page.splitter.sizes()[1] == popup_w


def test_enter_while_closed_only_opens(qtbot, opened, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    page.set_category("hit")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 2, timeout=TIMEOUT)
    row = page.rows()[0]
    _wait_detail(qtbot, page, row.ident)
    acted: list[str] = []
    monkeypatch.setattr(page, "_hit_want", lambda r: acted.append(r.key))
    assert not page.detail_open
    page.key_act("enter")  # 关着：只打开
    _settled(qtbot, page)
    assert page.detail_open and not acted
    page.key_act("enter")  # 开着：照常执行
    assert acted == [row.key]


def test_multi_select_opens_detail_and_esc_clears_first(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    assert not page.detail_open
    _select_all(qtbot, page, "hit", 2)
    _settled(qtbot, page)
    assert page.detail_open and page.detail_host.isVisible()
    page._on_escape()  # 多选时 Esc 先取消多选，不关详情
    qtbot.waitUntil(lambda: not page.batch_rows, timeout=TIMEOUT)
    _settled(qtbot, page)
    assert page.detail_open
    page._on_escape()
    _settled(qtbot, page)
    assert not page.detail_open


def test_done_and_next_keeps_detail_open(qtbot, opened) -> None:  # type: ignore[no-untyped-def]
    _win, page, _keys, _n = opened
    page.set_category("new")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 3, timeout=TIMEOUT)
    first, second = page.rows()[0], page.rows()[1]
    page.select(second.ident)
    page.select(first.ident)
    _wait_detail(qtbot, page, first.ident)
    _settled(qtbot, page)
    assert page.detail_open
    page.act("enter")
    qtbot.waitUntil(lambda: page.current == second.ident and not page.loading, timeout=TIMEOUT)
    assert page.detail_open and page.detail_host.isVisible()
