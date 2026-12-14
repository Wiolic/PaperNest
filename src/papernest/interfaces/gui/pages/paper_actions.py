"""文献页与收件页共用的"一篇文献的详情与编辑"（规格 10c 第 5.2 节第 3 段约定、第 5.3 节）。

打星、标签、研究笔记排进一条串行队列（单线程池），每件先 plan 再 apply，按点击顺序落盘；
界面先乐观更新，队列空了交给页面的 `after_edits` 统一刷新。按钮行与"更多"菜单也在这里。
子类建好 `self.detail`（DetailPanel）后调 `connect_detail()`，并实现几个钩子。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, Signal
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu, QMessageBox, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.dialogs.tag_picker import TagPicker
from papernest.interfaces.gui.dialogs.tags import PlanDialog, menu_stylesheet
from papernest.interfaces.gui.library_data import TagInfo, find_rewrite_review
from papernest.interfaces.gui.pages.base import Page
from papernest.interfaces.gui.widgets.detail import DetailPanel
from papernest.interfaces.gui.worker import run_in_thread, serial_pool
from papernest.services import acquire_wanted, attach, maintenance, papers, review, word
from papernest.services.knowledge_ops import RegenPreview, preview_regenerate
from papernest.services.maintenance import DeletePlan, DeleteResult
from papernest.services.paper_edit import (
    PaperEdit,
    PaperEditResult,
    apply_clear_note_basis,
    apply_edit_paper,
    plan_clear_note_basis,
    plan_edit_paper,
)
from papernest.services.papers import PaperSelection
from papernest.services.regenerate import RegenParams


class PaperDetailPage(Page):
    detail: DetailPanel
    open_review = Signal(str)  # 审核条目 id：切到收件页并选中它（按全文重写）

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._edit_pool = serial_pool(self)  # 单篇编辑按点击顺序落盘
        self._word_pool = serial_pool(self)  # Word 的 COM 调用只在这一条线程上
        self.pending_edits = 0
        self._refresh_after_edit = False
        self._tags_dirty = False
        self.picker: TagPicker | None = None

    def connect_detail(self) -> None:
        d = self.detail
        d.paper_link.connect(self.locate)
        d.rating_changed.connect(self.set_rating)
        d.tag_removed.connect(self.remove_tag)
        d.add_tag_clicked.connect(self.open_tag_picker)
        d.note_save.connect(self.save_note)
        d.action.connect(self.do_action)

    # ---- 钩子（子类实现） ----

    def detail_is_open(self) -> bool:
        return self.detail.isVisible()

    def tag_infos(self) -> list[TagInfo]:
        return []

    def tag_lookup(self) -> theme.TagStyleLookup:
        return theme.tag_styler({})

    def after_edits(self, citekey: str, tags_dirty: bool) -> None:
        """编辑队列空了：重读列表、标签篇数、详情。"""

    def locate(self, citekey: str) -> None:
        """笔记里的 [[citekey]] 与"相关文献"：打开那篇。"""

    def after_trash(self, res: DeleteResult) -> None:
        """移到回收区之后：关详情、重读。"""

    # ---- 工作线程 ----

    def report_error(self, e: BaseException) -> None:
        w = self.window()
        show = getattr(w, "show_error", None)
        if callable(show):
            show(e)

    def _run(
        self,
        fn: Callable[[], Any],
        done: Callable[[Any], None],
        error: Callable[[BaseException], None] | None = None,
    ) -> None:
        run_in_thread(fn, done, error or self.report_error)

    # ---- 编辑：打星、标签、研究笔记（第 3 段） ----

    def edit_paper(
        self,
        citekey: str,
        edit: PaperEdit,
        *,
        on_done: Callable[[PaperEditResult], None] | None = None,
        on_fail: Callable[[BaseException], None] | None = None,
    ) -> None:
        """排进串行队列：先 plan，有改动才 apply。队列空了再统一刷新列表、侧栏与详情。"""
        if self.session is None:
            return
        ctx = self.session.ctx

        def work() -> PaperEditResult:
            plan = plan_edit_paper(ctx, citekey, edit)
            if not plan.changed:
                return PaperEditResult(
                    citekey=citekey, changed=[], new_tags=[], warnings=plan.warnings
                )
            return apply_edit_paper(ctx, citekey, edit)

        def done(res: object) -> None:
            assert isinstance(res, PaperEditResult)
            self.pending_edits -= 1
            if res.changed:
                self._refresh_after_edit = True
                if "tags" in res.changed:
                    self._tags_dirty = True
            if on_done is not None:
                on_done(res)
            self._maybe_refresh(citekey)

        def fail(e: BaseException) -> None:
            self.pending_edits -= 1
            self._refresh_after_edit = True  # 重读，撤掉乐观更新
            self.report_error(e)
            if on_fail is not None:
                on_fail(e)
            self._maybe_refresh(citekey)

        self.pending_edits += 1
        run_in_thread(work, done, fail, pool=self._edit_pool)

    def _maybe_refresh(self, citekey: str) -> None:
        if self.pending_edits > 0 or not self._refresh_after_edit:
            return
        self._refresh_after_edit = False
        tags_dirty = self._tags_dirty
        self._tags_dirty = False
        self.after_edits(citekey, tags_dirty)

    def edits_idle(self) -> bool:
        return self.pending_edits == 0

    def set_rating(self, n: int) -> None:
        ck = self.detail.citekey
        if ck:
            self.edit_paper(ck, PaperEdit(rating=n))

    def set_tags(self, tags: list[str]) -> None:
        ck = self.detail.citekey
        if not ck:
            return
        self.detail.set_tags(tags)
        self.edit_paper(ck, PaperEdit(tags=list(tags)))

    def add_tag(self, name: str) -> None:
        name = name.strip()
        cur = self.detail.tags()
        if name and name.casefold() not in {t.casefold() for t in cur}:
            self.set_tags([*cur, name])

    def remove_tag(self, name: str) -> None:
        cur = self.detail.tags()
        if name in cur:
            self.set_tags([t for t in cur if t != name])

    def remove_last_tag(self) -> None:
        cur = self.detail.tags()
        if cur:
            self.set_tags(cur[:-1])

    def open_tag_picker(self) -> None:
        if not self.detail_is_open() or self.detail.data is None or self.detail.note.is_editing():
            return
        if self.picker is not None:
            self.picker.edit.setFocus()
            return
        picker = TagPicker(self.tag_infos(), self.tag_lookup(), self.detail.tags(), self)
        picker.add.connect(self.add_tag)
        picker.remove_last.connect(self.remove_last_tag)
        picker.closed.connect(self._picker_closed)
        self.picker = picker
        chip = self.detail.add_chip
        chip.set_on(True)
        picker.popup_at(chip.mapToGlobal(QPoint(0, chip.height() + 4)))

    def _picker_closed(self) -> None:
        self.picker = None
        if self.detail._add_chip is not None:
            self.detail.add_chip.set_on(False)

    def save_note(self, text: str) -> None:
        ck = self.detail.citekey
        if not ck:
            return
        note = self.detail.note

        def ok(res: PaperEditResult) -> None:
            if self.detail.citekey == ck:
                note.save_finished(True)
                note.show_warnings(res.warnings)

        def bad(_e: BaseException) -> None:
            if self.detail.citekey == ck:
                note.save_finished(False)

        self.edit_paper(ck, PaperEdit(research_note=text), on_done=ok, on_fail=bad)

    def _leave_note(self) -> None:
        """离开正在编辑的研究笔记：有改动先问"保存 / 放弃"。"""
        note = self.detail.note
        if not note.is_editing():
            return
        ck = self.detail.citekey
        if note.is_dirty() and ck and self.ask_save_note():
            self.edit_paper(ck, PaperEdit(research_note=note.editor_text()))
        note.reset()

    def ask_save_note(self) -> bool:
        """研究笔记有未保存的修改：返回 True 保存、False 放弃。测试里替换。"""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("研究笔记")
        box.setText("研究笔记有未保存的修改。")
        save = box.addButton("保存", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("放弃", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(save)
        box.exec()
        return box.clickedButton() is save

    # ---- 按钮行与"更多" ----

    def notify(self, text: str) -> None:
        w = self.window()
        show = getattr(w, "show_notice", None)
        if callable(show):
            show(text)

    def do_action(self, key: str) -> None:
        ck = self.detail.citekey
        if not ck or self.session is None:
            return
        ctx = self.session.ctx
        d = self.detail.data
        if key == "pdf":
            self._run(lambda: papers.open_file(ctx, ck, "pdf"), lambda _r: None)
        elif key == "si":
            if d is not None and d.si_count > 1:
                self._si_menu(ck, d.si_names)
            else:
                self.open_si(ck, 1)
        elif key == "copy":
            self.copy_text(ck)
            self.detail.btn_copy.flash("已复制")
        elif key == "word":
            self.insert_to_word(ck)
        elif key == "find":
            self.find_pdf(ck)
        elif key == "attach":
            self.attach_pdf(ck)
        elif key == "rewrite":
            self.rewrite_note(ck)
        elif key == "more":
            menu = self.build_more_menu(ck)
            menu.exec(self.more_menu_pos(menu))

    def more_menu_pos(self, menu: QMenu) -> QPoint:
        """ "更多"在详情右上方：菜单右边与按钮右边对齐，免得伸出窗口。"""
        b = self.detail.btn_more
        return b.mapToGlobal(QPoint(b.width() - menu.sizeHint().width(), b.height() + 4))

    def open_si(self, citekey: str, n: int) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        self._run(lambda: papers.open_file(ctx, citekey, "si", n), lambda _r: None)

    def _si_menu(self, citekey: str, names: list[str]) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(menu_stylesheet())
        for i, name in enumerate(names, 1):
            menu.addAction(name).triggered.connect(lambda _c=False, n=i: self.open_si(citekey, n))
        b = self.detail.btn_si
        menu.exec(b.mapToGlobal(QPoint(0, b.height() + 4)))

    def copy_text(self, text: str) -> None:
        QApplication.clipboard().setText(text)

    def insert_to_word(self, citekey: str) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx

        def done(res: object) -> None:
            assert isinstance(res, word.InsertResult)
            self.detail.btn_word.flash("已插入")
            if res.refresh.warnings:
                self.notify("；".join(res.refresh.warnings))

        run_in_thread(
            lambda: word.insert_citation(ctx, None, [citekey], merge_adjacent=True),
            done,
            self.report_error,
            pool=self._word_pool,
        )

    def build_more_menu(self, citekey: str) -> QMenu:
        menu = QMenu(self)
        menu.setStyleSheet(menu_stylesheet())
        menu.addAction("在资源管理器中显示").triggered.connect(lambda: self.reveal(citekey))
        menu.addAction("复制引用").triggered.connect(lambda: self.copy_reference(citekey))
        menu.addAction("重新生成笔记…").triggered.connect(lambda: self.regenerate(citekey))
        if self.detail.data is not None and self.detail.data.note_basis:
            menu.addAction("去掉“仅据摘要”标记…").triggered.connect(
                lambda: self.clear_basis(citekey)
            )
        related = self.detail.data.related if self.detail.data is not None else []
        sub = menu.addMenu("相关文献")
        sub.setStyleSheet(menu_stylesheet())
        for ck in related:
            sub.addAction(ck).triggered.connect(lambda _c=False, k=ck: self.locate(k))
        sub.setEnabled(bool(related))
        if not related:
            sub.setTitle("相关文献（无）")
        menu.addSeparator()
        menu.addAction("移到回收区…").triggered.connect(lambda: self.trash(citekey))
        return menu

    def reveal(self, citekey: str) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        self._run(lambda: papers.reveal_paper(ctx, citekey), lambda _r: None)

    def copy_reference(self, citekey: str) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx

        def done(text: object) -> None:
            assert isinstance(text, str)
            self.copy_text(text)
            self.detail.btn_more.flash("已复制引用")

        chosen = self.reference_style()

        def work() -> str:
            # 写作页所选样式（QSettings）；没有或已不在样式列表时退回库配置的默认样式
            ok = {s.id for s in word.list_word_styles(ctx) if s.available}
            return word.format_reference(ctx, citekey, chosen if chosen in ok else None)

        self._run(work, done)

    def reference_style(self) -> str | None:
        """写作页样式下拉最后选的样式（第 3 段待决 1 的裁决）。"""
        settings = getattr(self, "settings", None)
        if settings is None:
            return None
        value = settings.value("writing/style")
        return str(value) if value else None

    # ---- 只有题录的条目（规格 10e 第 8 节） ----

    def find_pdf(self, citekey: str) -> None:
        """加入待下载（citekey 预填），下好后自动挂回这一篇。"""
        if self.session is None:
            return
        ctx = self.session.ctx

        def done(res: object) -> None:
            assert isinstance(res, acquire_wanted.WantedAddResult)
            if res.added:
                self.notify("已加入待下载；到收件的“待下载”里点“协助下载”，下好后自动挂回这一篇")
            else:
                why = "；".join(s.detail or s.reason for s in res.skipped) or "没有加入"
                self.notify(f"没有加入待下载：{why}")

        self._run(lambda: acquire_wanted.wanted_for_paper(ctx, citekey), done)

    def choose_pdf(self) -> Path | None:
        """选一份本机 PDF；测试里替换。"""
        name, _f = QFileDialog.getOpenFileName(self, "选择要挂上的 PDF", "", "PDF (*.pdf)")
        return Path(name) if name else None

    def attach_pdf(self, citekey: str) -> None:
        """选文件 → 预览 → 确认 → 挂上；笔记不是全文笔记时就地问"现在按全文重写吗"。"""
        if self.session is None:
            return
        ctx = self.session.ctx
        path = self.choose_pdf()
        if path is None:
            return

        def planned(plan: object) -> None:
            assert isinstance(plan, attach.AttachPlan)
            if not self.confirm_attach(plan):
                return
            self._run(lambda: attach.apply_attach_pdf(ctx, plan), applied)

        def applied(res: object) -> None:
            assert isinstance(res, attach.AttachResult)
            self.notify("已附上 PDF，原文件保留在原处")
            self.after_edits(citekey, False)
            if res.review_id and self.ask_rewrite_now(citekey):
                self.rewrite_note(citekey, res.review_id)

        self._run(lambda: attach.plan_attach_pdf(ctx, citekey, path), planned)

    def confirm_attach(self, plan: attach.AttachPlan) -> bool:
        """预览后确认；测试里替换。"""
        notes = [w.message for w in plan.warnings]
        notes.append("文件会复制到库里，你选的原文件不动。")
        dlg = PlanDialog(
            "附上 PDF",
            f"把「{plan.pdf_name}」（{plan.pages} 页）挂到「{plan.citekey}」？",
            [],
            1,
            ok_text="挂上",
            notes=notes,
            parent=self,
        )
        return dlg.exec() == PlanDialog.DialogCode.Accepted

    def ask_rewrite_now(self, citekey: str) -> bool:
        """挂上 PDF 后：笔记目前不是按全文写的。返回 True = 重写。测试里替换。"""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("按全文重写笔记")
        box.setText("现在按全文重写笔记吗？")
        box.setInformativeText("会调用 LLM；研究笔记、星级与标签保留。选“先不”可以稍后再做。")
        yes = box.addButton("重写", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("先不", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(yes)
        box.exec()
        return box.clickedButton() is yes

    def rewrite_note(self, citekey: str, review_id: str | None = None) -> None:
        """ "按全文重写笔记"：有开着的 fulltext_rewrite 审核就提交它的"重写"决定（或去收件里看）；
        没有就直接按全文重新生成（先确认）。"""
        if self.session is None:
            return
        session = self.session
        ctx = session.ctx

        def found(rid: object) -> None:
            if rid is None:
                self.regenerate(citekey)
                return
            assert isinstance(rid, str)
            if review_id is not None:  # 刚挂上时用户已在对话框里选了"重写"：直接提交
                self._run(
                    lambda: review.resolve(
                        ctx, rid, {"action": "rewrite"}, "user:gui", runner=session.runner
                    ),
                    lambda _r: self.notify("已开始按全文重写笔记，进度见左下角任务卡"),
                )
            else:
                self.open_review.emit(rid)

        if review_id is not None:
            found(review_id)
            return
        self._run(lambda: find_rewrite_review(ctx, citekey), found)

    def clear_basis(self, citekey: str) -> None:
        """去掉"仅据摘要"标记：先确认。"""
        if self.session is None:
            return
        ctx = self.session.ctx

        def planned(plan: object) -> None:
            if not getattr(plan, "changed", False):
                self.notify("这一篇没有“仅据摘要”标记")
                return
            if not self.confirm_clear_basis(citekey):
                return
            self._run(lambda: apply_clear_note_basis(ctx, citekey), done)

        def done(_r: object) -> None:
            self.notify("已去掉标记")
            self.after_edits(citekey, False)

        self._run(lambda: plan_clear_note_basis(ctx, citekey), planned)

    def confirm_clear_basis(self, citekey: str) -> bool:
        """测试里替换。"""
        dlg = PlanDialog(
            "去掉“仅据摘要”标记",
            f"去掉「{citekey}」的笔记来历标记？",
            [],
            1,
            ok_text="去掉标记",
            notes=["只在你已经读过全文、笔记也改好之后用。笔记正文不会改动。"],
            parent=self,
        )
        return dlg.exec() == PlanDialog.DialogCode.Accepted

    def regenerate(self, citekey: str) -> None:
        if self.session is None:
            return
        session = self.session
        ctx = session.ctx
        params = RegenParams(
            selection=PaperSelection(citekeys=[citekey]), include_read=True, force=True, limit=1
        )

        def planned(prev: object) -> None:
            assert isinstance(prev, RegenPreview)
            if not prev.plan.targets:
                why = "；".join(s.detail or s.reason for s in prev.plan.skipped) or "没有可用的正文"
                self.notify(f"不能重新生成：{why}")
                return
            if not self.confirm_regenerate(citekey, prev):
                return
            payload = params.model_dump(mode="json")
            self._run(
                lambda: session.runner.submit("regenerate", payload),
                lambda _id: self.notify("已开始重新生成笔记，进度见左下角任务卡"),
            )

        self._run(lambda: preview_regenerate(ctx, params), planned)

    def confirm_regenerate(self, citekey: str, prev: RegenPreview) -> bool:
        """预览后确认；测试里替换。"""
        t = prev.plan.targets[0]
        src = {
            "text": "已有的正文缓存",
            "abstract": "题录里的摘要（没有全文，只写简版）",
        }.get(t.text_source, "从 PDF 重新抽正文")
        notes = [
            f"预计调用 LLM {prev.estimated_calls} 次；正文来源：{src}。",
            "研究笔记、星级与标签会保留；其余小节按新结果覆盖。",
        ]
        if prev.notice:
            notes.append(prev.notice)
        dlg = PlanDialog(
            "重新生成笔记",
            f"重新生成「{citekey}」的笔记？",
            [],
            1,
            ok_text="开始",
            notes=notes,
            parent=self,
        )
        return dlg.exec() == PlanDialog.DialogCode.Accepted

    def trash(self, citekey: str) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx

        def planned(plan: object) -> None:
            assert isinstance(plan, DeletePlan)
            if not self.confirm_trash(plan):
                return
            self._run(lambda: maintenance.apply_delete(ctx, plan, confirm=True), self._trashed)

        self._run(lambda: maintenance.plan_delete(ctx, [citekey]), planned)

    def confirm_trash(self, plan: DeletePlan) -> bool:
        """预览后确认；测试里替换。"""
        files = [f for it in plan.items for f in it.files]
        notes = ["移到库里的回收区，可在设置 → 维护里恢复。"]
        if plan.related_edits:
            notes.append(f"另有 {len(plan.related_edits)} 篇笔记的相关文献里会去掉它。")
        for ck, refs in plan.topic_refs.items():
            notes.append(f"{ck} 仍被 {len(refs)} 个综述文件引用（不改动）。")
        dlg = PlanDialog(
            "移到回收区",
            f"把「{plan.citekeys[0]}」移到回收区，共 {len(files)} 个文件。",
            files,
            len(files),
            ok_text="移到回收区",
            danger=True,
            notes=notes,
            parent=self,
        )
        return dlg.exec() == PlanDialog.DialogCode.Accepted

    def _trashed(self, res: object) -> None:
        assert isinstance(res, DeleteResult)
        self.after_trash(res)
        self.notify(f"已移到回收区：{'、'.join(res.deleted)}")
