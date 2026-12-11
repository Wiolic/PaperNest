"""侧栏底部的任务卡：环形进度 + "入库 2 / 5"；点击打开任务对话框。

没有活跃任务时也显示（"没有进行中的任务"），否则空闲时看不到任务记录、没法续跑中断的任务
（10c 第 7 段验收写使用说明时发现）。
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from papernest.core.state import JobRecord
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.text import job_kind_label, job_status_label
from papernest.interfaces.gui.widgets.text import draw_centered_text

HEIGHT = 46
IDLE = ("没有进行中的任务", "点这里看任务记录")
RING = 26
RING_W = 4.0


def summarize(active: list[JobRecord]) -> tuple[str, str, float | None]:
    """(第一行, 第二行, 进度 0..1 或 None=不定)。运行中的优先。"""
    if not active:
        return "", "", None
    running = [j for j in active if j.status == "running"]
    job = (running or active)[0]
    name = job_kind_label(job.kind)
    if job.progress_total > 0:
        line1 = f"{name} {job.progress_done} / {job.progress_total}"
        frac: float | None = min(1.0, job.progress_done / job.progress_total)
    else:
        line1 = f"{name} · {job_status_label(job.status)}"
        frac = None
    others = len(active) - 1
    line2 = job.message.strip() or job_status_label(job.status)
    if others > 0:
        line2 = f"另有 {others} 个任务"
    return line1, line2, frac


class JobCard(QWidget):
    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("查看任务")
        self.line1, self.line2 = IDLE
        self.fraction: float | None = None
        self.idle = True
        self.setAccessibleName(self.line1)

    def set_jobs(self, active: list[JobRecord]) -> None:
        self.idle = not active
        if self.idle:
            (self.line1, self.line2), self.fraction = IDLE, None
        else:
            self.line1, self.line2, self.fraction = summarize(active)
        self.setAccessibleName(self.line1)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.CARD))
        p.drawRoundedRect(r, 12, 12)

        ring = QRectF(10, (r.height() - RING) / 2, RING, RING).adjusted(
            RING_W / 2, RING_W / 2, -RING_W / 2, -RING_W / 2
        )
        pen = QPen(QColor(theme.RING_TRACK), RING_W)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(ring)
        if not self.idle:  # 空闲时只画空环
            pen.setColor(QColor(theme.PRIMARY))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            frac = self.fraction if self.fraction is not None else 0.25
            p.drawArc(ring, 90 * 16, -round(frac * 360 * 16))

        x = 10 + RING + 9
        w = r.width() - x - 10
        draw_centered_text(
            p,
            QRectF(x, 7, w, 16),
            self.line1,
            theme.font(12, weight=QFont.Weight.Medium),
            theme.INK_2 if self.idle else theme.INK,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        draw_centered_text(
            p,
            QRectF(x, 24, w, 15),
            self.line2,
            theme.font(11),
            theme.INK_3,
            align=Qt.AlignmentFlag.AlignLeft,
        )
        p.end()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
