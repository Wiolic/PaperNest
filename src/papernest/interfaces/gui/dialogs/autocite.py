"""自动建议引用位置对话框（规格 10 第 6 节、11.1 第 3 张卡；10c 第 5.4 节第 5 段约定）。

估算（同步、无 LLM）→ 开始（超阈值先确认；提交任务 `word_autocite`）→ 对话框内显示任务进度
→ 建议列表勾选 → 插入所选（`apply_autocite`，Word 里一条撤销记录）。关掉对话框不取消已在跑的任务。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import JobRecord
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.widgets.buttons import ActionButton
from papernest.interfaces.gui.widgets.common import LinkLine
from papernest.interfaces.gui.writing_data import split_list
from papernest.services import jobs, word
from papernest.services.papers import PaperSelection
from papernest.services.word import AutociteChoice, AutociteParams, AutociteResult, Suggestion

if TYPE_CHECKING:
    from papernest.interfaces.gui.pages.writing_word import WordPanel

POLL_MS = 500
TERMINAL = ("succeeded", "failed", "canceled", "interrupted")


def _label(text: str, color: str = theme.INK_2, size: float = 12.5, bold: bool = False) -> QLabel:
    lab = QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(True)
    w = QFont.Weight.DemiBold if bold else QFont.Weight.Normal
    lab.setStyleSheet(f"color: {color}; {theme.qss_font(theme.font(size, weight=w))}")
    return lab


class SentenceView(QTextBrowser):
    """句子，锚点部分加粗。用文本光标逐段插入，不解析任何标记（句子来自用户文档）。"""

    def __init__(self, sentence: str, anchor: str | None) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setOpenLinks(False)
        qss = theme.qss_font(theme.font(13.5))
        self.setStyleSheet(f"QTextBrowser {{ background: transparent; border: none; {qss} }}")
        cur = QTextCursor(self.document())
        plain = QTextCharFormat()
        bold = QTextCharFormat()
        bold.setFontWeight(QFont.Weight.DemiBold)
        bold.setBackground(Qt.GlobalColor.transparent)
        start = sentence.rfind(anchor) if anchor else -1
        if start < 0 or not anchor:
            cur.insertText(sentence, plain)
        else:
            cur.insertText(sentence[:start], plain)
            cur.insertText(anchor, bold)
            cur.insertText(sentence[start + len(anchor) :], plain)
        self.document().documentLayout().documentSizeChanged.connect(self._fit)

    def _fit(self, *_a: Any) -> None:
        self.setFixedHeight(int(self.document().size().height()) + 4)

    def resizeEvent(self, e: Any) -> None:  # noqa: N802
        super().resizeEvent(e)
        self.document().setTextWidth(self.viewport().width())
        self._fit()


class SuggestionCard(QFrame):
    def __init__(self, s: Suggestion, meta: dict[str, str]) -> None:
        super().__init__()
        self.sug = s
        self.setObjectName("sug")
        self.setStyleSheet(f"#sug {{ border: 1px solid {theme.LINE_2}; border-radius: 12px; }}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(4)
        lay.addWidget(SentenceView(s.sentence, s.anchor))
        self.enabled = s.located and not s.already_cited and s.needs_citation
        note = ""
        if not s.needs_citation:
            note = f"不需要引用：{s.reason_if_not or ''}".rstrip("：")
        elif not s.located:
            note = "未定位：在文档里找不到这句，只能手动插入"
        elif s.already_cited:
            note = "已有引用"
        if note:
            lay.addWidget(_label(note, theme.INK_3, 12))
        self.boxes: list[tuple[QCheckBox, str]] = []
        for j in s.support:
            box = QCheckBox(f"{j.title}（{meta.get(j.citekey, '') or j.citekey}）")
            box.setChecked(self.enabled and j.citekey in s.default_keys)
            box.setEnabled(self.enabled)
            box.setToolTip(j.citekey)
            lay.addWidget(box)
            if j.reason:
                r = _label(j.reason, theme.INK_2, 12)
                r.setContentsMargins(24, 0, 0, 0)
                lay.addWidget(r)
            self.boxes.append((box, j.citekey))
        if s.contradict:
            self.more = LinkLine(f"另有 {len(s.contradict)} 篇相反 ▾")
            lay.addWidget(self.more)
            text = "\n".join(f"· {j.title}：{j.reason}" for j in s.contradict)
            self.contra = _label(text, theme.DANGER, 12)
            self.contra.setVisible(False)
            lay.addWidget(self.contra)
            self.more.clicked.connect(lambda: self.contra.setVisible(not self.contra.isVisible()))
        if not self.enabled:
            self.setStyleSheet(
                f"#sug {{ border: 1px solid {theme.LINE_2}; border-radius: 12px;"
                f" background: {theme.PANEL}; }}"
            )

    def picked(self) -> list[str]:
        return [k for b, k in self.boxes if b.isChecked() and b.isEnabled()]

    def set_default(self) -> None:
        for b, k in self.boxes:
            b.setChecked(self.enabled and k in self.sug.default_keys)

    def clear(self) -> None:
        for b, _k in self.boxes:
            b.setChecked(False)


class AutociteDialog(QDialog):
    def __init__(self, panel: WordPanel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.panel = panel
        self.job_id: str | None = None
        self.result: AutociteResult | None = None
        self.cards: list[SuggestionCard] = []
        self.estimate: word.AutociteEstimate | None = None
        self.setWindowTitle("自动建议引用位置")
        self.resize(720, 640)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        # ---- 范围 ----
        form = QHBoxLayout()
        form.setSpacing(10)
        self.scope_doc = QRadioButton("全文")
        self.scope_sel = QRadioButton("当前选中段落")
        self.scope_doc.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.scope_doc)
        grp.addButton(self.scope_sel)
        form.addWidget(self.scope_doc)
        form.addWidget(self.scope_sel)
        self.tags = QLineEdit()
        self.tags.setPlaceholderText("标签（逗号分隔，可空）")
        self.tags.setFixedHeight(30)
        form.addWidget(self.tags, 1)
        self.top = QCheckBox("只看顶刊")
        form.addWidget(self.top)
        form.addWidget(_label("候选上限", theme.INK_2))
        self.max_c = QSpinBox()
        self.max_c.setRange(1, 200)
        self.max_c.setValue(30)
        self.max_c.setFixedHeight(30)
        form.addWidget(self.max_c)
        lay.addLayout(form)
        row = QHBoxLayout()
        self.est_btn = ActionButton("估算")
        self.est_btn.clicked.connect(self.do_estimate)
        self.start_btn = ActionButton("开始", primary=True)
        self.start_btn.clicked.connect(self.do_start)
        self.start_btn.setEnabled(False)
        row.addWidget(self.est_btn)
        row.addWidget(self.start_btn)
        self.est_line = _label("先估算：段落数与预计调用次数", theme.INK_3)
        row.addWidget(self.est_line, 1)
        lay.addLayout(row)
        for w in (self.scope_doc, self.scope_sel, self.top):
            w.toggled.connect(self._params_changed)
        self.tags.textChanged.connect(self._params_changed)
        self.max_c.valueChanged.connect(self._params_changed)

        # ---- 进度 / 建议 / 结果 ----
        self.stack = QStackedWidget()
        self.idle = _label("", theme.INK_3)
        self.progress_view = QWidget()
        pv = QVBoxLayout(self.progress_view)
        pv.setContentsMargins(0, 20, 0, 0)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.msg = _label("正在分析…", theme.INK_2)
        cancel_row = QHBoxLayout()
        self.cancel_btn = ActionButton("取消任务")
        self.cancel_btn.clicked.connect(self.cancel_job)
        cancel_row.addWidget(self.cancel_btn)
        cancel_row.addStretch(1)
        pv.addWidget(self.bar)
        pv.addWidget(self.msg)
        pv.addLayout(cancel_row)
        pv.addStretch(1)

        self.list_view = QWidget()
        lv = QVBoxLayout(self.list_view)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(6)
        tools = QHBoxLayout()
        self.summary = _label("", theme.INK_2)
        tools.addWidget(self.summary, 1)
        self.all_default = LinkLine("全选默认")
        self.all_default.clicked.connect(lambda: [c.set_default() for c in self.cards])
        self.none = LinkLine("全不选")
        self.none.clicked.connect(lambda: [c.clear() for c in self.cards])
        tools.addWidget(self.all_default)
        tools.addWidget(self.none)
        lv.addLayout(tools)
        inner = QWidget()
        self.cards_lay = QVBoxLayout(inner)
        self.cards_lay.setContentsMargins(0, 0, 6, 0)
        self.cards_lay.setSpacing(8)
        self.cards_lay.addStretch(1)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(inner)
        lv.addWidget(area, 1)
        ins = QHBoxLayout()
        ins.addStretch(1)
        self.insert_btn = ActionButton("插入所选", primary=True)
        self.insert_btn.clicked.connect(self.do_insert)
        ins.addWidget(self.insert_btn)
        lv.addLayout(ins)

        self.done_view = QWidget()
        dv = QVBoxLayout(self.done_view)
        dv.setContentsMargins(0, 12, 0, 0)
        self.done_line = _label("", theme.INK, 14, bold=True)
        self.not_located = QPlainTextEdit()
        self.not_located.setReadOnly(True)
        copy_row = QHBoxLayout()
        self.copy_btn = ActionButton("复制未定位的句子")
        self.copy_btn.clicked.connect(
            lambda: QApplication.clipboard().setText(self.not_located.toPlainText())
        )
        copy_row.addWidget(self.copy_btn)
        copy_row.addStretch(1)
        dv.addWidget(self.done_line)
        self.nl_cap = _label("这些句子没能定位，请手动插入：", theme.INK_2)
        dv.addWidget(self.nl_cap)
        dv.addWidget(self.not_located, 1)
        dv.addLayout(copy_row)
        for w in (self.idle, self.progress_view, self.list_view, self.done_view):
            self.stack.addWidget(w)
        lay.addWidget(self.stack, 1)

        self.poll = QTimer(self)
        self.poll.setInterval(POLL_MS)
        self.poll.timeout.connect(self.poll_job)
        self._polling = False
        self.resume_latest()

    # ---- 参数与估算 ----

    def params(self, *, confirm: bool = False) -> AutociteParams:
        return AutociteParams(
            doc=self.panel.doc_arg(),
            scope="selection" if self.scope_sel.isChecked() else "document",
            selection=PaperSelection(
                tags=split_list(self.tags.text()), top_journals=self.top.isChecked()
            ),
            max_candidates=self.max_c.value(),
            confirm=confirm,
        )

    def _params_changed(self, *_a: Any) -> None:
        self.estimate = None
        self.start_btn.setEnabled(False)

    def do_estimate(self) -> None:
        if self.panel.session is None:
            return
        ctx = self.panel.session.ctx
        params = self.params()

        def done(est: object) -> None:
            assert isinstance(est, word.AutociteEstimate)
            self.estimate = est
            self.est_line.setText(
                f"{est.paragraphs} 段、{est.characters} 字，分 {est.chunks} 块；"
                f"预计最多调用 LLM {est.estimated_calls_max} 次；"
                f"范围内 {est.selected_papers} 篇文献"
            )
            self.start_btn.setEnabled(est.paragraphs > 0)

        self.panel.run(lambda: word.estimate_autocite(ctx, params), done, self._error, word=True)

    def _error(self, e: BaseException) -> None:
        msg = e.message if isinstance(e, PaperNestError) else str(e)
        self.est_line.setText(msg)
        self.est_line.setStyleSheet(f"color: {theme.DANGER};")

    def confirm_calls(self, est: word.AutociteEstimate) -> bool:
        """超过阈值时确认；测试里替换。"""
        ans = QMessageBox.question(
            self,
            "确认调用次数",
            f"预计最多调用 LLM {est.estimated_calls_max} 次（超过 {est.threshold} 次），继续吗？",
        )
        return ans == QMessageBox.StandardButton.Yes

    def do_start(self) -> None:
        session = self.panel.session
        if session is None or self.estimate is None:
            return
        if self.estimate.needs_confirmation and not self.confirm_calls(self.estimate):
            return
        payload = self.params(confirm=True).model_dump(mode="json")

        def done(job_id: object) -> None:
            self.job_id = str(job_id)
            self.start_btn.setEnabled(False)
            self.show_progress("已提交，等待开始…", 0, 0)
            self.poll.start()

        self.panel.run(lambda: session.runner.submit("word_autocite", payload), done, self._error)

    # ---- 任务 ----

    def resume_latest(self) -> None:
        """再次打开时：最近一次自动建议还在跑就接着看；已成功且没写入过就直接显示建议。"""
        session = self.panel.session
        if session is None:
            return
        ctx = session.ctx

        def done(recs: object) -> None:
            assert isinstance(recs, list)
            if not recs:
                return
            rec = recs[0]
            assert isinstance(rec, JobRecord)
            if rec.status in ("queued", "running"):
                self.job_id = rec.id
                self.show_progress(
                    rec.message or "正在分析…", rec.progress_done, rec.progress_total
                )
                self.poll.start()
            elif rec.status == "succeeded" and rec.id not in self.panel.applied_autocite:
                self.job_id = rec.id
                self.on_job(rec)

        self.panel.run(
            lambda: jobs.list_jobs(ctx, kind="word_autocite", limit=1), done, lambda _e: None
        )

    def show_progress(self, msg: str, done: int, total: int) -> None:
        self.bar.setRange(0, max(total, 0))
        self.bar.setValue(done)
        self.msg.setText(msg)
        self.stack.setCurrentWidget(self.progress_view)

    def poll_job(self) -> None:
        session = self.panel.session
        if session is None or self.job_id is None or self._polling:
            return
        ctx = session.ctx
        job_id = self.job_id
        self._polling = True

        def done(rec: object) -> None:
            self._polling = False
            assert isinstance(rec, JobRecord)
            self.on_job(rec)

        def fail(e: BaseException) -> None:
            self._polling = False
            self.poll.stop()
            self._error(e)

        self.panel.run(lambda: jobs.get_job(ctx, job_id), done, fail)

    def on_job(self, rec: JobRecord) -> None:
        if rec.status not in TERMINAL:
            self.show_progress(rec.message or "正在分析…", rec.progress_done, rec.progress_total)
            return
        self.poll.stop()
        if rec.status != "succeeded" or rec.result is None:
            err = (rec.error or {}).get("message") or {"canceled": "任务已取消"}.get(
                rec.status, "任务没有完成"
            )
            self.idle.setText(str(err))
            self.stack.setCurrentWidget(self.idle)
            self.start_btn.setEnabled(self.estimate is not None)
            return
        self.show_result(AutociteResult.model_validate(rec.result))

    def cancel_job(self) -> None:
        session = self.panel.session
        if session is None or self.job_id is None:
            return
        runner = session.runner
        job = self.job_id
        self.panel.run(lambda: runner.cancel(job), lambda _r: None)

    # ---- 建议 ----

    def show_result(self, result: AutociteResult) -> None:
        self.result = result
        for c in self.cards:
            c.setParent(None)
            c.deleteLater()
        session = self.panel.session
        meta: dict[str, str] = {}
        if session is not None:
            from papernest.interfaces.gui.library_data import journal_short

            for s in result.suggestions:
                for j in [*s.support, *s.contradict]:
                    bits = [
                        b for b in (journal_short(session.ctx, j.journal), str(j.year or "")) if b
                    ]
                    meta[j.citekey] = " · ".join(bits)
        self.cards = [SuggestionCard(s, meta) for s in result.suggestions]
        for i, c in enumerate(self.cards):
            self.cards_lay.insertWidget(i, c)
        usable = sum(1 for c in self.cards if c.enabled and c.boxes)
        self.summary.setText(
            f"{len(result.suggestions)} 条论点，{usable} 条可插入；"
            f"跳过 {result.skipped_paragraphs} 段（太短、标题、表格或参考文献部分）"
        )
        self.stack.setCurrentWidget(self.list_view)

    def choices(self) -> list[AutociteChoice]:
        return [
            AutociteChoice(sid=c.sug.sid, citekeys=keys) for c in self.cards if (keys := c.picked())
        ]

    def do_insert(self) -> None:
        session = self.panel.session
        if session is None or self.job_id is None:
            return
        picks = self.choices()
        if not picks:
            self.summary.setText("没有勾选任何文献")
            return
        ctx = session.ctx
        doc = self.panel.doc_arg()
        job_id = self.job_id

        def done(res: object) -> None:
            assert isinstance(res, word.AutociteApplyResult)
            self.panel.applied_autocite.add(job_id)
            self.show_done(res)

        def fail(e: BaseException) -> None:
            if isinstance(e, PaperNestError) and e.code == ErrorCode.INVALID_ARGUMENT:
                self.summary.setText(e.message)
            else:
                self.panel.report_error(e)

        self.panel.run(lambda: word.apply_autocite(ctx, doc, job_id, picks), done, fail, word=True)

    def show_done(self, res: word.AutociteApplyResult) -> None:
        parts = [f"已插入 {len(res.inserted)} 处引用"]
        if res.refresh is not None:
            parts.append(f"参考文献共 {res.refresh.references} 篇")
        self.done_line.setText("，".join(parts) + "。" + "；".join(res.warnings))
        text = "\n".join(n.sentence for n in res.not_located)
        self.not_located.setPlainText(text)
        for w in (self.nl_cap, self.not_located, self.copy_btn):
            w.setVisible(bool(res.not_located))
        self.stack.setCurrentWidget(self.done_view)
