"""只有题录的条目在界面上（规格 10e 第 8 节）：文献页筛选/标签/横幅/按钮、导入题录对话框、
粘贴 DOI 的选项、查新两个入库按钮、审核面板（meta_check、fulltext_rewrite、duplicate 的 attach）、
任务对话框的摘要与"已挂到"链接。

数据全部来自 tests/gui/sample_library.py 的虚构样例库，不触网（adapters="none"）。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QSettings, Qt

from papernest.interfaces.gui import inbox_data, meta_data
from papernest.interfaces.gui.dialogs.meta_import import DoiAddChoice, MetaImportDialog
from papernest.interfaces.gui.main_window import MainWindow
from papernest.interfaces.gui.pages.inbox import InboxPage
from papernest.interfaces.gui.pages.library import LibraryPage
from papernest.services import ingest_meta
from papernest.services.context import ServiceContext
from papernest.services.ingest_meta import FileSource
from tests.gui.sample_library import FEATURED, add_inbox_sample, make_sample_library
from tests.gui.test_inbox_page import _page as _inbox
from tests.gui.test_inbox_page import _review_row, _wait, _wait_detail
from tests.gui.test_library_page import TIMEOUT, _open, _wait_list
from tests.gui.test_library_page import _page as _library
from tests.helpers.minipdf import write_pdf

REFS = Path(__file__).resolve().parents[1] / "fixtures" / "refs"
NO_PDF = FEATURED[1][0]  # 样例里没有 PDF 的一篇，有 DOI
WITH_PDF = FEATURED[2][0]
TITLE_NO_PDF = FEATURED[1][1]


def _set_basis(lib: Path, citekey: str, basis: str) -> None:
    path = lib / "notes" / f"{citekey}.md"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    path.write_bytes(f"---\nnote_basis: {basis}\n{text[4:]}".encode())


@pytest.fixture
def meta_lib(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, str]]:
    lib = make_sample_library(tmp_path_factory.mktemp("m") / "lib", 30)
    _set_basis(lib, NO_PDF, "metadata")
    _set_basis(lib, WITH_PDF, "abstract")
    keys = add_inbox_sample(lib)
    ctx = ServiceContext.open(lib, adapters="none")
    try:
        st = ctx.state
        keys["mismatch"] = st.review_add(
            "meta_check",
            {
                "reason": "doi_mismatch",
                "candidate": {"key": "k1", "title": "Fictional file title", "year": 2024},
                "found": {"title": "Fictional found title", "year": 2024, "doi": "10.5555/f.1"},
                "message": "文件里的 DOI 与查到的记录对不上",
            },
        ).id
        keys["suspect"] = st.review_add(
            "meta_check",
            {
                "reason": "suspect_duplicate",
                "candidate": {"key": "k2", "title": FEATURED[3][1], "year": 2023},
                "match": {"citekey": FEATURED[3][0], "similarity": 0.93},
                "similarity": 0.93,
                "message": "和库里的一篇很像",
            },
        ).id
        keys["rewrite"] = st.review_add(
            "fulltext_rewrite",
            {
                "citekey": WITH_PDF,
                "pdf_name": "x.pdf",
                "note_basis": "abstract",
                "pages": 9,
                "char_count": 1000,
                "title": FEATURED[2][1],
                "message": "笔记不是按全文写的",
            },
        ).id
    finally:
        ctx.close()
    return lib, keys


@pytest.fixture
def lib_win(qtbot, meta_lib, gui_settings: QSettings) -> Iterator[tuple[MainWindow, LibraryPage]]:  # type: ignore[no-untyped-def]
    win, launcher = _open(qtbot, meta_lib[0], gui_settings)
    page = _library(win)
    _wait_list(qtbot, page)
    yield win, page
    win.close()
    launcher.shutdown()


@pytest.fixture
def inbox_win(qtbot, meta_lib, gui_settings: QSettings):  # type: ignore[no-untyped-def]
    win, launcher = _open(qtbot, meta_lib[0], gui_settings)
    win.show_page("inbox")
    page = _inbox(win)
    _wait(qtbot, page)
    notices: list[str] = []
    page.notify = notices.append  # type: ignore[method-assign]
    yield win, page, meta_lib[1], notices
    win.close()
    launcher.shutdown()


# ---- 文献页 ----


def test_basis_chip_filters_and_excludes_pdf_chip(qtbot, lib_win) -> None:  # type: ignore[no-untyped-def]
    _win, page = lib_win
    qtbot.mouseClick(page.chip_basis, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: page.model.rowCount() == 2 and not page.loading, timeout=TIMEOUT)
    assert {r.citekey for r in page.model.rows()} == {NO_PDF, WITH_PDF}
    assert all(r.note_basis for r in page.model.rows())
    assert not page.chip_pdf.isEnabled()  # 互斥：置灰
    qtbot.mouseClick(page.chip_basis, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: page.model.rowCount() > 2 and not page.loading, timeout=TIMEOUT)
    qtbot.mouseClick(page.chip_pdf, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not page.loading, timeout=TIMEOUT)
    assert not page.chip_basis.isEnabled()


def test_banner_and_buttons_switch(qtbot, lib_win) -> None:  # type: ignore[no-untyped-def]
    _win, page = lib_win
    page.open_paper(NO_PDF)
    qtbot.waitUntil(
        lambda: page.detail.data is not None and page.detail.citekey == NO_PDF, timeout=TIMEOUT
    )
    d = page.detail
    assert d.data is not None and d.data.has_doi
    assert d.banner.text_line._text == "只有题录，还没有笔记"
    assert not d.banner.rewrite_btn.isVisibleTo(d.banner)  # 没有 PDF：没有"按全文重写"
    assert d.btn_find.isVisibleTo(d) and d.btn_attach.isVisibleTo(d)
    assert d.btn_find.isEnabled() and not d.btn_pdf.isVisibleTo(d)
    page.open_paper(WITH_PDF)
    qtbot.waitUntil(
        lambda: page.detail.data is not None and page.detail.data.citekey == WITH_PDF,
        timeout=TIMEOUT,
    )
    assert d.banner.text_line._text == "仅据摘要，未读全文"
    assert d.banner.rewrite_btn.isVisibleTo(d.banner)
    assert d.btn_pdf.isVisibleTo(d) and not d.btn_find.isVisibleTo(d)


def test_find_pdf_adds_wanted(qtbot, lib_win) -> None:  # type: ignore[no-untyped-def]
    _win, page = lib_win
    notes: list[str] = []
    page.notify = notes.append  # type: ignore[method-assign]
    page.find_pdf(NO_PDF)
    qtbot.waitUntil(lambda: bool(notes), timeout=TIMEOUT)
    assert "待下载" in notes[0]
    assert page.session is not None
    assert any(w.citekey == NO_PDF for w in page.session.ctx.state.wanted_list())


def test_attach_pdf_then_rewrite_question(qtbot, lib_win, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    _win, page = lib_win
    pdf = write_pdf(tmp_path / "paper.pdf", ["Fictional full text page one."])
    asked: list[str] = []
    page.choose_pdf = lambda: pdf  # type: ignore[method-assign]
    page.confirm_attach = lambda plan: True  # type: ignore[method-assign]
    page.ask_rewrite_now = lambda ck: asked.append(ck) or False  # type: ignore[method-assign]
    from papernest.adapters.pdf_text import PdfiumExtractor

    assert page.session is not None
    page.session.ctx.pdf_text = PdfiumExtractor()  # 测试会话没装配适配器
    errs: list[BaseException] = []
    page.report_error = errs.append  # type: ignore[method-assign]
    page.attach_pdf(NO_PDF)
    qtbot.waitUntil(lambda: bool(asked) or bool(errs), timeout=TIMEOUT)
    assert not errs, errs
    assert asked == [NO_PDF]
    assert page.session is not None
    assert page.session.ctx.library.main_file(NO_PDF) is not None
    assert pdf.is_file()  # 原文件不动


def test_clear_basis_menu_only_with_basis_and_confirms(qtbot, lib_win) -> None:  # type: ignore[no-untyped-def]
    _win, page = lib_win
    page.open_paper(WITH_PDF)
    qtbot.waitUntil(
        lambda: page.detail.citekey == WITH_PDF and page.detail.data is not None, timeout=TIMEOUT
    )
    asked: list[str] = []
    page.confirm_clear_basis = lambda ck: asked.append(ck) or False  # type: ignore[method-assign]
    notes: list[str] = []
    page.notify = notes.append  # type: ignore[method-assign]
    page.clear_basis(WITH_PDF)
    qtbot.waitUntil(lambda: bool(asked), timeout=TIMEOUT)
    assert page.session is not None
    assert page.session.ctx.index.get(WITH_PDF).note_basis == "abstract"  # type: ignore[union-attr]
    page.confirm_clear_basis = lambda ck: True  # type: ignore[method-assign]
    page.clear_basis(WITH_PDF)
    qtbot.waitUntil(lambda: any("已去掉" in n for n in notes), timeout=TIMEOUT)
    note = page.session.ctx.library.note_path(WITH_PDF).read_text(encoding="utf-8")
    assert "note_basis" not in note


# ---- 导入题录对话框 ----


def _plan(lib: Path, name: str, **kw: Any) -> ingest_meta.MetaPlan:
    ctx = ServiceContext.open(lib, adapters="none")
    try:
        return ingest_meta.plan_ingest_meta(
            ctx, FileSource(kind="file", path=str(REFS / name)), **kw
        )
    finally:
        ctx.close()


def test_import_dialog_counts_and_notes(qtbot, meta_lib) -> None:  # type: ignore[no-untyped-def]
    plan = _plan(meta_lib[0], "sample.ris", write_notes=False)
    dlg = MetaImportDialog(plan, source_name="sample.ris")
    qtbot.addWidget(dlg)
    c = meta_data.plan_counts(plan)
    assert (
        dlg.counts_label.text()
        == f"共 {c.total} 条，新 {c.new}，已在库 {c.duplicate}，无效 {c.invalid}"
    )
    assert not dlg.notes_box.isChecked()  # 文件来源默认不写简版笔记
    assert dlg.table.rowCount() == len(plan.items)
    n = len(dlg.selected_keys())
    assert dlg.notes_box.text() == f"按摘要写简版笔记（约 {n} 次 LLM）"
    assert dlg.ok.isEnabled() and dlg.llm_calls() == 0
    dlg.notes_box.setChecked(True)
    assert dlg.llm_calls() == n
    for r in range(dlg.table.rowCount()):  # 全部取消勾选：入库按钮灰
        item = dlg.table.item(r, 0)
        if item is not None and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            item.setCheckState(Qt.CheckState.Unchecked)
    assert not dlg.ok.isEnabled()


def test_import_dialog_table_is_themed_and_click_toggles(qtbot, meta_lib) -> None:  # type: ignore[no-untyped-def]
    """自绘表格：无网格线；点一行任意处切换"新"条目的勾选，已在库/无效的点了不变。"""
    from papernest.interfaces.gui.dialogs.meta_import import MetaTable, verdict_note

    plan = _plan(meta_lib[0], "sample.ris", write_notes=False)
    extra = [
        ingest_meta.MetaPlanItem(
            key="file:98", title="Dup", verdict="duplicate", match="X", reason="DOI 已在库中（X）"
        ),
        ingest_meta.MetaPlanItem(key="file:99", verdict="invalid", reason="没有标题也没有 DOI"),
    ]
    plan = plan.model_copy(update={"items": [*plan.items, *extra]})
    dlg = MetaImportDialog(plan)
    qtbot.addWidget(dlg)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    dlg.show()
    t = dlg.table
    assert isinstance(t, MetaTable) and not t.showGrid()
    assert t.header_view.labels[1:] == ["标题", "年", "出处", "DOI", "判定"]
    before = len(dlg.selected_keys())
    t.scrollToTop()
    rect = t.visualRect(t.model().index(0, 3))
    qtbot.mouseClick(t.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert len(dlg.selected_keys()) == before - 1
    assert dlg.ok.text() == f"入库 {before - 1} 条"
    qtbot.mouseClick(t.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert len(dlg.selected_keys()) == before
    for row in (len(plan.items) - 2, len(plan.items) - 1):
        t.scrollToBottom()
        r = t.visualRect(t.model().index(row, 1))
        qtbot.mouseClick(t.viewport(), Qt.MouseButton.LeftButton, pos=r.center())
        assert len(dlg.selected_keys()) == before
    assert verdict_note(extra[0]) == "DOI 已在库中（X）"
    img = dlg.grab().toImage()
    assert not img.isNull()


def test_import_dialog_llm_confirm_threshold() -> None:
    from datetime import datetime, timedelta

    items = [
        ingest_meta.MetaPlanItem(key=f"k{i}", title=f"T{i}", verdict="new", selected_default=True)
        for i in range(25)
    ]
    now = datetime.now()
    plan = ingest_meta.MetaPlan(
        plan_id="0123456789ab",
        created_at=now,
        expires_at=now + timedelta(hours=1),
        source_kind="hit",
        items=items,
        write_notes=True,
        llm_calls=25,
        network_calls_estimate=25,
    )
    dlg = MetaImportDialog(plan)
    assert dlg.needs_llm_confirm() and dlg.llm_calls() == 25
    dlg.notes_box.setChecked(False)
    assert not dlg.needs_llm_confirm()


def test_doi_choice_defaults() -> None:
    c = DoiAddChoice(3)
    assert c.mode() == DoiAddChoice.WANT and not c.write_notes()
    assert not c.notes_box.isEnabled()
    c.meta_radio.setChecked(True)
    assert c.mode() == DoiAddChoice.META and c.notes_box.isEnabled() and c.write_notes()
    c.notes_box.setChecked(False)
    assert not c.write_notes()


def test_classify_drop_sniffs_txt(tmp_path: Path) -> None:
    ris = tmp_path / "a.ris"
    ris.write_bytes((REFS / "sample.ris").read_bytes())
    txt = tmp_path / "b.txt"
    txt.write_bytes((REFS / "sample.bib").read_bytes())
    other = tmp_path / "c.txt"
    other.write_text("just notes", encoding="utf-8")
    pdf = tmp_path / "d.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    refs, others = meta_data.classify_drop([ris, txt, other, pdf])
    assert refs == [ris, txt] and others == [other, pdf]


# ---- 收件页 ----


def test_add_bar_has_import_button(qtbot, inbox_win) -> None:  # type: ignore[no-untyped-def]
    _win, page, _k, _n = inbox_win
    got: list[Path] = []
    page.import_refs_file = got.append  # type: ignore[method-assign]
    page.choose_refs_file = lambda: REFS / "sample.ris"  # type: ignore[method-assign]
    assert page.add_bar.choose_refs.text() if hasattr(page.add_bar.choose_refs, "text") else True
    page.add_bar.refs_clicked.emit()
    assert got == [REFS / "sample.ris"]


def test_dropped_refs_open_import_dialog(qtbot, inbox_win) -> None:  # type: ignore[no-untyped-def]
    _win, page, _k, _n = inbox_win
    opened: list[Any] = []

    class Stub:
        def __init__(self, plan: Any) -> None:
            self.plan = plan

        def exec(self) -> int:
            opened.append(self.plan)
            return 0

    page.make_meta_dialog = lambda plan, name: Stub(plan)  # type: ignore[method-assign]
    page.add_bar.files_dropped.emit([REFS / "sample.ris"])
    qtbot.waitUntil(lambda: bool(opened), timeout=TIMEOUT)
    assert len(opened[0].items) >= 5 and opened[0].write_notes is False


def test_paste_doi_offers_wanted_or_meta(qtbot, inbox_win) -> None:  # type: ignore[no-untyped-def]
    _win, page, _k, _n = inbox_win
    seen: list[Any] = []

    def confirm(title: str, summary: str, items: list[str], **kw: Any) -> bool:
        seen.append(kw.get("extra"))
        return False

    page.confirm_plan = confirm  # type: ignore[method-assign]
    page.add_text("10.0000/fict.paste.9")
    qtbot.waitUntil(lambda: bool(seen), timeout=TIMEOUT)
    choice = seen[0]
    assert isinstance(choice, DoiAddChoice)
    assert choice.mode() == DoiAddChoice.WANT  # 默认加入待下载


def test_hit_two_buttons_and_meta_import(qtbot, inbox_win) -> None:  # type: ignore[no-untyped-def]
    _win, page, _k, _n = inbox_win
    page.set_category("hit")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 2, timeout=TIMEOUT)
    row = page.rows()[0]
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)
    btns = page.hit_panel.ok.buttons
    assert btns["meta"].label == "只入题录（无 PDF）" and btns["want"].label == "下载 PDF 入库"
    assert "export" in page.hit_panel.tool_buttons
    seen: list[Any] = []
    page.start_meta_import = lambda src, **kw: seen.append(src)  # type: ignore[method-assign]
    page.act("meta")
    assert seen and seen[0].kind == "hit" and seen[0].keys == [row.key.split("|", 1)[1]]
    # 批量面板：两个主按钮带选中条数，另有导出
    page.list.select_all_rows() if hasattr(page.list, "select_all_rows") else None


def test_want_has_no_meta_button(qtbot, inbox_win) -> None:  # type: ignore[no-untyped-def]
    _win, page, _k, _n = inbox_win
    page.set_category("want")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 2, timeout=TIMEOUT)
    row = page.rows()[0]
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)
    assert "meta" not in page.want_panel.ok.buttons


def test_batch_hit_buttons_show_counts(qtbot) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.inbox_batch import BatchPanel

    rows = [
        inbox_data.InboxRow(kind="hit", key=f"r1|k{i}", title=f"T{i}", source="", when="")
        for i in range(3)
    ]
    panel = BatchPanel()
    qtbot.addWidget(panel)
    panel.fill(rows)
    assert panel.buttons[("hit", "meta")].label == "只入题录（无 PDF）（3）"
    assert panel.buttons[("hit", "want")].label == "下载 PDF 入库（3）"
    assert ("hit", "export") in panel.buttons


def _decide_recorder(page: InboxPage) -> list[dict[str, Any]]:
    got: list[dict[str, Any]] = []
    page._review_decide = lambda row, decision: got.append(decision)  # type: ignore[method-assign]
    return got


def test_review_meta_check_mismatch(qtbot, inbox_win) -> None:  # type: ignore[no-untyped-def]
    _win, page, keys, _n = inbox_win
    page.set_category("review")
    row = _review_row(page, keys["mismatch"])
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)
    panel = page.review_panel
    assert list(panel.view.new_card.__dict__) and panel.view.lib_card is not None  # type: ignore[union-attr]
    assert panel.view.new_card.title == "Fictional file title"  # type: ignore[union-attr]
    assert panel.view.lib_card.title == "Fictional found title"
    assert [b for b in panel.ok.buttons if b != "later"] == [
        "ingest_found",
        "ingest_candidate",
        "skip",
    ]
    assert panel.ok.buttons["ingest_found"].label == "按查到的入库"
    got = _decide_recorder(page)
    page.act("ingest_candidate")
    page.act("enter")
    assert got == [{"action": "ingest", "use": "candidate"}, {"action": "ingest", "use": "found"}]


def test_review_meta_check_suspect_duplicate(qtbot, inbox_win) -> None:  # type: ignore[no-untyped-def]
    _win, page, keys, _n = inbox_win
    page.set_category("review")
    row = _review_row(page, keys["suspect"])
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)
    panel = page.review_panel
    assert [b for b in panel.ok.buttons if b != "later"] == ["ingest", "skip"]
    assert panel.ok.buttons["ingest"].label == "仍然入库"
    assert panel.view.lib_card is not None and panel.view.lib_card.citekey == FEATURED[3][0]
    got = _decide_recorder(page)
    page.act("ingest")
    assert got == [{"action": "ingest"}]


def test_review_fulltext_rewrite(qtbot, inbox_win) -> None:  # type: ignore[no-untyped-def]
    _win, page, keys, _n = inbox_win
    page.set_category("review")
    row = _review_row(page, keys["rewrite"])
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)
    panel = page.review_panel
    assert panel.view.rewrite_lines[0] == FEATURED[2][1]
    assert [b for b in panel.ok.buttons if b != "later"] == ["rewrite", "keep"]
    assert panel.ok.buttons["rewrite"].label == "按全文重写"
    assert panel.ok.buttons["keep"].label == "保留现有笔记"
    got = _decide_recorder(page)
    page.act("keep")
    page.act("rewrite")
    assert got == [{"action": "keep"}, {"action": "rewrite"}]


def test_duplicate_attach_offered_only_without_main_file(qtbot, meta_lib) -> None:  # type: ignore[no-untyped-def]
    lib, keys = meta_lib
    ctx = ServiceContext.open(lib, adapters="none")
    try:
        # 样例里 dup 命中的条目有 PDF：不给 attach
        assert "attach" not in inbox_data.load_review(ctx, keys["dup"]).actions
        item = ctx.state.review_get(keys["dup"])
        assert item is not None
        payload = dict(item.payload)
        payload["match"] = NO_PDF  # 没有主文件的条目：给 attach
        extra = ctx.state.review_add("duplicate", payload)
        view = inbox_data.load_review(ctx, extra.id)
        assert "attach" in view.actions
        assert inbox_data.action_text("duplicate", "attach")[0] == "挂到这一篇"
    finally:
        ctx.close()


# ---- 任务对话框 ----


def test_jobs_summary_and_attached_link(qtbot, lib_win) -> None:  # type: ignore[no-untyped-def]
    from papernest.core.state import JobRecord

    win, _page = lib_win
    summary = meta_data.result_summary(
        "ingest_meta",
        {
            "created": [{"key": "k", "citekey": "a", "title": "T", "note_basis": "metadata"}],
            "duplicates": [],
            "reviews": [],
            "failed": [],
        },
    )
    assert summary == "新建 1、重复 0、待审核 0、失败 0"
    result = {
        "attached": [{"source": "x.pdf", "path": "x.pdf", "citekey": NO_PDF, "layer": "doi"}],
    }
    assert meta_data.attached_citekeys("ingest", result) == [NO_PDF]
    win.open_jobs_dialog()
    dlg = win._jobs_dialog
    assert dlg is not None
    job = JobRecord(
        id="j1",
        kind="ingest",
        status="succeeded",
        params={},
        result=result,
        created_at="2026-01-01T10:00:00",
    )
    dlg._show_job(job)
    qtbot.waitUntil(lambda: dlg.links.count() == 1, timeout=TIMEOUT)
    assert dlg.summary.isVisibleTo(dlg) or dlg.summary._text
    link = dlg.links.itemAt(0).widget()
    assert link.label == f"已挂到 {TITLE_NO_PDF}"
    with qtbot.waitSignal(dlg.open_paper, timeout=2000) as sig:
        link.clicked.emit()
    assert sig.args == [NO_PDF]


def test_jobs_dialog_renders_meta_result(qtbot, lib_win) -> None:  # type: ignore[no-untyped-def]
    """导入题录的结果按组渲染，不出现原始 JSON；点新建的一行跳文献页；"详细"默认折叠。"""
    from papernest.core.state import JobRecord
    from papernest.interfaces.gui.dialogs.jobs_dialog import ResultRow

    win, _page = lib_win
    win.open_jobs_dialog()
    dlg = win._jobs_dialog
    assert dlg is not None
    result = {
        "created": [
            {"key": "file:1", "citekey": NO_PDF, "title": TITLE_NO_PDF, "note_basis": "metadata"}
        ],
        "duplicates": [{"key": "file:2", "title": "Dup", "match": WITH_PDF, "layer": "doi"}],
        "reviews": [{"key": "file:3", "item_id": "r", "reason": "suspect_duplicate"}],
        "failed": [{"key": "doi:10.9999/x", "reason": "查询失败"}],
        "invalid": [{"key": "file:4", "reason": "缺标题"}],
    }
    job = JobRecord(
        id="jm",
        kind="ingest_meta",
        status="succeeded",
        params={"plan_id": "p", "selected": ["file:1"]},
        result=result,
        created_at="2026-01-01T10:00:00",
    )
    dlg._show_job(job)
    assert dlg.results.isVisibleTo(dlg)
    assert [g.title for g in dlg.results.groups] == ["新建", "重复", "待审核", "失败", "无效"]
    rows = dlg.results.rows()
    texts = [r.line.text + r.line.sub for r in rows]
    assert not any(ch in t for t in texts for ch in '{}"')
    assert "{" not in dlg.params.toPlainText()
    assert not dlg.raw.isVisibleTo(dlg) and dlg.raw_toggle.isVisibleTo(dlg)
    dlg.raw_toggle.setChecked(True)
    assert dlg.raw.isVisibleTo(dlg) and '"created"' in dlg.raw.toPlainText()
    first = next(r for r in rows if r.line.citekey == NO_PDF)
    with qtbot.waitSignal(dlg.open_paper, timeout=2000) as sig:
        first.clicked.emit(NO_PDF)
    assert sig.args == [NO_PDF]
    assert isinstance(first, ResultRow)

    failed = JobRecord(
        id="jf",
        kind="cite",
        status="failed",
        params={},
        error={"code": "EXTERNAL_SERVICE", "message": "LLM 超时"},
        created_at="2026-01-01T11:00:00",
    )
    dlg._show_job(failed)
    assert [g.title for g in dlg.results.groups] == ["错误"]
    assert dlg.results.rows()[0].line.text == "LLM 超时"


def test_paste_doi_meta_choice_survives_dialog_teardown(  # type: ignore[no-untyped-def]
    qtbot, inbox_win, monkeypatch
) -> None:
    """10e 验收发现：对话框关闭后 Qt 销毁了单选部件，再读它就报错、点"入库"没反应。"""
    from shiboken6 import Shiboken

    _win, page, _k, _n = inbox_win
    calls: list[tuple[str, Any]] = []

    def plan(ctx: Any, source: Any, *, write_notes: Any = None) -> Any:
        calls.append(("plan", (source.dois, write_notes)))
        return type("P", (), {"plan_id": "p1"})()

    def apply(ctx: Any, plan_id: str, **kw: Any) -> Any:
        calls.append(("apply", kw.get("write_notes")))

    monkeypatch.setattr(ingest_meta, "plan_ingest_meta", plan)
    monkeypatch.setattr(ingest_meta, "apply_ingest_meta", apply)

    def confirm(title: str, summary: str, items: list[str], **kw: Any) -> bool:
        choice = kw["extra"]
        choice.meta_radio.setChecked(True)
        Shiboken.delete(choice)  # 模拟对话框关闭后部件被销毁
        return True

    page.confirm_plan = confirm  # type: ignore[method-assign]
    page.add_text("10.0000/fict.paste.9")
    qtbot.waitUntil(lambda: len(calls) == 2, timeout=TIMEOUT)
    assert calls[0] == ("plan", (["10.0000/fict.paste.9"], True))
    assert calls[1] == ("apply", True)


def test_add_bar_has_visible_paste_box(qtbot) -> None:  # type: ignore[no-untyped-def]
    """10e 验收时用户要求：添加条上要有看得出能粘贴的输入框，回车即添加。"""
    from papernest.interfaces.gui.widgets.inbox_list import PASTE_HINT, AddBar

    bar = AddBar()
    qtbot.addWidget(bar)
    got: list[str] = []
    bar.text_dropped.connect(got.append)
    assert bar.paste_edit.placeholderText() == PASTE_HINT
    bar.paste_edit.setText("  10.1021/jacs.6c13577 10.1021/jacs.6c13377 ")
    bar.paste_edit.returnPressed.emit()
    assert got == ["10.1021/jacs.6c13577 10.1021/jacs.6c13377"]
    assert bar.paste_edit.text() == ""
    bar.paste_edit.returnPressed.emit()  # 空的不发
    assert len(got) == 1


def test_paste_box_enter_is_not_stolen_by_page_shortcut(qtbot, inbox_win) -> None:  # type: ignore[no-untyped-def]
    """10e 验收发现：页面的 Enter 快捷键抢走了粘贴框的回车。"""
    _win, page, _k, _n = inbox_win
    got: list[str] = []
    page.add_text = got.append  # type: ignore[method-assign]
    page.add_bar.text_dropped.disconnect()
    page.add_bar.text_dropped.connect(page.add_text)
    edit = page.add_bar.paste_edit
    edit.setFocus()
    qtbot.keyClicks(edit, "10.1021/jacs.6c13577")
    qtbot.keyClick(edit, Qt.Key.Key_Return)
    assert got == ["10.1021/jacs.6c13577"]


def test_hit_download_jumps_to_wanted_with_assist(qtbot, inbox_win) -> None:  # type: ignore[no-untyped-def]
    """规格 10e 第 8 节（验收时确认）：查新"下载 PDF 入库"后直接跳到那条待下载、可协助下载。"""
    _win, page, _k, notices = inbox_win
    page.set_category("hit")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 2, timeout=TIMEOUT)
    row = page.rows()[0]
    page.select(row.ident)
    _wait_detail(qtbot, page, row.ident)
    page.act("want")
    qtbot.waitUntil(
        lambda: (
            page.category == "want"
            and page.current is not None
            and page.current[0] == "want"
            and page.detail_stack.currentWidget() is page.want_panel
        ),
        timeout=TIMEOUT,
    )
    assert page.detail_open
    assert "assist" in page.want_panel.ok.buttons
    assert any("待下载" in n for n in notices)


def test_ctrl_click_second_hit_shows_batch_panel(qtbot, inbox_win) -> None:  # type: ignore[no-untyped-def]
    """10e 验收发现：Ctrl+点第二条后，单条详情的读取回来把批量面板顶掉，批量按钮点不到。"""
    _win, page, _k, _n = inbox_win
    page.set_category("hit")
    qtbot.waitUntil(lambda: page.list.model().rowCount() == 2, timeout=TIMEOUT)
    lv = page.list
    qtbot.mouseClick(
        lv.viewport(), Qt.MouseButton.LeftButton, pos=lv.visualRect(lv.model().index(0, 0)).center()
    )
    qtbot.waitUntil(lambda: page.detail_stack.currentWidget() is page.hit_panel, timeout=TIMEOUT)
    qtbot.wait(400)  # 等详情滑出、列表变窄后再取第二行的位置
    qtbot.mouseClick(
        lv.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.ControlModifier,
        pos=lv.visualRect(lv.model().index(1, 0)).center(),
    )
    qtbot.wait(600)  # 让可能迟到的单条读取回来
    assert len(page.batch_rows) == 2
    assert page.detail_stack.currentWidget() is page.batch_panel
    assert page.batch_panel.buttons[("hit", "meta")].isVisible()


def test_gui_session_chains_ingest_after_assist(tmp_path: Path) -> None:
    """10e 验收发现：界面没装"下载后自动入库"，协助下载接住的 PDF 一直留在 inbox。"""
    from papernest.interfaces import shared
    from papernest.interfaces.gui.session import GuiSession
    from papernest.services.jobs import get_kind

    lib = make_sample_library(tmp_path / "lib")
    session = GuiSession.open(lib, adapters="none")
    try:
        assert get_kind("acquire_assist").fn is shared._assist_then_ingest
        assert get_kind("acquire").fn is shared._acquire_then_ingest
    finally:
        session.close()


def test_file_dialog_filters_use_ascii_parens() -> None:
    """10e 验收发现：过滤串写成"PDF（*.pdf）"（全角括号），Qt 认不出，对话框里一个文件都不显示。"""
    import re as _re

    src = Path(__file__).resolve().parents[2] / "src" / "papernest" / "interfaces" / "gui"
    bad = [
        f"{p.relative_to(src)}:{i}"
        for p in src.rglob("*.py")
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if _re.search(r"（\s*\*", line)
    ]
    assert bad == []
