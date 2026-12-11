"""线条图标（设计稿 10c-directions.html 的 ICON 表）与 logo 的渲染。"""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from papernest.interfaces.gui.paths import asset_path

ICON_PATHS: dict[str, str] = {
    "library": '<path d="M5 4h9l4 4v12H5z"/><path d="M14 4v4h4"/><path d="M8 12h7M8 15.5h7"/>',
    "inbox": '<path d="M4 13l2.5-8h11L20 13v6H4z"/><path d="M4 13h4.5l1.5 2.5h4l1.5-2.5H20"/>',
    "writing": '<path d="M15.5 4.5l4 4L9 19H5v-4z"/><path d="M13 7l4 4"/>',
    "word": '<path d="M5 4h14v16H5z"/><path d="M8 9l1.5 6 2.5-5 2.5 5L16 9"/>',
    "cite": '<path d="M7 7h4v4H8l-1 4M14 7h4v4h-3l-1 4"/>',
    "topic": '<path d="M5 5h14M5 10h14M5 15h9"/><path d="M5 20h6"/>',
    "up": '<path d="M12 16V5M7 10l5-5 5 5"/><path d="M5 19h14"/>',
    # 设置页八节（设计稿 10c-writing.html）
    "db": (
        '<ellipse cx="12" cy="6" rx="7" ry="2.5"/><path d="M5 6v12c0 1.4 3 2.5 7 2.5s7-1.1 7-2.5V6'
        'M5 12c0 1.4 3 2.5 7 2.5s7-1.1 7-2.5"/>'
    ),
    "key": '<circle cx="8" cy="14" r="3.5"/><path d="M10.5 11.5L19 3M15 7l2.5 2.5"/>',
    "user": '<circle cx="12" cy="8" r="3.5"/><path d="M5 20c1-4 4-6 7-6s6 2 7 6"/>',
    "vocab": (
        '<path d="M6 4h10a2 2 0 0 1 2 2v14H8a2 2 0 0 1-2-2z"/><path d="M6 18a2 2 0 0 1 2-2h10"/>'
    ),
    "cfg": (
        '<path d="M4 7h10M18 7h2M4 17h4M12 17h8"/><circle cx="16" cy="7" r="2"/>'
        '<circle cx="10" cy="17" r="2"/>'
    ),
    "ext": '<path d="M9 4h6v4h4v6h-4v6H9v-6H5V8h4z"/>',
    "tool": (
        '<path d="M14.5 5.5a4 4 0 0 0-5 5L4 16l4 4 5.5-5.5a4 4 0 0 0 5-5l-2.5 2.5-2.5-2.5z"/>'
    ),
    "chart": '<path d="M5 19V9M11 19V5M17 19v-7"/>',
    "settings": (
        '<circle cx="12" cy="12" r="3"/><path d="M12 3v2.5M12 18.5V21M3 12h2.5M18.5 12H21'
        'M5.6 5.6l1.8 1.8M16.6 16.6l1.8 1.8M5.6 18.4l1.8-1.8M16.6 7.4l1.8-1.8"/>'
    ),
}


def icon_svg(name: str, color: str) -> bytes:
    body = ICON_PATHS[name]
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">'
        f"{body}</svg>"
    ).encode()


@lru_cache(maxsize=64)
def _renderer(name: str, color: str) -> QSvgRenderer:
    return QSvgRenderer(QByteArray(icon_svg(name, color)))


def paint_icon(painter: QPainter, rect: QRectF, name: str, color: str) -> None:
    _renderer(name, color).render(painter, rect)


def logo_svg(size: int) -> bytes:
    """logo 源文件；32px 以下去掉纸上的两条横线（太小看不清，设计稿同此）。"""
    data = asset_path("logo.svg").read_text(encoding="utf-8")
    if size < 32:
        data = "\n".join(line for line in data.splitlines() if 'id="lines"' not in line)
    return data.encode()


def render_logo(size: int, device_pixel_ratio: float = 1.0) -> QImage:
    px = max(1, round(size * device_pixel_ratio))
    img = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(QByteArray(logo_svg(size))).render(painter, QRectF(0, 0, px, px))
    painter.end()
    img.setDevicePixelRatio(device_pixel_ratio)
    return img


def logo_pixmap(size: int, device_pixel_ratio: float = 1.0) -> QPixmap:
    return QPixmap.fromImage(render_logo(size, device_pixel_ratio))


def app_icon() -> QIcon:
    """窗口与任务栏图标：优先用生成好的多尺寸 ico，缺时现场渲染。"""
    ico = asset_path("papernest.ico")
    if ico.is_file():
        return QIcon(str(ico))
    icon = QIcon()
    for s in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(logo_pixmap(s))
    return icon
