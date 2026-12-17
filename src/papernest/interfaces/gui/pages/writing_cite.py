"""写作页 → 引文献块（规格 10c 第 5.4 节、规格 09 第 6.5 节；第 5 段约定）。

左：正文与范围（`CiteRequest` 的字段）+"找文献"（先估算，超阈值确认，提交任务 `cite`）。
右：逐条论点的结果卡（候选可勾选，默认勾每条论点第一条"支持"）。头部"复制为 Markdown"、
"插入所选到 Word"。侧栏"最近"列最近 5 次引文献任务，点了回看。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from papernest.core.errors import PaperNestError
from papernest.core.state import JobRecord
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.pages.writing import WritingPage, WritingPanel
from papernest.interfaces.gui.widgets.buttons import ActionButton
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.paper_list import EmptyState
from papernest.interfaces.gui.widgets.writing import SideItem, SideRows, VerdictBadge, caption_font
from papernest.interfaces.gui.writing_data import (
    CiteView,
    RecentCite,
    cite_markdown,
    default_picks,
    load_cite_job,
    recent_cites,
    split_list,
)
from papernest.services import jobs, word
from papernest.services.citations import ClaimResult, Judged
from papernest.services.cite_ops import CitePlanView, CiteRequest, plan_cite_request
from papernest.services.papers import PaperSelection
from papernest.services.word import MAX_CITE_KEYS, DocReference, SelCiteTarget

POLL_MS = 700
TERMINAL = ("succeeded", "failed", "canceled", "interrupted")
# 贴进来的通常是一段话：默认 paragraph（模型拆成多条论点）；sentence = 整段当一个论点
MODES = (("paragraph", "拆成论点"), ("sentence", "整段当一个论点"))


def _label(text: str, color: str = theme.INK_2, size: float = 12.5, bold: bool = False) -> QLabel:
    lab = QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(True)
    w = QFont.Weight.DemiBold if bold else QFont.Weight.Normal
    lab.setStyleSheet(f"color: {color}; {theme.qss_font(theme.font(size, weight=w))}")
    return lab


class _TitleLink(QLabel):
    """候选标题：点了在文献页打开那篇。"""

    def __init__(self, text: str, on_click: Any) -> None:
        super().__init__(text)
        self._on_click = on_click
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(f"color: {theme.INK}; {theme.qss_font(theme.font(13, kind='latin'))}")

    def mouseReleaseEvent(self, e: Any) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self._on_click()


class CandidateRow(QWidget):
    def __init__(self, j: Judged, meta: str, checked: bool, on_open: Any) -> None:
        super().__init__()
        self.citekey = j.citekey
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 14, 8)
        lay.setSpacing(10)
        self.box = QCheckBox()
        self.box.setChecked(checked)
        self.box.setToolTip(j.citekey)
        lay.addWidget(self.box, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.title = _TitleLink(j.title, lambda: on_open(j.citekey))
        head.addWidget(self.title, 1)
        self.badge = VerdictBadge(j.verdict)
        head.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        col.addLayout(head)
        if meta:
            col.addWidget(_label(meta, theme.INK_3, 12))
        # 文中是否已引、编号几（10g ★ 验收用户追加）；读到文档后才显示
        self.cited_line = _label("", theme.DEEP_BLUE, 12, bold=True)
        self.cited_line.setVisible(False)
        col.addWidget(self.cited_line)
        if j.reason:
            col.addWidget(_label(j.reason, theme.INK_2, 12))
        lay.addLayout(col, 1)

    def set_cited(self, cited: bool, number: int | None = None) -> None:
        """标出这篇已在文中被引（编号类样式带编号）；未引则不显示。"""
        if not cited:
            self.cited_line.setVisible(False)
            return
        self.cited_line.setText(f"文中已引 [{number}]" if number is not None else "文中已引")
        self.cited_line.setVisible(True)


def mark_cited(rows: Sequence[CandidateRow], refs: Sequence[DocReference]) -> None:
    """按文档的已引文献表给候选行标"文中已引 [n]"。"""
    by_key = {r.citekey: r for r in refs}
    for row in rows:
        ref = by_key.get(row.citekey)
        row.set_cited(ref is not None, ref.number if ref is not None else None)


class ClaimCard(QFrame):
    def __init__(
        self, claim: ClaimResult, meta: dict[str, str], pick: str | None, on_open: Any
    ) -> None:
        super().__init__()
        self.setObjectName("claim")
        self.setStyleSheet(f"#claim {{ border: 1px solid {theme.LINE_2}; border-radius: 14px; }}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head = _label(claim.text, theme.INK, 14, bold=claim.needs_citation)
        head.setStyleSheet(
            head.styleSheet()
            + f" background: {theme.PANEL}; padding: 10px 14px;"
            + f" border-bottom: 1px solid {theme.LINE_2};"
            + " border-top-left-radius: 14px; border-top-right-radius: 14px;"
        )
        lay.addWidget(head)
        self.rows: list[CandidateRow] = []
        if not claim.needs_citation:
            note = _label(f"无需引用：{claim.reason_if_not or '未说明原因'}", theme.INK_3, 12.5)
            note.setContentsMargins(14, 8, 14, 10)
            lay.addWidget(note)
            return
        if not claim.judged:
            note = _label("没有检索到候选文献", theme.INK_3, 12.5)
            note.setContentsMargins(14, 8, 14, 10)
            lay.addWidget(note)
        for j in claim.judged:
            row = CandidateRow(j, meta.get(j.citekey, ""), j.citekey == pick, on_open)
            lay.addWidget(row)
            self.rows.append(row)
        if claim.skipped_candidates:
            more = _label(
                f"另有 {claim.skipped_candidates} 篇候选超过上限，未送判", theme.INK_3, 12
            )
            more.setContentsMargins(14, 0, 14, 8)
            lay.addWidget(more)


class CitePanel(WritingPanel):
    def __init__(self, page: WritingPage) -> None:
        super().__init__(page)
        self.view: CiteView | None = None
        self.cards: list[ClaimCard] = []
        self.job_id: str | None = None
        self.recent: list[RecentCite] = []
        self._polling = False
        # 来源句（10g）：取自 Word 选中；之后"插入所选到 Word"插到它的句末，不是光标处
        self.source: SelCiteTarget | None = None
        # 卡片带着来源句发起的 cite 任务：结果里没有 target，打开结果时按这里接回来源句
        # （10g ★ 验收发现：原先打开结果就把来源句清掉，插入退回了光标处）
        self._job_sources: dict[str, SelCiteTarget] = {}
        self._filling = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        head = QWidget()
        head.setObjectName("cite-head")
        head.setStyleSheet(f"#cite-head {{ border-bottom: 1px solid {theme.LINE_2}; }}")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(22, 16, 22, 12)
        hl.setSpacing(6)
        hl.addWidget(
            TextLine(
                "引文献",
                theme.font(theme.FS_PAGE_TITLE, weight=QFont.Weight.Bold),
                theme.INK,
                height=30,
            ),
            1,
        )
        self.copy_btn = ActionButton("复制为 Markdown")
        self.copy_btn.clicked.connect(self.copy_markdown)
        self.insert_btn = ActionButton("插入所选到 Word", primary=True)
        self.insert_btn.clicked.connect(self.insert_selected)
        hl.addWidget(self.copy_btn)
        hl.addWidget(self.insert_btn)
        outer.addWidget(head)

        cols = QHBoxLayout()
        cols.setContentsMargins(0, 0, 0, 0)
        cols.setSpacing(0)
        left = QWidget()
        left.setObjectName("cite-left")
        left.setFixedWidth(360)
        left.setStyleSheet(
            f"#cite-left {{ background: {theme.PANEL_2}; border-right: 1px solid {theme.LINE_2}; }}"
        )
        ll = QVBoxLayout(left)
        ll.setContentsMargins(22, 16, 22, 16)
        ll.setSpacing(8)
        cap = QHBoxLayout()
        cap.addWidget(TextLine("正文", caption_font(), theme.INK_3, height=20), 1)
        self.fetch_btn = ActionButton("取 Word 选中")
        self.fetch_btn.clicked.connect(self.fetch_selection)
        cap.addWidget(self.fetch_btn)
        ll.addLayout(cap)
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText("贴一段正文：每个论点会去库里找支持或相反的文献")
        self.text.setStyleSheet(theme.qss_font(theme.font(14)) + " padding: 6px;")
        self.text.textChanged.connect(self._on_text_changed)
        ll.addWidget(self.text, 1)
        self.source_line = _label("", theme.INK_3, 12)
        self.source_line.setVisible(False)
        ll.addWidget(self.source_line)
        ll.addWidget(TextLine("范围", caption_font(), theme.INK_3, height=20))
        r1 = QHBoxLayout()
        self.mode = QComboBox()
        for key, label in MODES:
            self.mode.addItem(label, key)
        self.mode.setFixedHeight(30)
        r1.addWidget(self.mode)
        self.top = QCheckBox("只看顶刊")
        r1.addWidget(self.top)
        r1.addStretch(1)
        r1.addWidget(_label("候选上限", theme.INK_2))
        self.max_c = QSpinBox()
        self.max_c.setRange(1, 200)
        self.max_c.setValue(30)
        self.max_c.setFixedHeight(30)
        r1.addWidget(self.max_c)
        ll.addLayout(r1)
        self.tags = QLineEdit()
        self.tags.setPlaceholderText("标签（逗号分隔，可空）")
        self.tags.setFixedHeight(32)
        ll.addWidget(self.tags)
        self.keywords = QLineEdit()
        self.keywords.setPlaceholderText("关键词（逗号分隔，可空）")
        self.keywords.setFixedHeight(32)
        ll.addWidget(self.keywords)
        go = QHBoxLayout()
        self.go_btn = ActionButton("找文献", primary=True)
        self.go_btn.clicked.connect(self.find)
        go.addWidget(self.go_btn)
        go.addStretch(1)
        ll.addLayout(go)
        self.state_line = _label("", theme.INK_3, 12)
        ll.addWidget(self.state_line)
        cols.addWidget(left)

        self.result_stack = QStackedWidget()
        self.placeholder = EmptyState()
        self.placeholder.set_text("还没有结果", "在左边贴正文，点“找文献”")
        inner = QWidget()
        self.cards_lay = QVBoxLayout(inner)
        self.cards_lay.setContentsMargins(22, 16, 22, 16)
        self.cards_lay.setSpacing(12)
        self.cards_lay.addStretch(1)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setWidget(inner)
        self.result_stack.addWidget(self.placeholder)
        self.result_stack.addWidget(self.area)
        cols.addWidget(self.result_stack, 1)
        outer.addLayout(cols, 1)

        self.poll = QTimer(self)
        self.poll.setInterval(POLL_MS)
        self.poll.timeout.connect(self.poll_job)
        self._side = self._build_side()
        self._update_buttons()

    # ---- 侧栏"最近" ----

    def _build_side(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 10, 0, 0)
        lay.setSpacing(4)
        lay.addWidget(
            TextLine("最近", theme.font(12, weight=QFont.Weight.DemiBold), theme.INK_3, height=22)
        )
        self.recent_rows = SideRows()
        self.recent_rows.clicked.connect(self.open_job)
        lay.addWidget(self.recent_rows)
        lay.addStretch(1)
        return w

    def side_widget(self) -> QWidget | None:
        return self._side

    def load_recent(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx

        def done(items: object) -> None:
            if not isValid(self.recent_rows):
                return
            assert isinstance(items, list)
            self.recent = items
            self.recent_rows.set_items([SideItem(r.job_id, r.label) for r in items])
            self.recent_rows.set_active(self.job_id or "")

        self.run(lambda: recent_cites(ctx), done)

    # ---- 生命周期 ----

    def on_session(self) -> None:
        self.view = None
        self.job_id = None
        self._show_cards()
        if self.isVisible():
            self.load_recent()

    def on_shown(self) -> None:
        self.load_recent()

    def on_jobs_idle(self) -> None:
        self.load_recent()

    # ---- 取 Word 选中（10g） ----

    def set_source(self, target: SelCiteTarget | None) -> None:
        self.source = target
        if target is None:
            self.source_line.setVisible(False)
            self.source_line.setText("")
        else:
            self.source_line.setText(f"来自 Word：{target.document} 第 {target.para_index + 1} 段")
            self.source_line.setVisible(True)

    def _on_text_changed(self) -> None:
        if not self._filling and self.source is not None:
            self.set_source(None)  # 用户改了正文：不再是那句话

    def fill_text(self, text: str) -> None:
        self._filling = True
        try:
            self.text.setPlainText(text)
        finally:
            self._filling = False

    def fetch_selection(self) -> None:
        """把 Word 里选中的一句（无选区取光标所在句）填进正文框，模式切到"整段当一个论点"。"""
        if self.session is None:
            return
        ctx = self.session.ctx

        def done(t: object) -> None:
            assert isinstance(t, SelCiteTarget)
            self.fill_text(t.sentence)
            self.mode.setCurrentIndex(self.mode.findData("sentence"))
            self.set_source(t)
            self.state_line.setText("")

        def fail(e: BaseException) -> None:
            if isinstance(e, PaperNestError):
                self.state_line.setText(e.message)
            else:
                self.report_error(e)

        doc = self.page.word.doc_arg()
        self.run(lambda: word.read_selection_target(ctx, doc), done, fail, word=True)

    # ---- 找文献 ----

    def request(self, *, confirm: bool = False) -> CiteRequest:
        return CiteRequest(
            text=self.text.toPlainText(),
            mode=self.mode.currentData(),
            keywords=split_list(self.keywords.text()),
            selection=PaperSelection(
                tags=split_list(self.tags.text()), top_journals=self.top.isChecked()
            ),
            max_candidates=self.max_c.value(),
            confirm=confirm,
        )

    def find(self) -> None:
        session = self.session
        if session is None:
            return
        if not self.text.toPlainText().strip():
            self.state_line.setText("先在上面贴一段正文")
            return
        ctx = session.ctx
        req = self.request()
        self.go_btn.setEnabled(False)

        def planned(view: object) -> None:
            assert isinstance(view, CitePlanView)
            calls = view.plan.estimated_calls_max
            if view.needs_confirmation and not self.confirm_calls(view):
                self.go_btn.setEnabled(True)
                return
            payload = self.request(confirm=True).model_dump(mode="json")
            source = self.source

            def submitted(job_id: object) -> None:
                self.job_id = str(job_id)
                if source is not None:
                    self._job_sources[self.job_id] = source
                self.state_line.setText(f"预计 {calls} 次调用 · 进行中")
                self.poll.start()
                self.load_recent()

            self.run(lambda: session.runner.submit("cite", payload), submitted, self._fail)

        self.run(lambda: plan_cite_request(ctx, req), planned, self._fail)

    def _fail(self, e: BaseException) -> None:
        self.go_btn.setEnabled(True)
        msg = e.message if isinstance(e, PaperNestError) else str(e)
        self.state_line.setText(msg)
        if not isinstance(e, PaperNestError):
            self.report_error(e)

    def confirm_calls(self, view: CitePlanView) -> bool:
        """预计调用次数超过阈值时确认；测试里替换。"""
        ans = QMessageBox.question(
            self,
            "确认调用次数",
            f"预计最多调用 LLM {view.plan.estimated_calls_max} 次"
            f"（超过 {view.threshold} 次），继续吗？",
        )
        return ans == QMessageBox.StandardButton.Yes

    def poll_job(self) -> None:
        session = self.session
        if session is None or self.job_id is None or self._polling:
            return
        ctx = session.ctx
        job_id = self.job_id
        self._polling = True

        def done(rec: object) -> None:
            self._polling = False
            assert isinstance(rec, JobRecord)
            if rec.id != self.job_id or not isValid(self.state_line):
                return
            if rec.status not in TERMINAL:
                total = f" {rec.progress_done}/{rec.progress_total}" if rec.progress_total else ""
                self.state_line.setText(f"进行中{total} · {rec.message}".rstrip(" ·"))
                return
            self.poll.stop()
            self.go_btn.setEnabled(True)
            self.open_job(rec.id)
            self.load_recent()

        def fail(e: BaseException) -> None:
            self._polling = False
            self.poll.stop()
            self._fail(e)

        self.run(lambda: jobs.get_job(ctx, job_id), done, fail)

    # ---- 结果 ----

    def open_job(self, job_id: str) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        self.job_id = job_id
        self.recent_rows.set_active(job_id)

        def done(view: object) -> None:
            if not isValid(self.state_line):
                return
            assert isinstance(view, CiteView)
            self.view = view
            self.fill_text(view.text)
            target = view.target or self._job_sources.get(job_id)
            self.set_source(target)
            if target is not None:
                self.mode.setCurrentIndex(self.mode.findData("sentence"))
            rec = view.job
            if rec.status == "succeeded" and view.result is not None:
                self.state_line.setText(
                    f"已完成 · 调用 LLM {view.result.llm_calls} 次"
                    f" · {len(view.result.claims)} 条论点"
                )
            elif rec.status in TERMINAL:
                err = (rec.error or {}).get("message") or "任务没有完成"
                self.state_line.setText(f"{err}")
            else:
                self.state_line.setText("进行中")
                self.poll.start()
            self._show_cards()

        self.run(lambda: load_cite_job(ctx, job_id), done)

    def _show_cards(self) -> None:
        for c in self.cards:
            self.cards_lay.removeWidget(c)
            c.hide()
            c.deleteLater()
        self.cards = []
        result = self.view.result if self.view is not None else None
        if result is None:
            self.result_stack.setCurrentWidget(self.placeholder)
            self._update_buttons()
            return
        picks = default_picks(result)
        meta = self.view.meta if self.view is not None else {}
        for i, claim in enumerate(result.claims):
            card = ClaimCard(claim, meta, picks[i], self.open_paper)
            for row in card.rows:
                row.box.toggled.connect(lambda _on: self._update_buttons())
            self.cards_lay.insertWidget(i, card)
            self.cards.append(card)
        self.result_stack.setCurrentWidget(self.area)
        self._update_buttons()
        self._load_cited()

    def _load_cited(self) -> None:
        """读一次 Word 文档已引的文献，给候选标"文中已引 [n]"；Word 没开等情况静默不标。"""
        if self.session is None or not self.cards:
            return
        ctx = self.session.ctx
        doc = self.source.doc_key if self.source is not None else self.page.word.doc_arg()
        cards = list(self.cards)

        def done(refs: object) -> None:
            assert isinstance(refs, list)
            for c in cards:
                if isValid(c):
                    mark_cited(c.rows, refs)  # pyright: ignore[reportUnknownArgumentType]

        self.run(lambda: word.document_references(ctx, doc), done, lambda _e: None, word=True)

    def picked(self) -> list[str]:
        """勾选的 citekey，按论点顺序去重。"""
        out: list[str] = []
        for c in self.cards:
            for r in c.rows:
                if r.box.isChecked() and r.citekey not in out:
                    out.append(r.citekey)
        return out

    def _update_buttons(self) -> None:
        has = self.view is not None and self.view.result is not None
        self.copy_btn.setEnabled(has)
        self.insert_btn.setEnabled(has and bool(self.picked()))

    def copy_markdown(self) -> None:
        if self.view is None or self.view.result is None:
            return
        QApplication.clipboard().setText(cite_markdown(self.view.result, self.view.meta))
        self.copy_btn.flash("已复制")

    def insert_selected(self) -> None:
        if self.session is None:
            return
        keys = self.picked()
        if not keys:
            return
        if len(keys) > MAX_CITE_KEYS:
            self.notify(f"一处最多插入 {MAX_CITE_KEYS} 篇，现在勾了 {len(keys)} 篇")
            return
        ctx = self.session.ctx
        source = self.source
        if source is not None:
            self._insert_at_source(ctx, source, keys)
            return
        doc = self.page.word.doc_arg()  # 与 Word 块用同一份文档

        def done(res: object) -> None:
            assert isinstance(res, word.InsertResult)
            note = f"已插入 {res.rendered_text}，参考文献已更新"
            self.notify("；".join([note, *res.refresh.warnings]))
            self.insert_btn.flash("已插入")

        self.run(lambda: word.insert_citation(ctx, doc, keys, merge_adjacent=True), done, word=True)

    def _insert_at_source(self, ctx: Any, source: SelCiteTarget, keys: list[str]) -> None:
        """有来源句：插到那句话的句末（原来的"插到光标处"顺带修掉）；找不到句子不改文档。"""

        def done(res: object) -> None:
            assert isinstance(res, word.SelCiteApplyResult)
            if res.not_located:
                self.notify("那句话改动过，找不到了，请重新点“取 Word 选中”")
                return
            if res.at_caret:
                note = f"没找到句末，已插在选区末尾：{res.rendered_text}"
            else:
                note = f"已插到句末 {res.rendered_text}，参考文献已更新"
            self.notify("；".join([note, *res.warnings]))
            self.insert_btn.flash("已插入")

        self.run(lambda: word.apply_cite_selection(ctx, source, keys), done, word=True)
