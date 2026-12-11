"""写作页 → Word 块（规格 10c 第 5.4 节、规格 10 第 11 节；第 5 段约定）。

头部：文档下拉、样式下拉、"更新编号与参考文献"。左：状态四格、提醒、文档里的参考文献
（单击在 Word 里定位）。右：插入引用（检索 → 待插入 → 插入到光标处）与更多
（自动建议、纯文本副本、旧文档升级）。

所有 Word 调用排进写作页的 Word 单线程；插入、刷新、换样式、移表在 Word 里可撤销，按规格 10
第 10 节不走 plan；纯文本副本与旧文档升级先 plan 再 apply。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from papernest.core.errors import PaperNestError
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.dialogs.tags import PlanDialog, menu_stylesheet
from papernest.interfaces.gui.pages.writing import STYLE_PREF, WritingPage, WritingPanel
from papernest.interfaces.gui.widgets.buttons import ActionButton
from papernest.interfaces.gui.widgets.chips import TagChip
from papernest.interfaces.gui.widgets.common import LinkLine, TextLine
from papernest.interfaces.gui.widgets.detail import FlowLayout
from papernest.interfaces.gui.widgets.paper_list import EmptyState
from papernest.interfaces.gui.widgets.writing import (
    ItemRow,
    SelectButton,
    StatCell,
    caption_font,
)
from papernest.interfaces.gui.writing_data import (
    PaperHit,
    WordSnapshot,
    load_word,
    offline_reason,
    search_papers,
    status_alerts,
    style_name,
)
from papernest.services import word
from papernest.services.word import MAX_CITE_KEYS

DOC_PREF = "writing/doc"
MERGE_PREF = "writing/merge"
POLL_MS = 10_000
SEARCH_DELAY_MS = 300
PENDING_STYLE = theme.TagStyle("#E3EEFA", theme.DEEP_BLUE, theme.PRIMARY)


def _wrap(text: str, color: str = theme.INK_2, size: float = 12.5) -> QLabel:
    lab = QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(True)
    lab.setStyleSheet(f"color: {color}; {theme.qss_font(theme.font(size))}")
    return lab


def _caption(text: str) -> TextLine:
    return TextLine(text, caption_font(), theme.INK_3, height=20)


def _scroll(inner: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(inner)
    area.setStyleSheet("QScrollArea { background: transparent; }")
    inner.setStyleSheet("background: transparent;")
    return area


class _Rows(QWidget):
    """一列 ItemRow（几十条以内，用普通控件即可）。"""

    def __init__(self) -> None:
        super().__init__()
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(0)
        self.lay.addStretch(1)
        self.rows: list[ItemRow] = []

    def set_rows(self, rows: list[ItemRow]) -> None:
        for r in self.rows:
            # 不 setParent(None)：行可能正在自己的点击处理里（点了就重建列表），
            # 立刻释放会让 Qt 回到已删除的对象；交给事件循环稍后删
            self.lay.removeWidget(r)
            r.hide()
            r.deleteLater()
        self.rows = rows
        for i, r in enumerate(rows):
            self.lay.insertWidget(i, r)


class WordPanel(WritingPanel):
    def __init__(self, page: WritingPage) -> None:
        super().__init__(page)
        self.snap: WordSnapshot | None = None
        self.offline: str | None = None
        self.loading = False
        self.pending: list[str] = []
        self.pending_titles: dict[str, str] = {}
        self.hits: list[PaperHit] = []
        self.applied_autocite: set[str] = set()  # 已写入过的自动建议任务
        self._search_gen = 0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- 头部 ----
        head = QWidget()
        head.setObjectName("word-head")
        head.setStyleSheet(f"#word-head {{ border-bottom: 1px solid {theme.LINE_2}; }}")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(22, 16, 22, 12)
        hl.setSpacing(12)
        hl.addWidget(
            TextLine(
                "Word",
                theme.font(theme.FS_PAGE_TITLE, weight=QFont.Weight.Bold, kind="latin"),
                theme.INK,
                height=30,
            ),
            0,
        )
        self.doc_btn = SelectButton("", "", dot=True, max_width=340)
        self.doc_btn.clicked.connect(self.choose_doc)
        hl.addWidget(self.doc_btn)
        hl.addStretch(1)
        self.style_btn = SelectButton("样式", "")
        self.style_btn.clicked.connect(self.choose_style)
        hl.addWidget(self.style_btn)
        self.refresh_btn = ActionButton("更新编号与参考文献", primary=True)
        self.refresh_btn.clicked.connect(self.refresh_doc)
        hl.addWidget(self.refresh_btn)
        outer.addWidget(head)

        self.body = QStackedWidget()
        outer.addWidget(self.body, 1)

        # ---- Word 不在 ----
        self.offline_view = QWidget()
        ov = QVBoxLayout(self.offline_view)
        ov.setContentsMargins(0, 0, 0, 0)
        ov.addStretch(1)
        self.offline_text = EmptyState()
        self.offline_text.setFixedHeight(90)
        ov.addWidget(self.offline_text)
        row = QHBoxLayout()
        row.addStretch(1)
        self.retry_btn = ActionButton("重新检测")
        self.retry_btn.clicked.connect(self.reload)
        row.addWidget(self.retry_btn)
        row.addStretch(1)
        ov.addLayout(row)
        ov.addStretch(1)
        self.loading_view = EmptyState()
        self.loading_view.set_text("正在连接 Word…")

        # ---- 正常 ----
        self.main = QWidget()
        ml = QHBoxLayout(self.main)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(0)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(22, 16, 22, 12)
        ll.setSpacing(12)
        stats = QHBoxLayout()
        stats.setSpacing(8)
        self.stat_cites = StatCell("处引用")
        self.stat_refs = StatCell("篇文献")
        self.stat_style = StatCell("当前样式")
        self.stat_alerts = StatCell("条提醒")
        for c in (self.stat_cites, self.stat_refs, self.stat_style, self.stat_alerts):
            stats.addWidget(c)
        ll.addLayout(stats)
        self.alert_box = QFrame()
        self.alert_box.setObjectName("word-alerts")
        self.alert_box.setStyleSheet("#word-alerts { background: #FFF6EF; border-radius: 10px; }")
        self.alert_lay = QVBoxLayout(self.alert_box)
        self.alert_lay.setContentsMargins(12, 8, 12, 8)
        self.alert_lay.setSpacing(2)
        ll.addWidget(self.alert_box)
        cap = QHBoxLayout()
        cap.addWidget(_caption("文档里的参考文献"), 1)
        self.move_link = LinkLine("把参考文献表移到光标处")
        self.move_link.clicked.connect(self.move_bibliography)
        cap.addWidget(self.move_link)
        ll.addLayout(cap)
        self.refs = _Rows()
        self.refs_empty = _wrap("文档里还没有本软件插入的引用。在右边检索文献，插入到光标处。")
        ll.addWidget(self.refs_empty)
        ll.addWidget(_scroll(self.refs), 1)
        ml.addWidget(left, 1)

        right = QWidget()
        right.setObjectName("word-right")
        right.setFixedWidth(360)
        right.setStyleSheet(
            f"#word-right {{ background: {theme.PANEL_2}; border-left: 1px solid {theme.LINE_2}; }}"
        )
        rl = QVBoxLayout(right)
        rl.setContentsMargins(22, 16, 22, 12)
        rl.setSpacing(8)
        rl.addWidget(_caption("插入引用"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("标题、作者、关键词，或粘贴 DOI")
        self.search.setFixedHeight(34)
        self.search.textChanged.connect(self._search_later)
        rl.addWidget(self.search)
        self.hit_rows = _Rows()
        rl.addWidget(_scroll(self.hit_rows), 1)
        self.pending_cap = _caption("待插入 · 0")
        rl.addWidget(self.pending_cap)
        self.chips = QWidget()
        self.chip_lay = FlowLayout(self.chips, spacing=6)
        rl.addWidget(self.chips)
        ins = QHBoxLayout()
        ins.setSpacing(10)
        self.insert_btn = ActionButton("插入到光标处", primary=True)
        self.insert_btn.clicked.connect(self.insert_pending)
        ins.addWidget(self.insert_btn)
        self.merge = QCheckBox("与光标前的引用合并")
        self.merge.setChecked(True)
        self.merge.toggled.connect(self._merge_toggled)
        ins.addWidget(self.merge)
        ins.addStretch(1)
        rl.addLayout(ins)
        rl.addSpacing(6)
        rl.addWidget(_caption("更多"))
        self.autocite_btn = ActionButton("自动建议引用位置…")
        self.autocite_btn.clicked.connect(self.open_autocite)
        self.plain_btn = ActionButton("生成纯文本副本…")
        self.plain_btn.clicked.connect(self.plain_copy)
        self.legacy_btn = ActionButton("升级旧文档…")
        self.legacy_btn.clicked.connect(self.upgrade_legacy)
        for b in (self.autocite_btn, self.plain_btn, self.legacy_btn):
            rl.addWidget(b)
        ml.addWidget(right)

        for w in (self.offline_view, self.loading_view, self.main):
            self.body.addWidget(w)
        self.body.setCurrentWidget(self.loading_view)

        self.timer = QTimer(self)
        self.timer.setInterval(POLL_MS)
        self.timer.timeout.connect(self.reload)
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(SEARCH_DELAY_MS)
        self.search_timer.timeout.connect(self.run_search)
        self._update_pending()
        self._set_header_enabled(False)

    # ---- 生命周期 ----

    def on_session(self) -> None:
        self.snap = None
        self.offline = None
        if self.settings is not None:
            v = self.settings.value(MERGE_PREF)
            if v is not None:
                self.merge.setChecked(str(v).lower() == "true")
        if self.isVisible():
            self.reload()

    def on_shown(self) -> None:
        self.timer.start()
        self.reload()

    def on_hidden(self) -> None:
        self.timer.stop()
        self.search_timer.stop()

    def on_window_activated(self) -> None:
        self.reload()

    def _merge_toggled(self, on: bool) -> None:
        if self.settings is not None:
            self.settings.setValue(MERGE_PREF, "true" if on else "false")

    # ---- 状态 ----

    def remembered_doc(self) -> str | None:
        if self.settings is None:
            return None
        v = self.settings.value(DOC_PREF)
        return str(v) if v else None

    def doc_arg(self) -> str | None:
        """传给服务的文档：上次读到的那份；没读到时用记住的（可能已关，服务会报找不到）。"""
        if self.snap is not None:
            return self.snap.current.key
        return self.remembered_doc()

    def reload(self) -> None:
        if self.session is None or self.loading:
            return  # 上一次还没回来就跳过
        ctx = self.session.ctx
        remembered = self.remembered_doc()
        self.loading = True
        if self.snap is None and self.offline is None:
            self.body.setCurrentWidget(self.loading_view)

        def done(snap: object) -> None:
            self.loading = False
            if not isValid(self.body):
                return  # 窗口已关
            assert isinstance(snap, WordSnapshot)
            self.offline = None
            self.fill(snap)

        def fail(e: BaseException) -> None:
            self.loading = False
            if not isValid(self.body):
                return
            reason = offline_reason(e)
            if reason is not None:
                self.show_offline(reason)
            else:
                if self.snap is None:
                    msg = e.message if isinstance(e, PaperNestError) else str(e)
                    self.show_offline(msg)
                self.report_error(e)

        self.run(lambda: load_word(ctx, remembered), done, fail, word=True)

    def show_offline(self, text: str) -> None:
        self.snap = None
        self.offline = text
        self.offline_text.set_text("Word 没有连接", text)
        self.body.setCurrentWidget(self.offline_view)
        self.doc_btn.set_value("未连接")
        self.doc_btn.set_connected(False)
        self.style_btn.set_value("—")
        self._set_header_enabled(False)

    def _set_header_enabled(self, on: bool) -> None:
        for w in (self.doc_btn, self.style_btn, self.refresh_btn):
            w.setEnabled(on)

    def fill(self, snap: WordSnapshot) -> None:
        self.snap = snap
        st = snap.status
        self.doc_btn.set_value(snap.current.name)
        self.doc_btn.set_connected(True)
        self.doc_btn.setToolTip(snap.current.path or "尚未保存的文档")
        shown = st.style or self.session.ctx.library.config.word.default_style
        self.style_btn.set_value(style_name(snap.styles, shown))
        self._set_header_enabled(True)
        alerts = status_alerts(st)
        self.stat_cites.set_value(str(st.citations))
        self.stat_refs.set_value(str(st.references))
        self.stat_style.set_value(style_name(snap.styles, st.style) if st.style else "尚未使用")
        self.stat_alerts.set_value(str(len(alerts)), alert=bool(alerts))
        while self.alert_lay.count():
            item = self.alert_lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        for a in alerts:
            self.alert_lay.addWidget(_wrap(a, theme.NOTE_INK))
        self.alert_box.setVisible(bool(alerts))
        rows: list[ItemRow] = []
        for r in snap.references:
            meta = r.meta if r.in_library else "库里已没有这篇，刷新时保留旧文字"
            row = ItemRow(
                r.title,
                meta,
                number=f"[{r.number}]" if r.number is not None else "",
                trailing=f"{r.count} 处",
                danger=not r.in_library,
            )
            row.clicked.connect(lambda k=r.citekey: self.locate(k))
            rows.append(row)
        self.refs.set_rows(rows)
        self.refs_empty.setVisible(not rows)
        self.legacy_btn.setVisible(st.legacy_citemap)
        self.body.setCurrentWidget(self.main)

    # ---- 头部 ----

    def doc_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.setStyleSheet(menu_stylesheet())
        if self.snap is not None:
            for d in self.snap.documents:
                act = menu.addAction(d.name)
                act.setCheckable(True)
                act.setChecked(d.key == self.snap.current.key)
                act.setToolTip(d.path or "")
                act.triggered.connect(lambda _c=False, k=d.key: self.set_doc(k))
        return menu

    def choose_doc(self) -> None:
        menu = self.doc_menu()
        menu.exec(self.doc_btn.mapToGlobal(QPoint(0, self.doc_btn.height() + 4)))

    def set_doc(self, key: str) -> None:
        if self.settings is not None:
            self.settings.setValue(DOC_PREF, key)
        self.snap = None
        self.reload()

    def style_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.setStyleSheet(menu_stylesheet())
        if self.snap is not None:
            cur = self.snap.status.style
            for s in self.snap.styles:
                act = menu.addAction(s.name)
                act.setCheckable(True)
                act.setChecked(s.id == cur)
                act.triggered.connect(lambda _c=False, sid=s.id: self.set_style(sid))
        return menu

    def choose_style(self) -> None:
        menu = self.style_menu()
        b = self.style_btn
        menu.exec(b.mapToGlobal(QPoint(b.width() - menu.sizeHint().width(), b.height() + 4)))

    def set_style(self, style_id: str) -> None:
        if self.session is None:
            return
        if self.settings is not None:
            self.settings.setValue(STYLE_PREF, style_id)  # 文献页"复制引用"用它
        ctx = self.session.ctx
        doc = self.doc_arg()

        def done(res: object) -> None:
            assert isinstance(res, word.RefreshResult)
            name = style_name(self.snap.styles if self.snap else [], style_id)
            self._after_write(f"已换成 {name}，{res.citations} 处引用已更新", res.warnings)

        self.run(lambda: word.set_style(ctx, doc, style_id), done, word=True)

    def refresh_doc(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        doc = self.doc_arg()

        def done(res: object) -> None:
            assert isinstance(res, word.RefreshResult)
            self._after_write(
                f"已更新：{res.citations} 处引用、{res.references} 篇文献", res.warnings
            )

        self.run(lambda: word.refresh_document(ctx, doc), done, word=True)

    def move_bibliography(self) -> None:
        if self.session is None or self.snap is None:
            return
        ctx = self.session.ctx
        doc = self.doc_arg()

        def done(res: object) -> None:
            assert isinstance(res, word.RefreshResult)
            self._after_write("参考文献表已移到光标处", res.warnings)

        self.run(lambda: word.move_bibliography_here(ctx, doc), done, word=True)

    def _after_write(self, text: str, warnings: list[str]) -> None:
        extra = [w for w in warnings if w]
        self.notify("；".join([text, *extra]))
        self.reload()

    def locate(self, citekey: str) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        doc = self.doc_arg()

        def done(found: object) -> None:
            if not found:
                self.notify("文档里没找到这篇的引用（可能刚被删掉），已重新读取")
                self.reload()

        self.run(lambda: word.select_citation(ctx, doc, citekey), done, word=True)

    # ---- 插入引用 ----

    def _search_later(self, _text: str) -> None:
        self.search_timer.start()

    def run_search(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        text = self.search.text()
        self._search_gen += 1
        gen = self._search_gen

        def done(hits: object) -> None:
            if gen != self._search_gen or not isValid(self.hit_rows):
                return  # 过期的结果，或窗口已关
            assert isinstance(hits, list)
            self.hits = hits
            self._show_hits()

        self.run(lambda: search_papers(ctx, text), done)

    def _show_hits(self) -> None:
        rows: list[ItemRow] = []
        full = len(self.pending) >= MAX_CITE_KEYS
        for h in self.hits:
            added = h.citekey in self.pending
            row = ItemRow(h.title, h.meta, trailing="已加入" if added else "")
            row.set_state(selected=added, dimmed=full and not added)
            row.clicked.connect(lambda hit=h: self.toggle_pending(hit))
            rows.append(row)
        self.hit_rows.set_rows(rows)

    def toggle_pending(self, hit: PaperHit) -> None:
        if hit.citekey in self.pending:
            self.remove_pending(hit.citekey)
            return
        if len(self.pending) >= MAX_CITE_KEYS:
            self.notify(f"一处最多插入 {MAX_CITE_KEYS} 篇")
            return
        self.pending.append(hit.citekey)
        self.pending_titles[hit.citekey] = hit.title
        self._update_pending()

    def remove_pending(self, citekey: str) -> None:
        if citekey in self.pending:
            self.pending.remove(citekey)
        self._update_pending()

    def _update_pending(self) -> None:
        while self.chip_lay.count():
            item = self.chip_lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.hide()
                w.deleteLater()  # 可能正在自己的 × 点击处理里：稍后删
        for k in self.pending:
            chip = TagChip(k, PENDING_STYLE, removable=True)
            chip.setToolTip(self.pending_titles.get(k, k))
            chip.removed.connect(self.remove_pending)
            self.chip_lay.addWidget(chip)
        self.chip_lay.invalidate()
        self.chips.setVisible(bool(self.pending))
        self.pending_cap.set_text(f"待插入 · {len(self.pending)}")
        self.insert_btn.setEnabled(bool(self.pending))
        self._show_hits()

    def insert_pending(self) -> None:
        if self.session is None or not self.pending:
            return
        ctx = self.session.ctx
        doc = self.doc_arg()
        keys = list(self.pending)
        merge = self.merge.isChecked()

        def done(res: object) -> None:
            assert isinstance(res, word.InsertResult)
            self.pending.clear()
            self._update_pending()
            self._after_write(f"已插入 {res.rendered_text}，参考文献已更新", res.refresh.warnings)

        self.run(
            lambda: word.insert_citation(ctx, doc, keys, merge_adjacent=merge), done, word=True
        )

    # ---- 更多 ----

    def open_autocite(self) -> None:
        if self.session is None:
            return
        from papernest.interfaces.gui.dialogs.autocite import AutociteDialog

        dlg = AutociteDialog(self, parent=self)
        dlg.exec()
        self.reload()

    def plain_copy(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        doc = self.doc_arg()

        def planned(plan: object) -> None:
            assert isinstance(plan, word.PlainCopyPlan)
            if not self.confirm_plain(plan):
                return

            def done(res: object) -> None:
                assert isinstance(res, word.PlainCopyResult)
                self.show_plain_result(res, plan.doc_key)

            self.run(lambda: word.apply_plain_copy(ctx, plan), done, word=True)

        self.run(lambda: word.plan_plain_copy(ctx, doc), planned, word=True)

    def confirm_plain(self, plan: Any) -> bool:
        """预览：各类计数与副本路径；测试里替换。"""
        c = plan.counts
        fields = sum(c.fields.values())
        notes = [
            f"本软件的引用 {c.cites} 处、参考文献表 {c.bibliographies} 个转成普通文字；",
            f"其他文献软件的引文域 {fields} 个转成普通文字；其他域 {c.other_fields} 个不动。",
            "原文档不改动；副本生成后会在 Word 里打开。",
        ]
        dlg = PlanDialog(
            "生成纯文本副本",
            f"把「{plan.doc_name}」另存为纯文本引用的副本：",
            [plan.copy_path],
            1,
            ok_text="生成副本",
            notes=notes,
            parent=self,
        )
        return dlg.exec() == PlanDialog.DialogCode.Accepted

    def show_plain_result(self, res: Any, doc_key: str) -> None:
        """结果：路径、复制路径、打开所在文件夹；测试里替换。"""
        from PySide6.QtWidgets import QApplication, QMessageBox

        box = QMessageBox(self)
        box.setWindowTitle("纯文本副本")
        box.setText(f"副本已生成并在 Word 里打开：\n{res.path}")
        if res.warnings:
            box.setInformativeText("；".join(res.warnings))
        copy = box.addButton("复制路径", QMessageBox.ButtonRole.ActionRole)
        reveal = box.addButton("打开所在文件夹", QMessageBox.ButtonRole.ActionRole)
        box.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is copy:
            QApplication.clipboard().setText(res.path)
        elif box.clickedButton() is reveal and self.session is not None:
            ctx = self.session.ctx
            self.run(lambda: word.reveal_document_folder(ctx, doc_key), lambda _r: None, word=True)

    def upgrade_legacy(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        doc = self.doc_arg()

        def planned(plan: object) -> None:
            assert isinstance(plan, word.LegacyPlan)
            if not self.confirm_legacy(plan):
                return

            def done(res: object) -> None:
                assert isinstance(res, word.LegacyApplyResult)
                notes = [res.hint] if res.hint else []
                if res.not_replaced:
                    notes.insert(0, f"{len(res.not_replaced)} 处没找到，原样保留")
                self._after_write(f"已把 {res.converted} 处旧标记换成引用", notes)

            self.run(lambda: word.apply_upgrade_legacy(ctx, plan), done, word=True)

        self.run(lambda: word.plan_upgrade_legacy(ctx, doc), planned, word=True)

    def confirm_legacy(self, plan: Any) -> bool:
        """预览：可转换数、未知标记、旧参考文献前 3 段；测试里替换。"""
        notes = [f"转换后的样式：{plan.target_style}"]
        if plan.note:
            notes.append(plan.note)
        unknown = [*plan.unknown_markers, *plan.missing_markers]
        if unknown:
            heads = "；".join(f"{m.marker}（{m.paragraph}）" for m in unknown[:5])
            notes.append(f"{len(unknown)} 处标记不转换，原样保留：{heads}")
        if plan.references_preview:
            notes.append(
                "旧参考文献小节将换成参考文献表，开头：" + " / ".join(plan.references_preview[:3])
            )
        notes.extend(plan.warnings)
        dlg = PlanDialog(
            "升级旧文档",
            f"把 {len(plan.markers)} 处旧的 [n] 标记换成引用？",
            [m.marker for m in plan.markers[:20]],
            len(plan.markers),
            ok_text="升级",
            notes=notes,
            parent=self,
        )
        return dlg.exec() == PlanDialog.DialogCode.Accepted
