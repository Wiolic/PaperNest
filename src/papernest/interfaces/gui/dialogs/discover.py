"""查新的对话框（规格 10c 第 5.3 节）：新查新（先 plan 估算再开任务）、运行历史与导出 xlsx。

对话框只管填参数与显示；服务调用在工作线程里做（`run_in_thread`），任务由会话的执行器提交。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from papernest.core.errors import PaperNestError
from papernest.core.state import DiscoveryRun
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.worker import run_in_thread
from papernest.services import discovery
from papernest.services.discovery import DiscoverParams, DiscoverPlan, FieldInfo

MODES = (
    ("auto", "自动（有水位走增量，没有走回溯）"),
    ("incremental", "增量"),
    ("backfill", "回溯"),
)
RUN_STATUS = {
    "running": "运行中",
    "succeeded": "完成",
    "failed": "失败",
    "interrupted": "中断",
    "cancelled": "已取消",
}


def _note(text: str = "", color: str = theme.INK_2) -> QLabel:
    lab = QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(True)
    lab.setFont(theme.font(12.5))
    lab.setStyleSheet(f"color: {color};")
    return lab


def plan_summary(plan: DiscoverPlan) -> list[str]:
    mode = "增量" if plan.mode == "incremental" else "回溯"
    resolved = sum(1 for j in plan.journals if j.how != "unresolved")
    lines = [
        f"{plan.field} · {mode}，从 {plan.from_date.isoformat()} 起",
        f"期刊 {resolved} / {len(plan.journals)} 个可查；检索式 {len(plan.queries)} 条；"
        f"预计请求 {plan.requests_estimate} 次",
    ]
    wide = [e.query for e in plan.estimated if e.too_wide]
    if wide:
        lines.append(f"结果过多会被截断的检索式：{'；'.join(wide)}")
    lines += plan.warnings
    if not plan.advances_watermark:
        lines.append("这次不推进扫描水位。")
    return lines


class DiscoverDialog(QDialog):
    """新查新：选领域与模式 → 预览（plan）→ 开始（交给页面提交任务）。"""

    def __init__(
        self,
        ctx: Any,
        submit: Callable[[DiscoverParams], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.submit = submit
        self.plan: DiscoverPlan | None = None
        self.setWindowTitle("新查新")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        head = QLabel("按领域检索最近发表的文献，结果进收件的“查新”。")
        head.setFont(theme.font(14, weight=QFont.Weight.DemiBold))
        lay.addWidget(head)
        form = QFormLayout()
        form.setHorizontalSpacing(12)
        self.field = QComboBox()
        self.field.setFixedHeight(30)
        self.mode = QComboBox()
        self.mode.setFixedHeight(30)
        for key, label in MODES:
            self.mode.addItem(label, key)
        self.since = QDateEdit()
        self.since.setCalendarPopup(True)
        self.since.setDisplayFormat("yyyy-MM-dd")
        self.since.setDate(QDate.currentDate().addYears(-1))
        self.since.setFixedHeight(30)
        form.addRow("领域", self.field)
        form.addRow("模式", self.mode)
        form.addRow("回溯起点", self.since)
        lay.addLayout(form)
        self.info = _note("")
        lay.addWidget(self.info)
        row = QHBoxLayout()
        row.addStretch(1)
        self.cancel = QPushButton("关闭")
        self.preview = QPushButton("预览")
        self.start = QPushButton("开始查新")
        self.start.setProperty("primary", True)
        self.start.setEnabled(False)
        for b in (self.cancel, self.preview, self.start):
            b.setFixedHeight(30)
            row.addWidget(b)
        lay.addLayout(row)
        self.cancel.clicked.connect(self.reject)
        self.preview.clicked.connect(self.do_plan)
        self.start.clicked.connect(self.do_start)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.field.currentIndexChanged.connect(lambda _i: self._invalidate())
        self.since.dateChanged.connect(lambda _d: self._invalidate())
        self._mode_changed()
        self.info.setText("正在读取领域…")
        run_in_thread(lambda: discovery.list_fields(ctx), self._fields, self._error)

    def _fields(self, fields: object) -> None:
        assert isinstance(fields, list)
        self.field.clear()
        for f in fields:
            assert isinstance(f, FieldInfo)
            last = f"上次扫到 {f.last_scanned[:10]}" if f.last_scanned else "还没扫过"
            self.field.addItem(f"{f.name}（{last}）", f.name)
        self.info.setText("" if fields else "库配置里还没有查新领域（discovery.yaml）。")
        self.preview.setEnabled(bool(fields))

    def _mode_changed(self) -> None:
        self.since.setEnabled(self.mode.currentData() == "backfill")
        self._invalidate()

    def _invalidate(self) -> None:
        self.plan = None
        self.start.setEnabled(False)

    def params(self) -> DiscoverParams:
        mode = str(self.mode.currentData())
        since: date | None = None
        if mode == "backfill":
            d = self.since.date()
            since = date(d.year(), d.month(), d.day())
        return DiscoverParams(field=str(self.field.currentData()), mode=mode, since=since)  # type: ignore[arg-type]

    def do_plan(self) -> None:
        if self.field.currentData() is None:
            return
        params = self.params()
        ctx = self.ctx
        self.info.setText("正在估算（会向 OpenAlex 查询数量）…")
        self.preview.setEnabled(False)
        run_in_thread(lambda: discovery.plan_discover(ctx, params), self._planned, self._error)

    def _planned(self, plan: object) -> None:
        assert isinstance(plan, DiscoverPlan)
        self.plan = plan
        self.preview.setEnabled(True)
        self.info.setText("\n".join(plan_summary(plan)))
        self.start.setEnabled(True)

    def _error(self, e: BaseException) -> None:
        self.preview.setEnabled(True)
        self.info.setText(e.message if isinstance(e, PaperNestError) else f"出错了：{e}")
        self.info.setStyleSheet(f"color: {theme.DANGER};")

    def do_start(self) -> None:
        if self.plan is None:
            return
        self.submit(self.params())
        self.accept()


class RunsDialog(QDialog):
    """运行历史：时间、领域、模式、状态、新候选数；选一行导出 xlsx。"""

    def __init__(
        self,
        ctx: Any,
        export: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("查新运行历史")
        self.resize(640, 400)
        self.runs: list[DiscoveryRun] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["时间", "领域", "模式", "状态", "新候选"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.table, 1)
        self.info = _note("正在读取…")
        lay.addWidget(self.info)
        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton("关闭")
        self.export_btn = QPushButton("导出 xlsx")
        self.export_btn.setProperty("primary", True)
        self.export_btn.setEnabled(False)
        for b in (close, self.export_btn):
            b.setFixedHeight(30)
            row.addWidget(b)
        lay.addLayout(row)
        close.clicked.connect(self.reject)
        self.export_btn.clicked.connect(lambda: self._export(export))
        self.table.itemSelectionChanged.connect(
            lambda: self.export_btn.setEnabled(bool(self.table.selectedItems()))
        )
        run_in_thread(lambda: discovery.list_runs(ctx, limit=50), self._runs, self._error)

    def _runs(self, runs: object) -> None:
        assert isinstance(runs, list)
        self.runs = runs
        self.table.setRowCount(len(runs))
        for i, r in enumerate(runs):
            assert isinstance(r, DiscoveryRun)
            new = r.counts.get("new", r.counts.get("total", ""))
            cells = [
                r.started_at[:16].replace("T", " "),
                r.field,
                "增量" if r.mode == "incremental" else "回溯",
                RUN_STATUS.get(r.status, r.status),
                str(new),
            ]
            for j, text in enumerate(cells):
                self.table.setItem(i, j, QTableWidgetItem(text))
        self.info.setText("" if runs else "还没有查新运行。")
        if runs:
            self.table.selectRow(0)

    def _error(self, e: BaseException) -> None:
        self.info.setText(e.message if isinstance(e, PaperNestError) else f"出错了：{e}")

    def _export(self, export: Callable[[str], None]) -> None:
        rows = self.table.selectionModel().selectedRows()
        if rows:
            export(self.runs[rows[0].row()].id)
