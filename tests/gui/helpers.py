"""界面测试共用：量文字墨迹的上下沿。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QWidget


def grab(widget: QWidget) -> QImage:
    widget.repaint()
    return widget.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)


def ink_rows(with_text: QImage, without: QImage, box: QRectF) -> tuple[int, int]:
    """两张图（有字/无字）在 box 范围内不同的像素行：返回 (最上一行, 最下一行)。"""
    assert with_text.size() == without.size()
    top = bottom = -1
    x0, x1 = max(0, int(box.left())), min(with_text.width(), int(box.right()) + 1)
    y0, y1 = max(0, int(box.top())), min(with_text.height(), int(box.bottom()) + 1)
    for y in range(y0, y1):
        for x in range(x0, x1):
            a, b = with_text.pixel(x, y), without.pixel(x, y)
            if a != b and _differs(a, b):
                if top < 0:
                    top = y
                bottom = y
                break
    assert top >= 0, "没找到文字像素"
    return top, bottom


def _differs(a: int, b: int, threshold: int = 24) -> bool:
    # 抗锯齿的极浅边缘不算墨迹
    return any(abs(((a >> s) & 255) - ((b >> s) & 255)) > threshold for s in (0, 8, 16))


def gap_diff(
    widget: QWidget,
    box: QRectF,
    clear: Callable[[], None],
) -> tuple[float, float, float]:
    """渲染有字与清掉字两版，返回 (上空隙 - 下空隙, 上空隙, 下空隙)，单位 px。"""
    full = grab(widget)
    clear()
    empty = grab(widget)
    top, bottom = ink_rows(full, empty, box)
    # 像素行 y 覆盖 [y, y+1)：上空隙 = 墨迹顶 - 框顶，下空隙 = 框底 - 墨迹底
    gap_top = top - box.top()
    gap_bottom = box.top() + box.height() - (bottom + 1)
    return gap_top - gap_bottom, round(gap_top, 1), round(gap_bottom, 1)
