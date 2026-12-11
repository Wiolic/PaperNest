"""笔记正文的 Markdown 显示（规格 10c 第 3.4 节）。

QTextDocument.setMarkdown（Qt 自带 md4c）；不渲染原始 HTML（转换前把 < 转义）；
[[citekey]] 转成 papernest://paper/<citekey>；链接不自动打开，在 anchorClicked 里只处理
本库文献与 http/https（先确认）。高度随内容，外层滚动区负责滚动。
"""

from __future__ import annotations

import re
import webbrowser
from pathlib import Path
from urllib.parse import quote, unquote

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import (
    QFont,
    QFontMetricsF,
    QImage,
    QImageReader,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import QFrame, QMessageBox, QSizePolicy, QTextBrowser, QWidget

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.text import flatten_scripts

PAPER_SCHEME = "papernest"
_WIKI = re.compile(r"\[\[([^\]|\n]+)(?:\|([^\]\n]*))?\]\]")


def prepare_markdown(text: str) -> str:
    """平排上下标 → 转义 < 与 &（不渲染原始 HTML）→ [[citekey]] 变本库链接。"""
    text = flatten_scripts(text)
    text = text.replace("&", "&amp;").replace("<", "&lt;")

    def link(m: re.Match[str]) -> str:
        ck = m.group(1).strip()
        label = (m.group(2) or ck).strip().replace("]", "")
        return f"[{label}]({PAPER_SCHEME}://paper/{quote(ck)})"

    return _WIKI.sub(link, text)


def paper_link_target(url: QUrl) -> str | None:
    """papernest://paper/<citekey> 的 citekey；不是本库链接返回 None。"""
    if url.scheme() != PAPER_SCHEME or url.host() != "paper":
        return None
    ck = unquote(url.path().lstrip("/"))
    return ck or None


class MarkdownView(QTextBrowser):
    """只读 Markdown，高度跟内容走（不出内部滚动条）。"""

    paper_link = Signal(str)

    def __init__(
        self,
        *,
        size: float = 14,
        line_height: int = 170,
        weight: QFont.Weight = QFont.Weight.Normal,
        color: str = theme.INK,
        heading_sizes: dict[int, float] | None = None,
        image_root: Path | None = None,
        tidy_lists: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        # 说明文档用：列表缩进与段落间距收紧、对齐（Qt 默认列表缩 40px、项间距忽大忽小）
        self._tidy = tidy_lists
        # 标题字号（px）按级别；默认各级都是 13（笔记正文里标题不抢眼）
        self._heading_sizes = heading_sizes or {}
        # 图片相对这个目录找（使用说明的配图）；图按 2 倍像素渲染，显示时缩到不超过正文宽
        self._image_root = image_root
        self._image_px: dict[str, tuple[int, int]] = {}
        self._image_fed: dict[str, int] = {}  # 已按多宽的像素放进文档资源
        if image_root is not None:
            self.setSearchPaths([str(image_root)])
        self._font = theme.font(size, weight=weight)
        # line_height 按 CSS 的意思（字号的百分比）；Qt 的比例行高乘的是字体行距，要换算
        natural = QFontMetricsF(self._font).height() / size
        self._line_height = round(line_height / natural)
        self._source = ""
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(
            f"QTextBrowser {{ background: transparent; border: none; color: {color};"
            f" {theme.qss_font(self._font)} }}"
        )
        self.document().setDocumentMargin(0)
        self.document().setDefaultFont(self._font)
        self.anchorClicked.connect(self._on_anchor)

    def source_text(self) -> str:
        return self._source

    def set_markdown(self, text: str) -> None:
        self._source = text
        self._image_fed.clear()  # setMarkdown 会清掉文档资源
        doc = self.document()
        doc.setDefaultFont(self._font)
        doc.setMarkdown(prepare_markdown(text), QTextDocument.MarkdownFeature.MarkdownDialectGitHub)
        if self._tidy:
            self._tidy_lists()
        self._style_blocks()
        self._fit_height()

    def _style_blocks(self) -> None:
        doc = self.document()
        cur = QTextCursor(doc)
        block = doc.begin()
        while block.isValid():
            cur.setPosition(block.position())
            fmt = QTextBlockFormat(block.blockFormat())
            fmt.setLineHeight(
                float(self._line_height), QTextBlockFormat.LineHeightTypes.ProportionalHeight.value
            )
            level = fmt.headingLevel()
            if level:
                fmt.setTopMargin(8)
                fmt.setBottomMargin(2)
            elif self._tidy and block.textList() is not None:
                fmt.setTopMargin(0)
                fmt.setBottomMargin(4)
            elif self._tidy:
                fmt.setTopMargin(4)
                fmt.setBottomMargin(6)
            cur.setBlockFormat(fmt)
            if level:
                cur.movePosition(
                    QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor
                )
                ch = QTextCharFormat()
                ch.setFontPointSize(self._heading_sizes.get(level, 13) * 0.75)
                ch.setFontWeight(QFont.Weight.DemiBold)
                cur.mergeCharFormat(ch)
            block = block.next()

    def _tidy_lists(self) -> None:
        """列表统一缩进一级 26px（编号/圆点落在正文左缘之内一点），各级同样处理。"""
        doc = self.document()
        doc.setIndentWidth(26)
        seen: set[int] = set()
        block = doc.begin()
        while block.isValid():
            lst = block.textList()
            if lst is not None and id(lst) not in seen:
                seen.add(id(lst))
                lf = lst.format()
                lf.setIndent(max(1, lf.indent()))
                lst.setFormat(lf)
            block = block.next()

    def _image_size(self, name: str) -> tuple[int, int] | None:
        if self._image_root is None:
            return None
        if name not in self._image_px:
            size = QImageReader(str(self._image_root / name)).size()
            if not size.isValid():
                return None
            self._image_px[name] = (size.width(), size.height())
        return self._image_px[name]

    def _feed_image(self, name: str, w: float) -> None:
        """按显示宽度平滑缩好再交给文档；否则 Qt 绘制时最近邻缩放，字边发毛。"""
        if self._image_root is None:
            return
        target = max(1, round(w * self.devicePixelRatioF()))
        if self._image_fed.get(name) == target:
            return
        src = QImage(str(self._image_root / name))
        if src.isNull():
            return
        scaled = src.scaledToWidth(target, Qt.TransformationMode.SmoothTransformation)
        self.document().addResource(
            QTextDocument.ResourceType.ImageResource.value, QUrl(name), scaled
        )
        self._image_fed[name] = target

    def _fit_images(self, avail: float) -> None:
        if self._image_root is None:
            return
        doc = self.document()
        cur = QTextCursor(doc)
        block = doc.begin()
        while block.isValid():
            for i, ch in enumerate(block.text()):
                if ch != "\ufffc":
                    continue
                cur.setPosition(block.position() + i)
                cur.setPosition(block.position() + i + 1, QTextCursor.MoveMode.KeepAnchor)
                fmt = cur.charFormat()
                if not fmt.isImageFormat():
                    continue
                img = fmt.toImageFormat()
                px = self._image_size(img.name())
                if px is None:
                    continue
                w = min(px[0] / 2, avail)
                self._feed_image(img.name(), w)
                img.setWidth(w)
                img.setHeight(w * px[1] / px[0])
                cur.setCharFormat(img)
                # 比例行高会乘到图片那一行上，撑出一大块空白：图片段用单倍行高
                bf = QTextBlockFormat(block.blockFormat())
                bf.setLineHeight(100.0, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
                bf.setTopMargin(6)
                bf.setBottomMargin(2)
                cur.setBlockFormat(bf)
            block = block.next()

    def _fit_height(self) -> None:
        doc = self.document()
        self._fit_images(max(10, self.viewport().width()))
        doc.setTextWidth(max(10, self.viewport().width()))
        self.setFixedHeight(max(1, int(doc.size().height() + 0.999)))

    def resizeEvent(self, e: object) -> None:  # noqa: N802
        super().resizeEvent(e)  # type: ignore[arg-type]
        self._fit_height()

    def sizeHint(self) -> QSize:
        return QSize(200, self.height())

    def _on_anchor(self, url: QUrl) -> None:
        ck = paper_link_target(url)
        if ck:
            self.paper_link.emit(ck)
            return
        if url.scheme() in ("http", "https"):
            ok = QMessageBox.question(
                self, "打开网址", f"用系统浏览器打开这个网址？\n{url.toString()}"
            )
            if ok == QMessageBox.StandardButton.Yes:
                webbrowser.open(url.toString())
