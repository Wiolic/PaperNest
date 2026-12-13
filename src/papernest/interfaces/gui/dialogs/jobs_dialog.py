"""任务对话框（规格 10c 第 5.6 节）：左列表，右详情（参数、进度、日志、结果、错误、取消/续跑）。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPaintEvent, QTextCursor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import JobLogLine, JobRecord
from papernest.interfaces.gui import meta_data, theme
from papernest.interfaces.gui.jobs_bridge import JobsBridge, JobsSnapshot
from papernest.interfaces.gui.text import job_kind_label, job_status_label
from papernest.interfaces.gui.widgets.common import LinkLine, TextLine
from papernest.interfaces.gui.widgets.text import draw_centered_text, text_width
from papernest.interfaces.gui.worker import run_in_thread
from papernest.services import jobs

if TYPE_CHECKING:
    from papernest.interfaces.gui.session import GuiSession

# 状态色块（底, 字）
STATUS_COLORS: dict[str, tuple[str, str]] = {
    "queued": (theme.PANEL, theme.INK_2),
    "running": (theme.SEL_BG, theme.DEEP_BLUE),
    "succeeded": (theme.SUCCESS_BG, theme.SUCCESS),
    "failed": (theme.DANGER_BG, theme.DANGER),
    "cancelled": ("#ECEAE4", "#55524A"),
    "interrupted": ("#FBE4DA", "#9A4A2C"),
}
ACTIVE = ("queued", "running")


def order_jobs(recent: list[JobRecord], active: list[JobRecord]) -> list[JobRecord]:
    """运行中置顶，其余按创建时间倒序。"""
    seen: dict[str, JobRecord] = {j.id: j for j in recent}
    for j in active:
        seen[j.id] = j
    items = list(seen.values())
    items.sort(key=lambda j: j.created_at, reverse=True)
    items.sort(key=lambda j: 0 if j.status in ACTIVE else 1)
    return items


def short_time(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).strftime("%m-%d %H:%M")
    except ValueError:
        return iso


class StatusChip(QWidget):
    def __init__(self, status: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.status = status
        self.label = job_status_label(status)
        self._font = theme.font(11, weight=QFont.Weight.Medium)
        self.setFixedSize(round(text_width(self._font, self.label)) + 16, 20)

    def chip_font(self) -> QFont:
        return self._font

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        bg, fg = STATUS_COLORS.get(self.status, (theme.PANEL, theme.INK_2))
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(bg))
        r = QRectF(self.rect())
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        draw_centered_text(p, r, self.label, self._font, fg)
        p.end()


class JobRow(QWidget):
    def __init__(self, job: JobRecord, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.job_id = job.id
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(
            TextLine(
                job_kind_label(job.kind),
                theme.font(13, weight=QFont.Weight.Medium),
                theme.INK,
                height=20,
            ),
            1,
        )
        top.addWidget(StatusChip(job.status))
        lay.addLayout(top)
        prog = f"{job.progress_done} / {job.progress_total}" if job.progress_total else ""
        meta = " · ".join(x for x in (prog, short_time(job.created_at)) if x)
        lay.addWidget(TextLine(meta, theme.font(11.5), theme.INK_3, height=16))

    def sizeHint(self) -> QSize:
        return QSize(240, 50)


class JobsDialog(QDialog):
    open_paper = Signal(str)  # 点"已挂到 <标题>"：到文献页打开那一篇

    def __init__(
        self,
        session: GuiSession,
        bridge: JobsBridge,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("任务")
        self.resize(920, 580)
        self.session = session
        self.bridge = bridge
        self._jobs: list[JobRecord] = []
        self._selected: str | None = None
        self._log_seq = 0
        self._log_follow = True
        self._log_inflight = False

        root = QHBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(14)

        self.list = QListWidget()
        self.list.setFixedWidth(280)
        self.list.currentItemChanged.connect(self._on_select)
        root.addWidget(self.list)

        right = QVBoxLayout()
        right.setSpacing(8)
        self.title = TextLine(
            "", theme.font(18, weight=QFont.Weight.DemiBold), theme.INK, height=28
        )
        self.status_line = TextLine("", theme.font(12), theme.INK_2, height=18)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.params_toggle = QPushButton("参数 ▸")
        self.params_toggle.setCheckable(True)
        self.params_toggle.toggled.connect(self._toggle_params)
        self.params = QPlainTextEdit()
        self.params.setReadOnly(True)
        self.params.setVisible(False)
        self.params.setMaximumHeight(120)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("还没有日志")
        self.log.verticalScrollBar().valueChanged.connect(self._on_log_scroll)
        self.summary = TextLine(
            "", theme.font(13, weight=QFont.Weight.DemiBold), theme.INK, height=22
        )
        self.summary.setVisible(False)
        self.links = QVBoxLayout()
        self.links.setSpacing(2)
        self.outcome = QPlainTextEdit()
        self.outcome.setReadOnly(True)
        self.outcome.setMaximumHeight(110)
        self.outcome.setVisible(False)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_btn = QPushButton("取消任务")
        self.cancel_btn.clicked.connect(self._cancel)
        self.resume_btn = QPushButton("续跑")
        self.resume_btn.clicked.connect(self._resume)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.resume_btn)

        right.addWidget(self.title)
        right.addWidget(self.status_line)
        right.addWidget(self.progress)
        right.addWidget(self.params_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        right.addWidget(self.params)
        right.addWidget(self.log, 1)
        right.addWidget(self.summary)
        right.addLayout(self.links)
        right.addWidget(self.outcome)
        right.addLayout(buttons)
        root.addLayout(right, 1)

        self._show_job(None)
        bridge.updated.connect(self.on_snapshot)
        if bridge.last is not None:
            self.on_snapshot(bridge.last)

    # ---- 数据 ----

    def on_snapshot(self, snap: object) -> None:
        assert isinstance(snap, JobsSnapshot)
        self._jobs = order_jobs(snap.recent, snap.active)
        current = self._selected
        self.list.blockSignals(True)
        self.list.clear()
        select_row = 0
        for i, job in enumerate(self._jobs):
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, job.id)
            row = JobRow(job)
            item.setSizeHint(row.sizeHint())
            self.list.addItem(item)
            self.list.setItemWidget(item, row)
            if job.id == current:
                select_row = i
        self.list.blockSignals(False)
        if self._jobs:
            self.list.setCurrentRow(select_row)
            self._show_job(self._jobs[select_row])
        else:
            self._show_job(None)

    def job_ids(self) -> list[str]:
        return [j.id for j in self._jobs]

    def _on_select(self, item: QListWidgetItem | None, _prev: object) -> None:
        if item is None:
            return
        jid = item.data(Qt.ItemDataRole.UserRole)
        job = next((j for j in self._jobs if j.id == jid), None)
        self._show_job(job)

    def _show_job(self, job: JobRecord | None) -> None:
        if job is None:
            self._selected = None
            self.title.set_text("没有任务")
            self.status_line.set_text("入库、查新、引文献等长任务会显示在这里。")
            for w in (self.progress, self.params_toggle, self.cancel_btn, self.resume_btn):
                w.setVisible(False)
            self.params.setVisible(False)
            self.outcome.setVisible(False)
            self.summary.setVisible(False)
            self._clear_links()
            self.log.clear()
            return
        if job.id != self._selected:
            self._selected = job.id
            self._log_seq = 0
            self._log_follow = True
            self.log.clear()
        self.title.set_text(job_kind_label(job.kind))
        parts = [job_status_label(job.status)]
        if job.progress_total:
            parts.append(f"{job.progress_done} / {job.progress_total}")
        if job.message:
            parts.append(job.message)
        parts.append(short_time(job.created_at))
        self.status_line.set_text(" · ".join(parts))
        self.progress.setVisible(True)
        if job.progress_total:
            self.progress.setRange(0, job.progress_total)
            self.progress.setValue(min(job.progress_done, job.progress_total))
        else:
            self.progress.setRange(0, 0 if job.status in ACTIVE else 1)
            self.progress.setValue(0 if job.status in ACTIVE else 1)
        self.params_toggle.setVisible(True)
        self.params.setPlainText(json.dumps(job.params, ensure_ascii=False, indent=2))
        outcome = ""
        if job.error:
            outcome = f"错误：{job.error.get('message') or job.error}"
        elif job.result is not None and job.status not in ACTIVE:
            outcome = "结果：\n" + json.dumps(job.result, ensure_ascii=False, indent=2)
        self.outcome.setPlainText(outcome)
        self.outcome.setVisible(bool(outcome))
        self._show_summary(job)
        self.cancel_btn.setVisible(job.status in ACTIVE)
        self.resume_btn.setVisible(job.status in ("interrupted", "failed", "cancelled"))
        self._fetch_logs(job.id)

    def _clear_links(self) -> None:
        while self.links.count():
            it = self.links.takeAt(0)
            w = it.widget() if it is not None else None
            if w is not None:
                w.hide()
                w.deleteLater()

    def _show_summary(self, job: JobRecord) -> None:
        """结果上方的一句话；入库结果里挂回已有条目的，列出可点的"已挂到 <标题>"。"""
        self._clear_links()
        done = job.result is not None and job.status not in ACTIVE and not job.error
        text = meta_data.result_summary(job.kind, job.result) if done else ""
        self.summary.set_text(text)
        self.summary.setVisible(bool(text))
        cks = meta_data.attached_citekeys(job.kind, job.result) if done else []
        if not cks:
            return
        ctx = self.session.ctx
        job_id = job.id

        def done_titles(res: object) -> None:
            if self._selected != job_id:
                return
            assert isinstance(res, list)
            self._clear_links()
            for ck, title in res:
                link = LinkLine(meta_data.attached_text(title))
                link.clicked.connect(lambda c=ck: self.open_paper.emit(c))
                self.links.addWidget(link, 0, Qt.AlignmentFlag.AlignLeft)

        run_in_thread(lambda: meta_data.attached_titles(ctx, cks), done_titles, self._report)

    def _fetch_logs(self, job_id: str) -> None:
        if self._log_inflight:
            return
        self._log_inflight = True
        ctx = self.session.ctx
        after = self._log_seq

        def done(lines: object) -> None:
            self._log_inflight = False
            if job_id != self._selected or not isinstance(lines, list):
                return
            self._append_logs(lines)

        def failed(_e: BaseException) -> None:
            self._log_inflight = False

        run_in_thread(lambda: jobs.job_logs(ctx, job_id, after), done, failed)

    def _append_logs(self, lines: list[JobLogLine]) -> None:
        if not lines:
            return
        bar = self.log.verticalScrollBar()
        keep = bar.value()
        for line in lines:
            self.log.appendPlainText(f"{short_time(line.at)}  {line.text}")
            self._log_seq = max(self._log_seq, line.seq)
        if self._log_follow:
            self.log.moveCursor(QTextCursor.MoveOperation.End)
            bar.setValue(bar.maximum())
        else:
            bar.setValue(keep)

    def _on_log_scroll(self, value: int) -> None:
        # 用户往上翻时暂停自动滚动；回到底部时恢复
        self._log_follow = value >= self.log.verticalScrollBar().maximum() - 2

    def _toggle_params(self, on: bool) -> None:
        self.params.setVisible(on)
        self.params_toggle.setText("参数 ▾" if on else "参数 ▸")

    # ---- 操作 ----

    def _cancel(self) -> None:
        job_id = self._selected
        if job_id is None:
            return
        runner, ctx = self.session.runner, self.session.ctx

        def do() -> None:
            try:
                runner.cancel(job_id)
            except PaperNestError as e:
                if e.code != ErrorCode.INVALID_ARGUMENT:
                    raise
                jobs.cancel_job(ctx, job_id)  # 别的进程启动的任务：写取消请求

        run_in_thread(do, lambda _r: self.bridge.poll(), self._report)

    def _resume(self) -> None:
        job_id = self._selected
        if job_id is None:
            return
        runner = self.session.runner
        run_in_thread(lambda: runner.resume(job_id), lambda _r: self.bridge.poll(), self._report)

    def _report(self, e: BaseException) -> None:
        msg = e.message if isinstance(e, PaperNestError) else str(e)
        self.status_line.set_text(f"操作失败：{msg}")
