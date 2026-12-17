"""Word 里选中一句 → 浮动小窗（规格 10g 第 6.2 节）。

快捷键按下：工作线程（Word 单线程池）读选区 → 提交任务 `word_cite_selection` → 小窗里列 support
前 5 条（第一条已勾）。回车 = 插入已勾的；双击某条 = 只插这一条；Esc = 关闭、不改文档。
插入走 `apply_cite_selection`：插到该句句末，找不到句末时不退回光标处、提示重选。
同时只开一个小窗（由 `SelCiteController` 保证）。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QCursor, QFont, QGuiApplication, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from papernest.core.errors import PaperNestError
from papernest.core.state import JobRecord
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.library_data import journal_short
from papernest.interfaces.gui.pages.writing_cite import CandidateRow, mark_cited
from papernest.interfaces.gui.widgets.buttons import ActionButton
from papernest.interfaces.gui.widgets.common import LinkLine
from papernest.interfaces.gui.worker import run_in_thread
from papernest.services import jobs, word
from papernest.services.word import SelCiteApplyResult, SelCiteParams, SelCiteResult, SelCiteTarget

WIDTH = 460
POLL_MS = 200
ERROR_CLOSE_MS = 3000
DONE_CLOSE_MS = 1000
TERMINAL = ("succeeded", "failed", "canceled", "interrupted")
SENTENCE_SHOW = 90  # 小窗里最多显示的字数（约两行）
MIN_W, MIN_H = 360, 160
MAX_SCREEN_FRAC = 0.8  # 自动定高最多占屏幕高度的比例


def _label(text: str, color: str = theme.INK_2, size: float = 12.5, bold: bool = False) -> QLabel:
    lab = QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(True)
    w = QFont.Weight.DemiBold if bold else QFont.Weight.Normal
    lab.setStyleSheet(f"color: {color}; {theme.qss_font(theme.font(size, weight=w))}")
    return lab


def short_sentence(text: str, limit: int = SENTENCE_SHOW) -> str:
    one = " ".join(text.split())
    return one if len(one) <= limit else one[: limit - 1] + "…"


class SelRow(CandidateRow):
    """候选行：双击 = 只插这一条。"""

    activated = Signal(str)
    part = -1  # 多句时属于第几句；单句为 -1

    def mouseDoubleClickEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self.activated.emit(self.citekey)
            e.accept()
            return
        super().mouseDoubleClickEvent(e)


class SelCiteDialog(QWidget):
    open_in_writing = Signal(str)  # job_id：在写作页引文献卡里展开
    closed = Signal()

    def __init__(self, session: Any, word_pool: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.word_pool = word_pool
        # 带标题栏的置顶工具窗：能拖、能拉大小、有关闭钮（★ 验收：无边框自定高的小窗
        # 拉不动、看不全，自动定高还会和排版互相触发、空转）
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle("PaperNest · 引文献")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        # 弹出时不抢焦点：用户等结果时可以继续在 Word 里打字（★ 验收反馈）
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMinimumSize(MIN_W, MIN_H)
        self.resize(WIDTH, MIN_H)
        self._auto_h: int | None = None  # 上次自动定的高；用户拉过就不再自动改
        self.state = "reading"  # reading / searching / ready / inserting / done / error
        self.target: SelCiteTarget | None = None
        self.result: SelCiteResult | None = None
        self.job_id: str | None = None
        self.rows: list[SelRow] = []
        self.part_heads: list[QLabel] = []  # 多句时每句的小标题
        self.inserted: SelCiteApplyResult | None = None
        self._polling = False
        self._closing = False
        self._fitting = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("selcite-card")
        card.setStyleSheet(f"#selcite-card {{ background: {theme.CARD}; border: none; }}")
        outer.addWidget(card)
        self.body = QVBoxLayout(card)
        self.body.setContentsMargins(0, 12, 0, 12)
        self.body.setSpacing(6)

        self.sentence_line = _label("读取选中的文字…", theme.INK_3, 12.5)
        self.sentence_line.setContentsMargins(14, 0, 14, 0)
        self.body.addWidget(self.sentence_line)
        self.status_line = _label("", theme.INK_3, 12)
        self.status_line.setContentsMargins(14, 0, 14, 0)
        self.body.addWidget(self.status_line)
        self.notice_line = _label("", theme.INK_2, 12)
        self.notice_line.setContentsMargins(14, 0, 14, 0)
        self.notice_line.setVisible(False)
        self.body.addWidget(self.notice_line)

        self.rows_box = QWidget()
        self.rows_lay = QVBoxLayout(self.rows_box)
        self.rows_lay.setContentsMargins(0, 0, 0, 0)
        self.rows_lay.setSpacing(0)
        # 候选多、屏幕矮时整窗不能超出屏幕：候选区放进滚动区，窗高按屏幕可用高度封顶
        self.rows_scroll = QScrollArea()
        self.rows_scroll.setWidgetResizable(True)
        self.rows_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.rows_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.rows_scroll.setStyleSheet("QScrollArea { background: transparent; }")
        self.rows_box.setStyleSheet("background: transparent;")
        self.rows_scroll.setWidget(self.rows_box)
        self.body.addWidget(self.rows_scroll, 1)
        self.more_holder: QWidget | None = None
        self.more_line: LinkLine | None = None
        self.contra_label: QLabel | None = None

        btns = QHBoxLayout()
        btns.setContentsMargins(14, 4, 14, 0)
        btns.setSpacing(6)
        self.insert_btn = ActionButton("插入", primary=True)
        self.insert_btn.clicked.connect(self.insert_picked)
        self.open_btn = ActionButton("在写作页打开")
        self.open_btn.clicked.connect(self.open_writing)
        self.close_btn = ActionButton("关闭")
        self.close_btn.clicked.connect(self.close)
        btns.addWidget(self.insert_btn)
        btns.addWidget(self.open_btn)
        btns.addStretch(1)
        btns.addWidget(self.close_btn)
        self.body.addLayout(btns)
        self.btn_row = btns

        self.poll = QTimer(self)
        self.poll.setInterval(POLL_MS)
        self.poll.timeout.connect(self.poll_job)
        self._auto_close = QTimer(self)
        self._auto_close.setSingleShot(True)
        self._auto_close.timeout.connect(self.close)
        self._update_buttons()

    # ---- 启动 ----

    def start(self) -> None:
        """读选区（Word 线程）→ 提交任务。"""
        ctx = self.session.ctx

        def work() -> SelCiteTarget:
            return word.read_selection_target(ctx, None)

        run_in_thread(work, self._on_target, self.fail, pool=self.word_pool)

    def _on_target(self, target: object) -> None:
        if self._closing:
            return
        assert isinstance(target, SelCiteTarget)
        self.target = target
        self.state = "searching"
        self.status_line.setText("找文献中…")
        if target.parts:
            self.sentence_line.setText(f"选中了 {len(target.parts)} 句，逐句找文献")
        else:
            self.sentence_line.setText(short_sentence(target.sentence))
        if target.already_cited and not target.parts:
            self._notice("这句已有引用，插入会合并进去")
        self.fit_height()
        self.submit(target)

    def submit(self, target: SelCiteTarget) -> None:
        """提交 `word_cite_selection`；测试里替换。"""
        session = self.session
        params = SelCiteParams(doc=target.doc_key)
        payload = params.model_dump(mode="json")
        run_in_thread(
            lambda: session.runner.submit("word_cite_selection", payload),
            self._on_submitted,
            self.fail,
        )

    def _on_submitted(self, job_id: object) -> None:
        if self._closing:
            # 小窗在提交途中被关了：任务没人要，取消
            self._cancel_id(str(job_id))
            return
        self.job_id = str(job_id)
        self.poll.start()

    def poll_job(self) -> None:
        if self._polling or self.job_id is None or self._closing:
            return
        ctx = self.session.ctx
        job_id = self.job_id
        self._polling = True

        def done(rec: object) -> None:
            self._polling = False
            if self._closing or job_id != self.job_id:
                return
            assert isinstance(rec, JobRecord)
            if rec.status not in TERMINAL:
                return
            self.poll.stop()
            if rec.status == "succeeded" and rec.result is not None:
                self.show_result(SelCiteResult.model_validate(rec.result))
            else:
                msg = (rec.error or {}).get("message") or "没有找到文献（任务没有完成）"
                self.fail_text(str(msg))

        def err(e: BaseException) -> None:
            self._polling = False
            self.poll.stop()
            self.fail(e)

        run_in_thread(lambda: jobs.get_job(ctx, job_id), done, err)

    # ---- 结果 ----

    def show_result(self, res: SelCiteResult) -> None:
        self.result = res
        self.target = res.target
        self.sentence_line.setText(short_sentence(res.target.sentence))
        self.state = "ready"
        self.status_line.setVisible(False)
        self._clear_rows()
        ctx = self.session.ctx
        if res.parts:
            self._show_parts(res)
            return
        if res.target.already_cited:
            self._notice("这句已有引用，插入会合并进去")
        if not res.claim.needs_citation:
            self._notice(f"这句不需要引用：{res.claim.reason_if_not or '未说明原因'}")
        elif not res.support:
            self._notice("库里没有找到支持这句的文献")
        for i, j in enumerate(res.support):
            bits = [b for b in (journal_short(ctx, j.journal), str(j.year or "")) if b]
            row = SelRow(j, " · ".join(bits), i == 0, lambda _k: None)
            row.activated.connect(lambda k: self.insert_keys([k]))
            row.box.toggled.connect(lambda _on: self._update_buttons())
            self.rows_lay.addWidget(row)
            self.rows.append(row)
        if res.contradict:
            self.more_line = LinkLine(f"相反 {len(res.contradict)} 条 ▾")
            self.more_holder = QWidget()
            hl = QHBoxLayout(self.more_holder)
            hl.setContentsMargins(14, 2, 14, 2)
            hl.addWidget(self.more_line)
            hl.addStretch(1)
            self.rows_lay.addWidget(self.more_holder)
            text = "\n".join(f"· {j.title}：{j.reason}" for j in res.contradict)
            self.contra_label = _label(text, theme.DANGER, 12)
            self.contra_label.setContentsMargins(14, 0, 14, 4)
            self.contra_label.setVisible(False)
            self.rows_lay.addWidget(self.contra_label)
            self.more_line.clicked.connect(self._toggle_contra)
        self._update_buttons()
        if self.rows:
            self.rows[0].box.setFocus()
        self.fit_height()
        QTimer.singleShot(0, self._refit)
        self._load_cited()

    def _show_parts(self, res: SelCiteResult) -> None:
        """多句：按句分组，每句各列前几条、第一条已勾；插入时各插各的句末。"""
        ctx = self.session.ctx
        n = len(res.parts)
        self.sentence_line.setText(f"选中了 {n} 句，逐句找文献")
        self.notice_line.setText("")
        self.notice_line.setVisible(False)
        for pr in res.parts:
            part = res.target.parts[pr.part]
            head = f"第 {pr.part + 1} 句：{short_sentence(part.sentence, 48)}"
            if not pr.claim.needs_citation:
                head += f"\n（不需要引用：{pr.claim.reason_if_not or '未说明原因'}）"
            elif not pr.support:
                head += "\n（库里没有找到支持这句的文献）"
            elif part.already_cited:
                head += "（已有引用，会合并进去）"
            lab = _label(head, theme.INK_2, 12, bold=True)
            lab.setContentsMargins(14, 6, 14, 2)
            self.rows_lay.addWidget(lab)
            self.part_heads.append(lab)
            if part.anchor is None:
                lab.setText(head + "\n（这句在段里定位不到，不能插）")
                continue
            for i, j in enumerate(pr.support):
                bits = [b for b in (journal_short(ctx, j.journal), str(j.year or "")) if b]
                row = SelRow(j, " · ".join(bits), i == 0, lambda _k: None)
                row.part = pr.part
                row.activated.connect(lambda k, p=pr.part: self.insert_parts({p: [k]}))
                row.box.toggled.connect(lambda _on: self._update_buttons())
                self.rows_lay.addWidget(row)
                self.rows.append(row)
        self._update_buttons()
        if self.rows:
            self.rows[0].box.setFocus()
        self.fit_height()
        QTimer.singleShot(0, self._refit)
        self._load_cited()

    def picks(self) -> dict[int, list[str]]:
        """多句：句下标 → 勾了的文献。"""
        out: dict[int, list[str]] = {}
        for r in self.rows:
            if r.box.isChecked() and r.part >= 0:
                out.setdefault(r.part, []).append(r.citekey)
        return out

    def _toggle_contra(self) -> None:
        if self.contra_label is not None:
            self.contra_label.setVisible(not self.contra_label.isVisible())
            self.fit_height()

    def _clear_rows(self) -> None:
        for r in self.rows:
            self.rows_lay.removeWidget(r)
            r.hide()
            r.deleteLater()
        self.rows = []
        for h in self.part_heads:
            self.rows_lay.removeWidget(h)
            h.hide()
            h.deleteLater()
        self.part_heads = []
        for w in (self.more_holder, self.contra_label):
            if w is not None:
                self.rows_lay.removeWidget(w)
                w.hide()
                w.deleteLater()
        self.more_holder = self.more_line = self.contra_label = None

    def _notice(self, text: str) -> None:
        old = self.notice_line.text()
        self.notice_line.setText(f"{old}\n{text}" if old and text not in old else text)
        self.notice_line.setVisible(True)
        self.fit_height()

    def picked(self) -> list[str]:
        return [r.citekey for r in self.rows if r.box.isChecked()]

    def _update_buttons(self) -> None:
        self.insert_btn.setEnabled(self.state == "ready" and bool(self.picked()))
        self.open_btn.setEnabled(self.job_id is not None and self.state in ("ready", "done"))

    # ---- 插入 ----

    def insert_picked(self) -> None:
        """回车 / "插入"：插已勾的；没有可插的时无效。"""
        if self.result is not None and self.result.parts:
            self.insert_parts(self.picks())
            return
        self.insert_keys(self.picked())

    def insert_parts(self, picks: dict[int, list[str]]) -> None:
        if self.state != "ready" or not picks or self.target is None:
            return
        ctx = self.session.ctx
        target = self.target
        self.state = "inserting"
        self.status_line.setText("插入中…")
        self.status_line.setVisible(True)
        self._update_buttons()

        def work() -> SelCiteApplyResult:
            res = word.apply_cite_selection_parts(ctx, target, picks)
            if res.inserted:
                word.activate_document(ctx, target.doc_key)
            return res

        run_in_thread(work, self._on_inserted, self.fail_insert, pool=self.word_pool)

    def insert_keys(self, keys: list[str]) -> None:
        if self.state != "ready" or not keys or self.target is None:
            return
        ctx = self.session.ctx
        target = self.target
        self.state = "inserting"
        self.status_line.setText("插入中…")
        self.status_line.setVisible(True)
        self._update_buttons()

        def work() -> SelCiteApplyResult:
            res = word.apply_cite_selection(ctx, target, keys)
            if res.inserted:
                word.activate_document(ctx, target.doc_key)
            return res

        run_in_thread(work, self._on_inserted, self.fail_insert, pool=self.word_pool)

    def _on_inserted(self, res: object) -> None:
        if self._closing:
            return
        assert isinstance(res, SelCiteApplyResult)
        self.inserted = res
        if res.not_located:
            self.state = "ready"
            self.status_line.setText("")
            self.status_line.setVisible(False)
            self._notice(res.warnings[-1] if res.warnings else "那句话改动过，找不到了，请重新选中")
            self._update_buttons()
            return
        self.state = "done"
        if res.inserted_parts:
            self.status_line.setText(f"已插入 {res.inserted_parts} 句：{res.rendered_text}")
        else:
            self.status_line.setText(f"已插入 {res.rendered_text}")
        self.status_line.setVisible(True)
        if res.at_caret:
            self._notice("没找到句末，已插在选区末尾")
        for w in res.warnings:
            self._notice(w)
        self._update_buttons()
        self.fit_height()
        self._auto_close.start(DONE_CLOSE_MS)

    def fail_insert(self, e: BaseException) -> None:
        """插入失败（如文档已关）：回到可再试的状态并显示原因。"""
        if self._closing:
            return
        self.state = "ready"
        self.status_line.setVisible(False)
        self._notice(e.message if isinstance(e, PaperNestError) else str(e))
        self._update_buttons()

    # ---- 失败、关闭 ----

    def fail(self, e: BaseException) -> None:
        if isinstance(e, PaperNestError):
            self.fail_text(e.message)
        else:
            self.fail_text("出错了：" + str(e))

    def fail_text(self, msg: str) -> None:
        if self._closing:
            return
        self.state = "error"
        if self.target is None:
            self.sentence_line.setVisible(False)  # 还没读到句子：别留着"读取选中的文字…"
        self.status_line.setText(msg)
        self.status_line.setVisible(True)
        self.status_line.setStyleSheet(f"color: {theme.DANGER}; {theme.qss_font(theme.font(12.5))}")
        self.poll.stop()
        self._update_buttons()
        self.fit_height()
        self._auto_close.start(ERROR_CLOSE_MS)

    def open_writing(self) -> None:
        if self.job_id is not None:
            self.open_in_writing.emit(self.job_id)
            self.close()

    def _cancel_id(self, job_id: str) -> None:
        runner = self.session.runner
        run_in_thread(lambda: runner.cancel(job_id), None, lambda _e: None)

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.insert_picked()
            e.accept()
            return
        if e.key() == Qt.Key.Key_Escape:
            self.close()
            e.accept()
            return
        super().keyPressEvent(e)

    def closeEvent(self, e: QCloseEvent) -> None:  # noqa: N802
        if not self._closing:
            self._closing = True
            self.poll.stop()
            self._auto_close.stop()
            if self.job_id is not None and self.result is None and self.state == "searching":
                self._cancel_id(self.job_id)
            self.closed.emit()
        super().closeEvent(e)

    # ---- 位置与大小 ----

    def _available(self) -> Any:
        """小窗所在屏幕的可用区域（没有屏幕时返回 None）。"""
        screen = (
            QGuiApplication.screenAt(self.geometry().center()) or QGuiApplication.primaryScreen()
        )
        return screen.availableGeometry() if screen is not None else None

    def fit_height(self) -> None:
        """按内容定一次窗高（最高到屏幕的 MAX_SCREEN_FRAC），其余靠候选区滚动。

        只在内容变化时由代码调用，不挂在排版事件上；用户拉过窗口大小后不再改。
        """
        if self._auto_h is not None and self.height() != self._auto_h:
            return  # 用户自己调过大小
        lay = self.layout()
        assert lay is not None
        lay.activate()
        self.rows_lay.activate()
        w = self.width()
        rows_h = self.rows_lay.totalHeightForWidth(w - 24) if self.rows_lay.count() else 0
        others = 0
        for lab in (self.sentence_line, self.status_line, self.notice_line):
            if not lab.isHidden():
                others += max(lab.heightForWidth(w - 28), lab.sizeHint().height()) + 6
        desired = others + rows_h + 24 + 56  # 上下边距 + 按钮行
        area = self._available()
        if area is not None:
            desired = min(desired, int(area.height() * MAX_SCREEN_FRAC))
        h = max(MIN_H, desired)
        if h != self.height():
            self.resize(w, h)
        self._auto_h = self.height()
        self._keep_on_screen()

    def _load_cited(self) -> None:
        """读一次文档已引的文献，给候选标"文中已引 [n]"（10g ★ 验收用户追加）；读不到就不标。"""
        if self.target is None or not self.rows:
            return
        ctx = self.session.ctx
        doc = self.target.doc_key
        rows = list(self.rows)

        def done(refs: object) -> None:
            if self._closing:
                return
            assert isinstance(refs, list)
            mark_cited(rows, refs)  # pyright: ignore[reportUnknownArgumentType]
            self._refit()

        run_in_thread(
            lambda: word.document_references(ctx, doc), done, lambda _e: None, pool=self.word_pool
        )

    def _refit(self) -> None:
        if not self._closing:
            self.fit_height()

    def _keep_on_screen(self) -> None:
        area = self._available()
        if area is None:
            return
        fg = self.frameGeometry()
        x = max(area.left(), min(fg.x(), area.right() - fg.width() + 1))
        y = max(area.top(), min(fg.y(), area.bottom() - fg.height() + 1))
        if (x, y) != (fg.x(), fg.y()):
            self.move(x, y)

    def place_near_cursor(self, pos: QPoint | None = None) -> None:
        """出现在鼠标指针右下，越界则贴屏幕边。"""
        pos = pos if pos is not None else QCursor.pos()
        screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        self.fit_height()
        x, y = pos.x() + 16, pos.y() + 16
        if screen is not None:
            area = screen.availableGeometry()
            x = max(area.left(), min(x, area.right() - self.width() + 1))
            y = max(area.top(), min(y, area.bottom() - self.height() + 1))
        self.move(x, y)

    def show_front(self) -> None:
        """显示在指针旁、置顶，但不夺焦点（见 WA_ShowWithoutActivating）。"""
        self.place_near_cursor()
        self.show()
        self.raise_()


class SelCiteController:
    """同时只开一个小窗：再按快捷键就关掉旧的（连同没做完的任务）、按新选区重来。"""

    def __init__(self, window: Any) -> None:
        self.window = window  # MainWindow：取会话、Word 线程池、回调
        self.dialog: SelCiteDialog | None = None

    def trigger(self) -> SelCiteDialog | None:
        session = getattr(self.window, "session", None)
        if session is None:
            return None
        if self.dialog is not None:
            old = self.dialog
            self.dialog = None
            old.close()
        dlg = SelCiteDialog(session, self.window.word_pool())
        dlg.open_in_writing.connect(self.window.open_selcite_job)
        dlg.closed.connect(lambda d=dlg: self._forget(d))
        self.dialog = dlg
        dlg.show_front()
        dlg.start()
        return dlg

    def _forget(self, dlg: SelCiteDialog) -> None:
        if self.dialog is dlg:
            self.dialog = None

    def close(self) -> None:
        if self.dialog is not None:
            self.dialog.close()
