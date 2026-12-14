"""任务对话框（规格 10c 第 5.6 节）：左列表，右详情（参数、进度、日志、结果、错误、取消/续跑）。"""

from __future__ import annotations

import json
import math
from datetime import datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QEnterEvent,
    QFont,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import JobLogLine, JobRecord
from papernest.interfaces.gui import jobs_data, meta_data, theme
from papernest.interfaces.gui.jobs_bridge import JobsBridge, JobsSnapshot
from papernest.interfaces.gui.jobs_data import ResultGroup, ResultLine
from papernest.interfaces.gui.library_data import has_cjk
from papernest.interfaces.gui.text import job_kind_label, job_status_label
from papernest.interfaces.gui.widgets.common import LINK_INK, LinkLine, RoundedCard, TextLine
from papernest.interfaces.gui.widgets.inbox_list import BADGE_H, BadgeStyle, KindBadge
from papernest.interfaces.gui.widgets.paper_list import ROW_HOVER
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
# 结果分组色块（底, 字）
TONE_STYLES: dict[str, BadgeStyle] = {
    "ok": BadgeStyle(theme.SUCCESS_BG, theme.SUCCESS),
    "info": BadgeStyle(theme.NAV_ON_BG, theme.DEEP_BLUE),
    "warn": BadgeStyle("#FBE4DA", "#9A4A2C"),
    "danger": BadgeStyle(theme.DANGER_BG, theme.DANGER),
    "plain": BadgeStyle("#ECEAE4", "#55524A"),
}
RESULT_ROW_H = 24
INDENT = 16


def text_panel_qss(widget: str, size: float = 12.5) -> str:
    """日志、参数、详细：面板浅底、细边、圆角 9，与其他页的只读文本框一致。"""
    return (
        f"{widget} {{ background: {theme.PANEL}; border: 1px solid {theme.LINE_2};"
        f" border-radius: {theme.R_CTRL}px; padding: 6px 8px; color: {theme.INK_2};"
        f" {theme.qss_font(theme.font(size))} }}"
    )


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
        lay.addWidget(TextLine(meta, theme.font(11.5, kind="latin"), theme.INK_3, height=16))

    def sizeHint(self) -> QSize:
        return QSize(240, 50)


