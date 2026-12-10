"""中文在控件里上下居中（规格 10c 第 3.3 节）：离屏渲染，扫描墨迹上下沿，空隙差 ≤ 1px。

后续各段新增的自绘控件（标签胶囊、筛选、收件色块、侧栏标签行…）都要加进来。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtWidgets import QLineEdit, QPushButton, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.dialogs.jobs_dialog import StatusChip
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.nav import IconNavButton
from papernest.interfaces.gui.widgets.text import draw_centered_text
from tests.gui.helpers import gap_diff

pytestmark = pytest.mark.usefixtures("need_cjk_font")

TOL = 1.0
SAMPLES = ("文献", "收件", "打开 PDF", "研究笔记", "入库失败", "析氧")


def _check(name: str, diff: float, top: float, bottom: float) -> None:
    assert abs(diff) <= TOL, f"{name}：上空隙 {top}px，下空隙 {bottom}px"


@pytest.mark.parametrize("text", SAMPLES)
def test_draw_centered_text_tall_box(qtbot, text: str) -> None:  # type: ignore[no-untyped-def]
    """工具函数本身：不同字号、不同框高都按墨迹居中。"""
    for size, height in ((11, 20), (12, 26), (13, 30), (14, 36), (22, 40)):

        class Box(QWidget):
            shown = text
            px = size

            def paintEvent(self, event: object) -> None:  # noqa: N802
                from PySide6.QtGui import QPainter

                p = QPainter(self)
                p.fillRect(self.rect(), theme.CARD)
                draw_centered_text(p, QRectF(self.rect()), self.shown, theme.font(self.px))
                p.end()

        w = Box()
        w.resize(160, height)
        qtbot.addWidget(w)

        def clear(w: Box = w) -> None:
            w.shown = ""

        diff, top, bottom = gap_diff(w, QRectF(w.rect()), clear)
        _check(f"{text} {size}px/{height}px", diff, top, bottom)


@pytest.mark.parametrize("text", ["文献", "收件", "写作", "设置"])
def test_nav_button_label(qtbot, text: str) -> None:  # type: ignore[no-untyped-def]
    for checked in (False, True):
        b = IconNavButton("library", text, "Ctrl+1")
        b.resize(44, 44)
        b.set_checked(checked)
        qtbot.addWidget(b)
        box = b.label_rect()

        def clear(b: IconNavButton = b) -> None:
            b.label = ""

        diff, top, bottom = gap_diff(b, box, clear)
        _check(f"侧栏入口 {text}", diff, top, bottom)


@pytest.mark.parametrize("status", ["running", "succeeded", "failed", "interrupted"])
def test_status_chip(qtbot, status: str) -> None:  # type: ignore[no-untyped-def]
    c = StatusChip(status)
    qtbot.addWidget(c)

    def clear() -> None:
        c.label = ""

    diff, top, bottom = gap_diff(c, QRectF(c.rect()), clear)
    _check(f"状态色块 {status}", diff, top, bottom)


def test_text_line(qtbot) -> None:  # type: ignore[no-untyped-def]
    t = TextLine("文献精读笔记库", theme.font(13), height=24)
    t.resize(200, 24)
    qtbot.addWidget(t)
    diff, top, bottom = gap_diff(t, QRectF(t.rect()), lambda: t.set_text(""))
    _check("单行文字", diff, top, bottom)


@pytest.mark.parametrize("text", ["打开 PDF", "复制引用", "取消任务", "续跑"])
def test_qss_button(qtbot, qapp, text: str) -> None:  # type: ignore[no-untyped-def]
    qapp.setStyleSheet(theme.app_stylesheet())
    b = QPushButton(text)
    b.setFixedSize(120, 26)
    qtbot.addWidget(b)
    diff, top, bottom = gap_diff(b, QRectF(b.rect()), lambda: b.setText(""))
    _check(f"按钮 {text}", diff, top, bottom)


def test_qss_line_edit(qtbot, qapp) -> None:  # type: ignore[no-untyped-def]
    qapp.setStyleSheet(theme.app_stylesheet())
    e = QLineEdit("筛选标签")
    e.setFixedSize(180, 30)
    qtbot.addWidget(e)
    diff, top, bottom = gap_diff(e, QRectF(e.rect()), lambda: e.setText(""))
    _check("输入框", diff, top, bottom)


def test_mixed_text_uses_cjk_basis() -> None:
    """含汉字的串按汉字墨迹定基线：拉丁字母的上下伸不改变位置。"""
    from papernest.interfaces.gui.widgets.text import baseline_for, centering_basis

    assert centering_basis("复制 citekey") == "复制"
    assert centering_basis("Sora 12") == "Sora 12"
    rect = QRectF(0, 0, 120, 26)
    f = theme.font(12)
    assert baseline_for(rect, f, "复制 citekey") == baseline_for(rect, f, "复制")
