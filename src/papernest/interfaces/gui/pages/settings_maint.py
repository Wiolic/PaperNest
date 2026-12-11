"""设置 → 维护、用量（第 6 段约定）。

改库的操作（规范化表征方法、改期刊缩写、回收区恢复、导出到文件夹）都先 plan 看预览再 apply；
导出完成后给"打开所在文件夹"（工作线程里 `ctx.opener`）。维护改了库后发 `library_changed`。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.dialogs.tags import PlanDialog
from papernest.interfaces.gui.pages.settings import SettingsPage, SettingsPanel
from papernest.interfaces.gui.settings_data import (
    USAGE_RANGES,
    group_issues,
    issue_text,
    operation_label,
    split_csv,
    trash_summary,
    trash_time,
    usage_rows,
    usage_since,
)
from papernest.interfaces.gui.widgets.buttons import ActionButton
from papernest.interfaces.gui.widgets.chips import FilterChip
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.settings import SettingsCard, Toggle, note_label
from papernest.services import doctor, exports, papers
from papernest.services import maintenance as mt
from papernest.services import settings as svc
from papernest.services.doctor import DoctorReport
from papernest.services.export_ops import ExportKind, ExportRequest, run_export
from papernest.services.exports import ExportFolderPlan
from papernest.services.papers import PaperSelection

EXPORT_KINDS: tuple[tuple[str, str], ...] = (
    ("bib", "BibTeX（.bib）"),
    ("ris", "RIS（EndNote）"),
    ("xlsx", "Excel 总表（.xlsx）"),
    ("folder", "复制到文件夹（笔记 + PDF）"),
)
_SEV_COLOR = {"error": theme.DANGER, "warning": "#7F6420", "info": theme.INK_2}


def _table(columns: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(columns))
    t.setHorizontalHeaderLabels(columns)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.verticalHeader().setVisible(False)
    t.setFrameShape(QFrame.Shape.NoFrame)
    t.setWordWrap(False)
    t.horizontalHeader().setStretchLastSection(True)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    t.setStyleSheet(
        f"QTableWidget {{ background: {theme.CARD}; border: 1px solid {theme.LINE_2};"
        f" border-radius: 9px; }}"
    )
    return t


def _fill(t: QTableWidget, rows: list[list[str]]) -> None:
    t.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, v in enumerate(row):
            item = QTableWidgetItem(v)
            item.setToolTip(v)
            t.setItem(r, c, item)
    t.resizeColumnsToContents()
    h = t.horizontalHeader().height() + sum(t.rowHeight(i) for i in range(len(rows))) + 4
    t.setFixedHeight(max(80, min(h, 320)))


def _row(*widgets: QWidget, stretch: bool = True) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(8)
    for w in widgets:
        lay.addWidget(w)
    if stretch:
        lay.addStretch(1)
    return lay


class MaintenancePanel(SettingsPanel):
    def __init__(self, page: SettingsPage) -> None:
        super().__init__(page)
        self.report: DoctorReport | None = None
        self.trash: list[mt.TrashEntry] = []
        self.last_export_dir: Path | None = None
        body = self.build_frame("维护")
        self.sub_line.set_text("改库的操作都先预览，确认后才执行；删掉的东西在回收区里可恢复")

        # 体检
        doc = SettingsCard("体检", "检查笔记、文件、索引与词表是否一致。")
        self.doctor_btn = ActionButton("运行体检", primary=True)
        self.doctor_btn.clicked.connect(self.run_doctor)
        self.show_all = Toggle(False)
        self.show_all.toggled.connect(lambda _on: self._show_report())
        doc.body_layout.addLayout(
            _row(
                self.doctor_btn,
                TextLine("显示全部（含提示）", theme.font(12.5), theme.INK_2, height=24),
                self.show_all,
            )
        )
        self.doctor_summary = TextLine("", theme.font(13), theme.INK_2, height=22)
        doc.body_layout.addWidget(self.doctor_summary)
        self.issue_box = QVBoxLayout()
        self.issue_box.setSpacing(4)
        doc.body_layout.addLayout(self.issue_box)
        body.addWidget(doc)

        # 索引
        idx = SettingsCard("索引", "索引可随时从笔记重建，不动笔记与文件。")
        self.rebuild_btn = ActionButton("重建索引")
        self.rebuild_btn.clicked.connect(self.rebuild)
        self.rebuild_result = TextLine("", theme.font(13), theme.INK_2, height=24)
        idx.body_layout.addLayout(_row(self.rebuild_btn, self.rebuild_result))
        body.addWidget(idx)

        # 规范化表征方法与改期刊缩写
        fix = SettingsCard("规范写法")
        self.normalize_btn = ActionButton("规范化表征方法…")
        self.normalize_btn.clicked.connect(self.normalize)
        fix.body_layout.addLayout(
            _row(
                self.normalize_btn,
                TextLine(
                    "按词表把全库笔记里的表征方法改成规范写法",
                    theme.font(12.5),
                    theme.INK_3,
                    height=24,
                ),
            )
        )
        self.abbr_old = QLineEdit()
        self.abbr_new = QLineEdit()
        for e, ph in ((self.abbr_old, "原缩写，如 JMS"), (self.abbr_new, "新缩写，如 JMembrSci")):
            e.setFixedHeight(32)
            e.setFixedWidth(180)
            e.setPlaceholderText(ph)
        self.abbr_btn = ActionButton("改期刊缩写…")
        self.abbr_btn.clicked.connect(self.rename_abbr)
        fix.body_layout.addLayout(
            _row(
                self.abbr_old,
                TextLine("→", theme.font(13), theme.INK_3, height=24),
                self.abbr_new,
                self.abbr_btn,
            )
        )
        fix.body_layout.addWidget(
            note_label("改缩写会连带改 citekey 与文件名，预览里能看到全部改动。", theme.INK_3, 12)
        )
        body.addWidget(fix)

        # 回收区
        tr = SettingsCard("回收区", "删除、合并、改名等操作挪走的文件都在这里。")
        self.trash_table = _table(["时间", "来源操作", "内容"])
        self.trash_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.trash_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.trash_table.itemSelectionChanged.connect(self._sync_trash)
        tr.body_layout.addWidget(self.trash_table)
        self.trash_empty = TextLine("回收区是空的", theme.font(13), theme.INK_3, height=24)
        tr.body_layout.addWidget(self.trash_empty)
        self.restore_btn = ActionButton("恢复…")
        self.restore_btn.clicked.connect(self.restore_selected)
        self.trash_reload = ActionButton("刷新")
        self.trash_reload.clicked.connect(self.load_trash)
        tr.body_layout.addLayout(_row(self.restore_btn, self.trash_reload))
        body.addWidget(tr)

        # 导出
        ex = SettingsCard(
            "导出",
            "BibTeX、RIS、Excel 放在库的 exports 文件夹里；标签留空为全库。"
            "复制到文件夹必须填标签（防止误把全库复制出去）。",
        )
        self.export_kind = QComboBox()
        self.export_kind.setFixedHeight(32)
        for k, label in EXPORT_KINDS:
            self.export_kind.addItem(label, k)
        self.export_btn = ActionButton("导出", primary=True)
        self.export_btn.clicked.connect(self.export)
        self.reveal_btn = ActionButton("打开所在文件夹")
        self.reveal_btn.clicked.connect(self.reveal_export)
        self.reveal_btn.setEnabled(False)
        self.export_tags = QLineEdit()
        self.export_tags.setFixedHeight(32)
        self.export_tags.setFixedWidth(220)
        self.export_tags.setPlaceholderText("标签，逗号分隔（可空）")
        ex.body_layout.addLayout(
            _row(self.export_kind, self.export_tags, self.export_btn, self.reveal_btn)
        )
        self.export_result = note_label("", theme.INK_2, 12.5)
        ex.body_layout.addWidget(self.export_result)
        body.addWidget(ex)
        body.addStretch(1)
        self._sync_trash()

    @property
    def ctx(self) -> Any:
        return self.session.ctx

    def load(self) -> None:
        self.load_trash()

    def changed_library(self) -> None:
        self.page.library_changed.emit()

    # ---- 预览确认（测试里替换） ----

    def confirm_plan(
        self,
        title: str,
        summary: str,
        items: list[str],
        *,
        notes: list[str] | None = None,
        ok_text: str = "执行",
        blocked: bool = False,
    ) -> bool:
        dlg = PlanDialog(
            title,
            summary,
            items[:20],
            len(items),
            ok_text=ok_text,
            notes=notes,
            parent=self.window(),
        )
        dlg.ok.setEnabled(not blocked)
        return dlg.exec() == PlanDialog.DialogCode.Accepted

    def pick_folder(self) -> Path | None:
        folder = QFileDialog.getExistingDirectory(self.window(), "选择导出到的文件夹")
        return Path(folder) if folder else None

    # ---- 体检 ----

    def run_doctor(self) -> None:
        if self.session is None:
            return
        ctx = self.ctx
        self.doctor_btn.setEnabled(False)
        self.doctor_summary.set_text("检查中…")

        def done(rep: object) -> None:
            assert isinstance(rep, DoctorReport)
            self.doctor_btn.setEnabled(True)
            self.report = rep
            self._show_report()

        def fail(e: BaseException) -> None:
            self.doctor_btn.setEnabled(True)
            self.doctor_summary.set_text("")
            self.report_error(e)

        self.run(lambda: doctor.check(ctx), done, fail)

    def _show_report(self) -> None:
        while self.issue_box.count():
            item = self.issue_box.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.hide()
                w.deleteLater()
        rep = self.report
        if rep is None:
            return
        s = rep.summary
        self.doctor_summary.set_text(
            "没有发现问题"
            if not rep.issues
            else f"错误 {s.get('error', 0)} · 警告 {s.get('warning', 0)} · 提示 {s.get('info', 0)}"
        )
        self.doctor_summary.set_color(theme.SUCCESS if rep.ok and not rep.issues else theme.INK_2)
        for g in group_issues(rep.issues, show_all=self.show_all.is_on()):
            self.issue_box.addWidget(
                TextLine(
                    f"{g.label} {len(g.issues)}",
                    theme.font(13, weight=QFont.Weight.DemiBold),
                    _SEV_COLOR[g.severity],
                    height=24,
                )
            )
            for issue in g.issues:
                lab = QLabel(issue_text(issue))
                lab.setTextFormat(Qt.TextFormat.PlainText)
                lab.setWordWrap(True)
                lab.setFont(theme.font(12.5))
                lab.setStyleSheet(f"color: {theme.INK}; padding-left: 12px;")
                lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                self.issue_box.addWidget(lab)

    def issue_lines(self) -> list[str]:
        out: list[str] = []
        for i in range(self.issue_box.count()):
            item = self.issue_box.itemAt(i)
            w = item.widget() if item is not None else None
            if isinstance(w, QLabel | TextLine):
                out.append(w.text())
        return out

    # ---- 索引 ----

    def rebuild(self) -> None:
        if self.session is None:
            return
        ctx = self.ctx
        self.rebuild_btn.setEnabled(False)
        self.rebuild_result.set_text("重建中…")

        def done(rep: object) -> None:
            self.rebuild_btn.setEnabled(True)
            added = len(getattr(rep, "added", []))
            errors = len(getattr(rep, "errors", []))
            self.rebuild_result.set_text(
                f"已重建：{added} 篇" + (f"，{errors} 篇解析出错（见体检）" if errors else "")
            )
            self.changed_library()

        def fail(e: BaseException) -> None:
            self.rebuild_btn.setEnabled(True)
            self.rebuild_result.set_text("")
            self.report_error(e)

        self.run(lambda: papers.rebuild_index(ctx), done, fail)

    # ---- 规范写法 ----

    def normalize(self) -> None:
        if self.session is None:
            return
        ctx = self.ctx
        sel = PaperSelection()

        def planned(plan: object) -> None:
            assert isinstance(plan, mt.NormalizePlan)
            if not plan.edits and not plan.new_candidates:
                self.notify("表征方法都已是规范写法，没有要改的")
                return
            notes = [f"{e.citekey}：{'；'.join(e.mapped)}" for e in plan.edits[:5] if e.mapped]
            if plan.new_candidates:
                notes.append("将以“待确认”加进词表：" + "、".join(plan.new_candidates[:10]))
            notes.extend(plan.warnings)
            if not self.confirm_plan(
                "规范化表征方法",
                f"将改 {len(plan.edits)} 篇笔记",
                [e.citekey for e in plan.edits],
                notes=notes,
                ok_text="改",
            ):
                return
            self.run(lambda: mt.apply_normalize_characterization(ctx, plan), applied)

        def applied(res: object) -> None:
            assert isinstance(res, mt.NormalizeResult)
            self.notify(f"已规范 {len(res.changed)} 篇笔记的表征方法")
            self.changed_library()

        self.run(lambda: mt.plan_normalize_characterization(ctx, sel), planned)

    def rename_abbr(self) -> None:
        if self.session is None:
            return
        old, new = self.abbr_old.text().strip(), self.abbr_new.text().strip()
        if not old or not new:
            self.notify("请填原缩写和新缩写")
            return
        ctx = self.ctx

        def planned(plan: object) -> None:
            assert isinstance(plan, mt.RenamePlan)
            items = [f"{r.old} → {r.new}" for r in plan.renames]
            notes = list(plan.warnings)
            if plan.vocab is not None:
                v = plan.vocab
                notes.insert(0, f"词表：{v.journal} 的缩写 {v.old_abbr} → {v.new_abbr}")
            if plan.note_edits:
                notes.append(f"另有 {len(plan.note_edits)} 篇笔记里的引用随之改写")
            if not self.confirm_plan(
                "改期刊缩写",
                f"{old} → {new}：改名 {len(plan.renames)} 篇",
                items,
                notes=notes,
                ok_text="改",
            ):
                return
            self.run(lambda: mt.apply_rename_journal_abbr(ctx, plan), applied)

        def applied(res: object) -> None:
            assert isinstance(res, mt.RenameResult)
            self.notify(f"已改名 {len(res.renamed)} 篇")
            self.abbr_old.clear()
            self.abbr_new.clear()
            self.changed_library()

        self.run(lambda: mt.plan_rename_journal_abbr(ctx, old, new), planned)

    # ---- 回收区 ----

    def load_trash(self) -> None:
        if self.session is None:
            return
        ctx = self.ctx
        self.run(lambda: mt.list_trash(ctx), self._trash_loaded)

    def _trash_loaded(self, entries: object) -> None:
        assert isinstance(entries, list)
        self.trash = entries
        rows = [
            [trash_time(e.created), operation_label(e.operation), trash_summary(e.files)]
            for e in entries
        ]
        _fill(self.trash_table, rows)
        self.trash_table.setVisible(bool(rows))
        self.trash_empty.setVisible(not rows)
        self._sync_trash()

    def selected_trash(self) -> mt.TrashEntry | None:
        rows = (
            self.trash_table.selectionModel().selectedRows()
            if self.trash_table.selectionModel()
            else []
        )
        if not rows:
            return None
        i = rows[0].row()
        return self.trash[i] if 0 <= i < len(self.trash) else None

    def _sync_trash(self) -> None:
        self.restore_btn.setEnabled(self.selected_trash() is not None)

    def restore_selected(self) -> None:
        entry = self.selected_trash()
        if entry is None or self.session is None:
            return
        ctx = self.ctx
        tid = entry.trash_id

        def planned(plan: object) -> None:
            assert isinstance(plan, mt.RestorePlan)
            notes: list[str] = []
            if plan.performance_rows:
                notes.append(f"另将并回性能数据 {plan.performance_rows} 行")
            if plan.conflicts:
                notes.append("原位置已有同名文件，不能恢复：" + "、".join(plan.conflicts[:5]))
            if not self.confirm_plan(
                "从回收区恢复",
                f"恢复 {len(plan.files)} 个文件到原位置",
                plan.files,
                notes=notes,
                ok_text="恢复",
                blocked=bool(plan.conflicts),
            ):
                return
            self.run(lambda: mt.apply_restore(ctx, plan), applied)

        def applied(res: object) -> None:
            assert isinstance(res, mt.RestoreResult)
            self.notify(f"已恢复 {len(res.restored)} 个文件")
            self.load_trash()
            self.changed_library()

        self.run(lambda: mt.plan_restore(ctx, tid), planned)

    # ---- 导出 ----

    def export_selection(self) -> PaperSelection:
        return PaperSelection(tags=split_csv(self.export_tags.text()))

    def export(self) -> None:
        if self.session is None:
            return
        ctx = self.ctx
        kind = str(self.export_kind.currentData())
        sel = self.export_selection()
        if kind == "folder":
            if sel.is_empty():
                self.notify("复制到文件夹要先填标签")
                return
            self._export_folder(sel)
            return

        def do() -> tuple[list[str], Path]:
            res = run_export(ctx, ExportKind(kind), ExportRequest(selection=sel))
            return res.paths, exports.exports_dir(ctx)

        def done(r: object) -> None:
            assert isinstance(r, tuple)
            paths, folder = r
            self._exported(folder, paths)

        self.export_btn.setEnabled(False)
        self.run(do, done, self._export_failed)

    def _export_folder(self, sel: PaperSelection) -> None:
        dest = self.pick_folder()
        if dest is None:
            return
        ctx = self.ctx

        def planned(plan: object) -> None:
            assert isinstance(plan, ExportFolderPlan)
            keys = list(dict.fromkeys(it.citekey for it in plan.items))
            if not self.confirm_plan(
                "导出到文件夹",
                f"把 {len(keys)} 篇的 PDF 与可读笔记（{len(plan.items)} 个文件）复制到 {plan.dest}",
                keys,
                notes=list(plan.warnings),
                ok_text="导出",
            ):
                self.export_btn.setEnabled(True)
                return
            self.run(
                lambda: exports.apply_export_folder(ctx, plan),
                lambda w: done(w, plan.dest),
                self._export_failed,
            )

        def done(written: object, folder: Path) -> None:
            assert isinstance(written, list)
            self._exported(folder, [str(p) for p in written])

        self.export_btn.setEnabled(False)
        self.run(lambda: exports.plan_export_folder(ctx, sel, dest), planned, self._export_failed)

    def _exported(self, folder: Path, paths: list[str]) -> None:
        self.export_btn.setEnabled(True)
        self.last_export_dir = folder
        self.reveal_btn.setEnabled(True)
        first = paths[0] if paths else str(folder)
        more = f" 等 {len(paths)} 个文件" if len(paths) > 1 else ""
        self.export_result.setText(f"已导出：{first}{more}")
        self.notify(f"已导出到 {folder}")

    def _export_failed(self, e: BaseException) -> None:
        self.export_btn.setEnabled(True)
        self.report_error(e)

    def reveal_export(self) -> None:
        folder = self.last_export_dir
        if folder is None or self.session is None:
            return
        ctx = self.ctx
        self.run(lambda: ctx.opener(folder), lambda _r: None)


class UsagePanel(SettingsPanel):
    def __init__(self, page: SettingsPage) -> None:
        super().__init__(page)
        self.range = "30d"
        body = self.build_frame("用量")
        self.sub_line.set_text("LLM 调用次数与 token，按档位和模型汇总")
        chips = QHBoxLayout()
        chips.setSpacing(6)
        self.chips: dict[str, FilterChip] = {}
        for key, label, _d in USAGE_RANGES:
            c = FilterChip(label, checked=key == self.range)
            c.clicked.connect(lambda k=key: self.set_range(k))
            self.chips[key] = c
            chips.addWidget(c)
        chips.addStretch(1)
        body.addLayout(chips)
        self.table = _table(["档位", "模型", "调用次数", "输入 token", "输出 token"])
        body.addWidget(self.table)
        self.empty = TextLine("这段时间没有 LLM 调用", theme.font(13), theme.INK_3, height=24)
        body.addWidget(self.empty)
        self.empty.setVisible(False)
        body.addStretch(1)
        self.rows: list[list[str]] = []

    def set_range(self, key: str) -> None:
        self.range = key
        for k, c in self.chips.items():
            c.set_checked(k == key)
        self.load()

    def load(self) -> None:
        if self.session is None:
            return
        ctx = self.ctx
        since = usage_since(self.range)
        self.run(lambda: svc.usage_summary(ctx, since), self._loaded)

    @property
    def ctx(self) -> Any:
        return self.session.ctx

    def _loaded(self, rows: object) -> None:
        assert isinstance(rows, list)
        self.rows = usage_rows(rows)
        _fill(self.table, self.rows)
        self.table.setVisible(bool(self.rows))
        self.empty.setVisible(not self.rows)
