"""按墨迹居中画单行文字（规格 10c 第 3.3 节）。所有自绘控件都用这里的函数。

按 ascent/descent 居中时，墨迹不一定在正中；这里取字形轮廓的实际上下沿，让墨迹的
上下空隙相等。含汉字的串只按汉字的墨迹居中：拉丁字母的上伸（k、l）与下伸（y、p）
不参与，否则"复制 citekey"里的汉字会被 y 顶高（读者看的是汉字是否居中）。
"""

from __future__ import annotations

import re
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath


@lru_cache(maxsize=2048)
def _ink(font_key: str, text: str) -> tuple[float, float, float, float]:
    f = QFont()
    f.fromString(font_key)
    path = QPainterPath()
    path.addText(QPointF(0, 0), f, text)
    r = path.boundingRect()  # 相对基线：top 为负
    return r.left(), r.top(), r.width(), r.height()


_CJK = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")


def centering_basis(text: str) -> str:
    """决定竖直位置的那部分字：含汉字时只取汉字（全角标点墨迹高低不一，不算），否则整串。"""
    cjk = "".join(_CJK.findall(text))
    return cjk or text


def ink_rect(font: QFont, text: str) -> QRectF:
    """text 的墨迹框（坐标原点在基线起点）。空串返回空框。"""
    if not text.strip():
        return QRectF()
    x, y, w, h = _ink(font.toString(), text)
    return QRectF(x, y, w, h)


def baseline_for(rect: QRectF, font: QFont, text: str) -> float:
    """让 text 的墨迹（含汉字时为汉字的墨迹）在 rect 里上下居中的基线 y。"""
    ink = ink_rect(font, centering_basis(text))
    if ink.isEmpty():
        fm = QFontMetricsF(font)
        return rect.center().y() + (fm.ascent() - fm.descent()) / 2
    return rect.center().y() - (ink.top() + ink.height() / 2)


def draw_centered_text(
    painter: QPainter,
    rect: QRectF,
    text: str,
    font: QFont,
    color: QColor | str | None = None,
    *,
    align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignHCenter,
    elide: bool = True,
) -> QRectF:
    """在 rect 里画一行字：竖直按墨迹居中，水平按 align（左/中/右，按字宽）。

    返回实际画出的文字框（按字宽），供调用方摆放后面的元素。
    """
    fm = QFontMetricsF(font)
    shown = text
    if elide and fm.horizontalAdvance(text) > rect.width():
        shown = fm.elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
    width = fm.horizontalAdvance(shown)
    if align & Qt.AlignmentFlag.AlignHCenter:
        x = rect.left() + (rect.width() - width) / 2
    elif align & Qt.AlignmentFlag.AlignRight:
        x = rect.right() - width
    else:
        x = rect.left()
    # 用完整串的墨迹定基线：省略号截断后高度不变，同一控件里不跳动
    y = baseline_for(rect, font, text)
    painter.save()
    painter.setFont(font)
    if color is not None:
        painter.setPen(QColor(color))
    painter.drawText(QPointF(x, y), shown)
    painter.restore()
    return QRectF(x, rect.top(), width, rect.height())


def text_width(font: QFont, text: str) -> float:
    return QFontMetricsF(font).horizontalAdvance(text)
