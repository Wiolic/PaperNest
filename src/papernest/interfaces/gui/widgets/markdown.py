"""笔记正文的 Markdown 显示（规格 10c 第 3.4 节）。

QTextDocument.setMarkdown（Qt 自带 md4c）；不渲染原始 HTML（转换前把 < 转义）；
[[citekey]] 转成 papernest://paper/<citekey>；链接不自动打开，在 anchorClicked 里只处理
本库文献与 http/https（先确认）。高度随内容，外层滚动区负责滚动。
"""

from __future__ import annotations

import re
import webbrowser
from urllib.parse import quote, unquote

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import (
    QFont,
    QFontMetricsF,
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
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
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
        doc = self.document()
        doc.setDefaultFont(self._font)
        doc.setMarkdown(prepare_markdown(text), QTextDocument.MarkdownFeature.MarkdownDialectGitHub)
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
            cur.setBlockFormat(fmt)
            if level:
                cur.movePosition(
                    QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor
                )
                ch = QTextCharFormat()
                ch.setFontPointSize(13 * 0.75)
                ch.setFontWeight(QFont.Weight.DemiBold)
                cur.mergeCharFormat(ch)
            block = block.next()

    def _fit_height(self) -> None:
        doc = self.document()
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
