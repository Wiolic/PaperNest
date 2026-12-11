"""笔记 Markdown 显示（规格 10c 第 3.4 节）：不渲染原始 HTML、[[citekey]] 变本库链接。"""

from __future__ import annotations

from PySide6.QtCore import QUrl

from papernest.interfaces.gui.widgets.markdown import (
    MarkdownView,
    paper_link_target,
    prepare_markdown,
)


def test_prepare_markdown_escapes_html_and_links() -> None:
    out = prepare_markdown("见 [[2024-JACS-X]] 与 [[2023-Y|另一篇]] <script>RuO<sub>2</sub> & Co²⁺")
    assert "<" not in out
    assert "[2024-JACS-X](papernest://paper/2024-JACS-X)" in out
    assert "[另一篇](papernest://paper/2023-Y)" in out
    assert "RuO2" in out and "Co2+" in out and "&amp;" in out


def test_paper_link_target() -> None:
    assert paper_link_target(QUrl("papernest://paper/2024-JACS-X")) == "2024-JACS-X"
    assert paper_link_target(QUrl("https://example.org/x")) is None


def test_view_renders_plain_and_emits_paper_link(qtbot) -> None:  # type: ignore[no-untyped-def]
    v = MarkdownView()
    qtbot.addWidget(v)
    v.resize(300, 10)
    v.set_markdown("**粗体** <b>不是标签</b> [[2024-JACS-X]]")
    text = v.toPlainText()
    assert "粗体" in text and "<b>不是标签</b>" in text
    assert v.height() > 10
    with qtbot.waitSignal(v.paper_link, timeout=1000) as b:
        v.anchorClicked.emit(QUrl("papernest://paper/2024-JACS-X"))
    assert b.args == ["2024-JACS-X"]