class ResultRow(QWidget):
    """结果里的一行：正文 + 后面的弱字；带 citekey 时可点（跳文献页）。"""

    clicked = Signal(str)

    def __init__(self, line: ResultLine, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.line = line
        self._hover = False
        self.setFixedHeight(RESULT_ROW_H)
        self.setAccessibleName(line.text)
        if line.citekey:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip(f"在文献页打开 {line.citekey}")

    def text_font(self) -> QFont:
        kind = "cjk" if has_cjk(self.line.text) else "latin"
        return theme.font(13, kind=kind)

    def sub_font(self) -> QFont:
        return theme.font(12, kind="cjk" if has_cjk(self.line.sub) else "latin")

    def text_rect(self) -> QRectF:
        x = self.line.indent * INDENT
        return QRectF(x, 0, max(0.0, self.width() - x), self.height())

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = self.text_rect()
        sub_w = math.ceil(text_width(self.sub_font(), self.line.sub)) if self.line.sub else 0
        gap = 8 if sub_w else 0
        main_w = math.ceil(text_width(self.text_font(), self.line.text))
        if main_w + gap + sub_w > box.width():
            # 放不下时正文优先，后面的弱字最多占四成
            sub_w = min(sub_w, math.floor(box.width() * 0.4))
        main_max = max(40.0, box.width() - sub_w - gap)
        color = LINK_INK if self.line.citekey and self._hover else theme.INK
        if not self.line.citekey and self.line.indent:
            color = theme.INK_2
        drawn = draw_centered_text(
            p,
            QRectF(box.left(), 0, main_max, self.height()),
            self.line.text,
            self.text_font(),
            color,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        if self.line.citekey and self._hover:
            p.fillRect(QRectF(drawn.left(), self.height() - 5, drawn.width(), 1), QColor(LINK_INK))
        if sub_w:
            x = drawn.right() + gap
            draw_centered_text(
                p,
                QRectF(x, 0, max(0.0, box.right() - x), self.height()),
                self.line.sub,
                self.sub_font(),
                theme.INK_3,
                align=Qt.AlignmentFlag.AlignLeft,
            )
        p.end()

    def enterEvent(self, event: QEnterEvent) -> None:  # noqa: N802
        if self.line.citekey:
            self._hover = True
            self.update()

    def leaveEvent(self, event: object) -> None:  # noqa: N802
        if self._hover:
            self._hover = False
            self.update()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if (
            self.line.citekey
            and e.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(e.position().toPoint())
        ):
            self.clicked.emit(self.line.citekey)


class ResultView(QScrollArea):
    """结果区：按组列出（组名色块 + 条数，下面逐行）；面板浅底，与日志区同一外观。"""

    open_paper = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("job-result")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet(
            f"#job-result {{ background: {theme.PANEL}; border: 1px solid {theme.LINE_2};"
            f" border-radius: {theme.R_CTRL}px; }}"
            "#job-result-body { background: transparent; }"
        )
        self.body = QWidget()
        self.body.setObjectName("job-result-body")
        self.lay = QVBoxLayout(self.body)
        self.lay.setContentsMargins(12, 10, 12, 10)
        self.lay.setSpacing(2)
        self.setWidget(self.body)
        self.viewport().setAutoFillBackground(False)
        self.groups: list[ResultGroup] = []
        self._rows: list[ResultRow] = []

    def rows(self) -> list[ResultRow]:
        return list(self._rows)

    def set_groups(self, groups: list[ResultGroup]) -> None:
        while self.lay.count():
            it = self.lay.takeAt(0)
            w = it.widget() if it is not None else None
            if w is not None:
                w.hide()
                w.deleteLater()
        self.groups = groups
        self._rows = []
        for n, g in enumerate(groups):
            head = QHBoxLayout()
            head.setContentsMargins(0, 8 if n else 0, 0, 2)
            head.setSpacing(8)
            head.addWidget(KindBadge(g.title, TONE_STYLES.get(g.tone, TONE_STYLES["plain"])))
            if g.count is not None:
                head.addWidget(
                    TextLine(f"{g.count} 条", theme.font(12), theme.INK_3, height=BADGE_H)
                )
            head.addStretch(1)
            holder = QWidget()
            holder.setLayout(head)
            self.lay.addWidget(holder)
            for line in g.lines:
                row = ResultRow(line)
                row.clicked.connect(self.open_paper.emit)
                self.lay.addWidget(row)
                self._rows.append(row)
        self.lay.addStretch(1)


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
        self.setObjectName("jobs-dialog")
        self.setStyleSheet(f"#jobs-dialog {{ background: {theme.WINDOW_BG}; }}")
        self.resize(960, 620)
        self.session = session
        self.bridge = bridge
        self._jobs: list[JobRecord] = []
        self._selected: str | None = None
        self._log_seq = 0
        self._log_follow = True
        self._log_inflight = False
        self._results_key: tuple[str, str, str] | None = None

        root = QHBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(14)

        left_card = RoundedCard(radius=theme.R_CARD)
        left_card.setFixedWidth(290)
        left_lay = QVBoxLayout(left_card)
        left_lay.setContentsMargins(6, 8, 6, 8)
        self.list = QListWidget()
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        # 行高由 JobRow 自己定：全局 QSS 给 item 的上下 padding 会把两行字挤在一起
        self.list.setStyleSheet(
            "QListWidget::item { padding: 0; margin: 1px 0; border-radius: 8px; }"
            f"QListWidget::item:selected {{ background: {theme.SEL_BG}; }}"
            f"QListWidget::item:hover:!selected {{ background: {ROW_HOVER}; }}"
        )
        self.list.currentItemChanged.connect(self._on_select)
        left_lay.addWidget(self.list)
        root.addWidget(left_card)

        right_card = RoundedCard(radius=theme.R_CARD)
        right = QVBoxLayout(right_card)
        right.setContentsMargins(20, 16, 20, 16)
        right.setSpacing(8)
        self.title = TextLine(
            "", theme.font(18, weight=QFont.Weight.DemiBold), theme.INK, height=28
        )
        self.status_line = TextLine("", theme.font(12), theme.INK_2, height=18)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.params_toggle = QPushButton("参数 ▸")
        self.params_toggle.setFixedHeight(26)
        self.params_toggle.setCheckable(True)
        self.params_toggle.toggled.connect(self._toggle_params)
        self.raw_toggle = QPushButton("详细 ▸")
        self.raw_toggle.setFixedHeight(26)
        self.raw_toggle.setCheckable(True)
        self.raw_toggle.setToolTip("原始结果（JSON）")
        self.raw_toggle.toggled.connect(self._toggle_raw)
        self.params = QPlainTextEdit()
        self.params.setReadOnly(True)
        self.params.setVisible(False)
        self.params.setMaximumHeight(120)
        self.params.setStyleSheet(text_panel_qss("QPlainTextEdit", 12))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("还没有日志")
        self.log.setStyleSheet(text_panel_qss("QPlainTextEdit"))
        self.log.verticalScrollBar().valueChanged.connect(self._on_log_scroll)
        self.summary = TextLine(
            "", theme.font(13, weight=QFont.Weight.DemiBold), theme.INK, height=22
        )
        self.summary.setVisible(False)
        self.links = QVBoxLayout()
        self.links.setSpacing(2)
        self.results = ResultView()
        self.results.setVisible(False)
        self.results.open_paper.connect(self.open_paper.emit)
        self.raw = QPlainTextEdit()
        self.raw.setReadOnly(True)
        self.raw.setVisible(False)
        self.raw.setMaximumHeight(160)
        self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.raw.setStyleSheet(text_panel_qss("QPlainTextEdit", 12))

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_btn = QPushButton("取消任务")
        self.cancel_btn.setFixedHeight(30)
        self.cancel_btn.clicked.connect(self._cancel)
        self.resume_btn = QPushButton("续跑")
        self.resume_btn.setFixedHeight(30)
        self.resume_btn.clicked.connect(self._resume)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.resume_btn)

        right.addWidget(self.title)
        right.addWidget(self.status_line)
        right.addWidget(self.progress)
        toggles = QHBoxLayout()
        toggles.setSpacing(8)
        toggles.addWidget(self.params_toggle)
        toggles.addWidget(self.raw_toggle)
        toggles.addStretch(1)
        right.addLayout(toggles)
        right.addWidget(self.params)
        right.addWidget(self.raw)
        right.addWidget(self.log, 2)
        right.addWidget(self.summary)
        right.addLayout(self.links)
        right.addWidget(self.results, 3)
        right.addLayout(buttons)
        root.addWidget(right_card, 1)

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
            for w in (
                self.progress,
                self.params_toggle,
                self.raw_toggle,
                self.cancel_btn,
                self.resume_btn,
            ):
                w.setVisible(False)
            self.params.setVisible(False)
            self.raw.setVisible(False)
            self.results.setVisible(False)
            self._results_key = None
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
        self.params.setPlainText(jobs_data.plain_text(job.params))
        self._show_results(job)
        self._show_summary(job)
        self.cancel_btn.setVisible(job.status in ACTIVE)
        self.resume_btn.setVisible(job.status in ("interrupted", "failed", "cancelled"))
        self._fetch_logs(job.id)

    def _show_results(self, job: JobRecord) -> None:
        """结果按种类渲染成分组；原始 JSON 只放"详细"里（默认折叠）。"""
        groups: list[ResultGroup] = []
        if job.error:
            groups.append(jobs_data.error_group(job.error))
        elif job.result is not None and job.status not in ACTIVE:
            groups = jobs_data.result_groups(job.kind, job.result)
        has_raw = bool(job.error) or (job.result is not None and job.status not in ACTIVE)
        key = (job.id, job.status, json.dumps([job.result, job.error], sort_keys=True, default=str))
        if key != self._results_key:  # 轮询每次都来；内容没变不重建
            self._results_key = key
            self.results.set_groups(groups)
            self.raw.setPlainText(jobs_data.raw_json(job.result, job.error) if has_raw else "")
        self.results.setVisible(bool(groups))
        self.raw_toggle.setVisible(has_raw)
        if not has_raw:
            self.raw_toggle.setChecked(False)
        self.raw.setVisible(has_raw and self.raw_toggle.isChecked())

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

    def _toggle_raw(self, on: bool) -> None:
        self.raw.setVisible(on)
        self.raw_toggle.setText("详细 ▾" if on else "详细 ▸")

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
