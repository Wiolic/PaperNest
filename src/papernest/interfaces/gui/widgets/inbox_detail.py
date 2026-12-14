"""收件页右侧的详情（规格 10c 第 5.3 节，第 4 段约定）：待审核、查新、待下载、入库失败
四种各一块面板，外加新入库用的底部操作条。新入库的正文就是文献页的 DetailPanel。

每块面板 = 渐变头部（色块、标题、来源说明）+ 正文（可滚动）+ 底部操作条。操作由页面接
（面板只发信号），所以这里没有服务调用。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.inbox_data import (
    FAILURE_TEXT,
    WANT_STATUS,
    ErrorView,
    ReviewView,
    WantView,
    action_text,
    relative_time,
    timedelta_text,
)
from papernest.interfaces.gui.library_data import has_cjk
from papernest.interfaces.gui.widgets.buttons import ActionButton, BarButton
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.detail import (
    CORNER_RESERVE,
    FactCell,
    FlowLayout,
    paint_gradient,
)
from papernest.interfaces.gui.widgets.inbox_list import KindBadge
from papernest.interfaces.gui.widgets.text import draw_centered_text

DIFF_INK = "#B5552F"


def wrap_label(text: str, font: QFont, color: str = theme.INK) -> QLabel:
    lab = QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)  # 标题、摘要来自外部，不当富文本
    lab.setWordWrap(True)
    lab.setFont(font)
    lab.setStyleSheet(f"color: {color}; background: transparent; {theme.qss_font(font)}")
    lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lab


def title_font(text: str) -> QFont:
    return theme.font(
        theme.FS_DETAIL_TITLE,
        weight=QFont.Weight.DemiBold,
        kind="cjk" if has_cjk(text) else "latin",
    )


class _Band(QWidget):
    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        paint_gradient(p, QRectF(self.rect()), 0)
        p.end()


class OkBar(QWidget):
    """底部操作条：一排按钮 + 右侧一句状态（"新入库 1 / 3 · 通过后跳到下一篇"）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(64)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(26, 13, 26, 13)
        self.row.setSpacing(10)
        self.buttons: dict[str, BarButton] = {}
        self.status = TextLine("", theme.font(12), theme.INK_3, height=38)
        self.status.setMinimumWidth(40)

    def set_buttons(self, specs: list[tuple[str, str, str, str]]) -> None:
        """specs：(键, 字, 快捷键提示, variant)。"""
        while self.row.count():
            it = self.row.takeAt(0)
            w = it.widget() if it is not None else None
            if w is not None and w is not self.status:
                w.deleteLater()
        self.buttons = {}
        for key, text, hint, variant in specs:
            b = BarButton(text, hint, variant=variant, large=True)
            self.buttons[key] = b
            self.row.addWidget(b)
        self.row.addStretch(1)
        self.row.addWidget(self.status)

    def set_status(self, text: str) -> None:
        self.status.set_text(text)
        self.status.setVisible(bool(text))  # 没有状态文字时不占位，按钮才排得下

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        # 底色 + 上沿分隔线：和正文分开，一眼能看到（10c 第 7 段验收）
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.PANEL_2))
        p.setPen(QPen(QColor(theme.LINE), 1))
        p.drawLine(0, 0, self.width(), 0)
        p.end()

    def set_busy(self, busy: bool) -> None:
        for b in self.buttons.values():
            b.setEnabled(not busy and b.property("allowed") is not False)

    def allow(self, key: str, ok: bool, why: str = "") -> None:
        b = self.buttons.get(key)
        if b is not None:
            b.setProperty("allowed", ok)
            b.setEnabled(ok)
            b.setToolTip(why or b.toolTip())


class KindPanel(QWidget):
    """一块收件详情：头部 + 正文 + 底部操作条。子类在 `fill` 里填内容。"""

    action = Signal(str)  # 操作条按钮的键

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.scroller = QScrollArea()
        self.scroller.setWidgetResizable(True)
        self.scroller.setFrameShape(QFrame.Shape.NoFrame)
        self.scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("kind-content")
        content.setStyleSheet("#kind-content { background: #FFFFFF; }")
        col = QVBoxLayout(content)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self.band = _Band()
        band = QVBoxLayout(self.band)
        band.setContentsMargins(26, 18, 26, 16)
        band.setSpacing(9)
        self.badge_holder = QWidget()
        self.badge_holder.setStyleSheet("background: transparent;")
        self.badges = FlowLayout(self.badge_holder)
        self.badges.setContentsMargins(0, 0, CORNER_RESERVE, 0)  # 右上角是整块详情的固定与 ×
        band.addWidget(self.badge_holder)
        self.title = wrap_label("", title_font("A"))
        band.addWidget(self.title)
        self.meta = wrap_label("", theme.font(theme.FS_META), theme.INK_2)
        band.addWidget(self.meta)
        self.tools_holder = QWidget()
        self.tools_holder.setStyleSheet("background: transparent;")
        self.tools = QHBoxLayout(self.tools_holder)
        self.tools.setContentsMargins(0, 0, 0, 0)
        self.tools.setSpacing(6)
        self.tool_buttons: dict[str, ActionButton] = {}
        band.addWidget(self.tools_holder)
        self.tools_holder.setVisible(False)
        col.addWidget(self.band)
        body = QWidget()
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(26, 16, 26, 24)
        self.body.setSpacing(12)
        col.addWidget(body, 1)
        self.scroller.setWidget(content)
        outer.addWidget(self.scroller, 1)
        self.ok = OkBar()
        outer.addWidget(self.ok)

    def set_head(self, badges: list[QWidget], title: str, meta: str) -> None:
        self.badges.clear()
        for b in badges:
            self.badges.addWidget(b)
        self.title.setText(title)
        f = title_font(title)
        self.title.setStyleSheet(
            f"color: {theme.INK}; background: transparent; {theme.qss_font(f)}"
        )
        self.meta.setText(meta)
        self.meta.setVisible(bool(meta))

    def clear_body(self) -> None:
        while self.body.count():
            it = self.body.takeAt(0)
            if it is None:
                continue
            w = it.widget()
            if w is not None:
                w.deleteLater()
            elif it.layout() is not None:
                _drop_layout(it.layout())
        self.scroller.verticalScrollBar().setValue(0)

    def set_tools(self, specs: list[tuple[str, str]]) -> None:
        """头部的次要按钮（26px，设计稿 .ctl .btn）：(键, 字)。"""
        _drop_layout(self.tools)
        self.tool_buttons = {}
        for key, text in specs:
            b = ActionButton(text)
            b.clicked.connect(lambda k=key: self.action.emit(k))
            self.tool_buttons[key] = b
            self.tools.addWidget(b)
        self.tools.addStretch(1)
        self.tools_holder.setVisible(bool(specs))

    def set_buttons(self, specs: list[tuple[str, str, str, str]]) -> None:
        self.ok.set_buttons(specs)
        for key, b in self.ok.buttons.items():
            b.clicked.connect(lambda k=key: self.action.emit(k))

    def add_text(self, text: str, *, size: float = 14, color: str = theme.INK) -> QLabel:
        lab = wrap_label(text, theme.font(size), color)
        self.body.addWidget(lab)
        return lab

    def add_heading(self, text: str) -> None:
        self.body.addWidget(
            TextLine(text, theme.font(12.5, weight=QFont.Weight.DemiBold), theme.INK_2, height=20)
        )


def _drop_layout(lay: Any) -> None:
    while lay.count():
        it = lay.takeAt(0)
        w = it.widget()
        if w is not None:
            w.deleteLater()
        elif it.layout() is not None:
            _drop_layout(it.layout())


# ---- 待审核 ----


class CompareCardView(QFrame):
    """疑似重复的一张对比卡；与另一张不同的字段标陶土色。"""

    def __init__(
        self, caption: str, rows: list[tuple[str, bool]], *, shaded: bool, parent: Any = None
    ) -> None:
        super().__init__(parent)
        self.setObjectName("cmp")
        bg = theme.PANEL if shaded else theme.CARD
        self.setStyleSheet(
            f"#cmp {{ background: {bg}; border: 1px solid {theme.LINE_2}; border-radius: 12px; }}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(4)
        lay.addWidget(wrap_label(caption, theme.font(11.5), theme.INK_3))
        for i, (text, diff) in enumerate(rows):
            f = (
                theme.font(14, weight=QFont.Weight.DemiBold, kind="latin")
                if i == 0
                else theme.font(13, kind="latin")
            )
            lay.addWidget(wrap_label(text, f, DIFF_INK if diff else theme.INK))
        lay.addStretch(1)


class SimilarityBar(QWidget):
    def __init__(self, value: float, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.value = max(0.0, min(1.0, value))
        self.setFixedHeight(22)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        lf = theme.font(12.5)
        draw_centered_text(
            p, QRectF(0, 0, 50, 22), "相似度", lf, theme.INK_2, align=Qt.AlignmentFlag.AlignLeft
        )
        pct = f"{round(self.value * 100)}%"
        vf = theme.font(12.5, weight=QFont.Weight.DemiBold, kind="latin")
        draw_centered_text(
            p,
            QRectF(self.width() - 44, 0, 44, 22),
            pct,
            vf,
            theme.INK,
            align=Qt.AlignmentFlag.AlignRight,
        )
        track = QRectF(58, 8, self.width() - 58 - 54, 6)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ECE8DF"))
        p.drawRoundedRect(track, 3, 3)
        p.setBrush(QColor(theme.ACCENT))
        p.drawRoundedRect(QRectF(track.left(), 8, track.width() * self.value, 6), 3, 3)
        p.end()


class ChoiceCard(QWidget):
    """一个决定项：圆点 + 名字 + 一行说明；选中时浅蓝边与底（设计稿 .choice label）。"""

    picked = Signal(str)

    def __init__(self, key: str, text: str, help_text: str, parent: Any = None) -> None:
        super().__init__(parent)
        self.key = key
        self.text = text
        self.help = help_text
        self.on = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(54 if help_text else 38)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(text)

    def set_on(self, on: bool) -> None:
        self.on = on
        self.update()

    def label_rect(self) -> QRectF:
        top = 9 if self.help else 0
        return QRectF(36, top, self.width() - 48, 20 if self.help else self.height())

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor(theme.PRIMARY if self.on else theme.LINE_2), 1))
        p.setBrush(QColor("#F3F8FD" if self.on else theme.CARD))
        p.drawRoundedRect(r, 10, 10)
        lr = self.label_rect()
        cy = lr.center().y()
        if self.on:
            p.setPen(QPen(QColor(theme.DEEP_BLUE), 4))
            p.setBrush(QColor(theme.CARD))
            p.drawEllipse(QRectF(14, cy - 5, 10, 10))
        else:
            p.setPen(QPen(QColor("#CFC9BC"), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(12.75, cy - 6.25, 12.5, 12.5))
        draw_centered_text(
            p, lr, self.text, theme.font(13), theme.INK, align=Qt.AlignmentFlag.AlignLeft
        )
        if self.help:
            draw_centered_text(
                p,
                QRectF(36, 29, self.width() - 48, 16),
                self.help,
                theme.font(11.5),
                theme.INK_3,
                align=Qt.AlignmentFlag.AlignLeft,
            )
        p.end()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self.picked.emit(self.key)


def _field_edit(value: Any, placeholder: str = "填写…") -> QLineEdit:
    e = QLineEdit("" if value in (None, "") else str(value))
    e.setPlaceholderText(placeholder)
    e.setFixedHeight(32)
    return e


class ReviewPanel(KindPanel):
    """按 review kind 渲染；决定项来自服务端的 `review.ACTIONS`（判别联合的 action 取值）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.view: ReviewView | None = None
        self.choices: dict[str, ChoiceCard] = {}
        self.chosen = ""
        self.primary = "submit"  # Enter 触发的按钮键
        self.inputs: dict[str, QLineEdit] = {}
        self.citekey_box: QComboBox | None = None
        self.error_line = TextLine("", theme.font(12.5), theme.DANGER, height=20)

    def fill(self, v: ReviewView, position: str) -> None:
        self.view = v
        self.clear_body()
        self.inputs = {}
        self.citekey_box = None
        self.set_head([KindBadge.for_kind("review"), KindBadge.sub(v.sub_kind)], v.headline, v.meta)
        if v.kind in ("duplicate", "meta_check") and v.new_card is not None:
            self._compare(v)
            if v.message and v.kind == "meta_check":
                self.add_text(v.message, size=13, color=theme.INK_2)
        elif v.kind == "fulltext_rewrite":
            for i, line in enumerate(v.rewrite_lines):
                self.add_text(
                    line, size=13.5 if i == 0 else 13, color=theme.INK if i == 0 else theme.INK_2
                )
        elif v.kind == "doi_unverified":
            for label, doi, title in v.dois:
                self.add_text(f"{label}：{doi}" + (f"\n{title}" if title else ""), size=13)
        elif v.kind == "si_pairing":
            if v.message:
                self.add_text(v.message, size=13, color=theme.INK_2)
            for ck, score, title in v.candidates:
                self.add_text(f"{ck}（{score:.2f}）" + (f"\n{title}" if title else ""), size=13)
        elif v.kind == "metadata_missing":
            self._form(v)
        elif v.message:
            self.add_text(v.message, size=13, color=theme.INK_2)
        if v.buttons:  # meta_check / fulltext_rewrite：每个决定一个按钮，不用选项卡
            self.choices = {}
            self.chosen = ""
            self.primary = next((k for k, _t, hint, _v in v.buttons if hint == "Enter"), "")
        else:
            self._choices(v)
            self.primary = "submit"
        self.error_line = TextLine("", theme.font(12.5), theme.DANGER, height=20)
        self.error_line.setVisible(False)
        self.body.addWidget(self.error_line)
        self.body.addStretch(1)
        if v.buttons:
            self.set_buttons([*v.buttons, ("later", "稍后", "S", "normal")])
        else:
            self.set_buttons([("submit", "提交", "Enter", "go"), ("later", "稍后", "S", "normal")])
        self.ok.set_status(position)

    def _compare(self, v: ReviewView) -> None:
        a = v.new_card
        b = v.lib_card
        assert a is not None
        fields_a = [a.title, " · ".join(x for x in (a.journal, a.year) if x), a.doi]
        fields_b = [b.title, " · ".join(x for x in (b.journal, b.year) if x), b.doi] if b else []
        grid = QHBoxLayout()
        grid.setSpacing(10)

        def rows(mine: list[str], other: list[str]) -> list[tuple[str, bool]]:
            out = []
            for i, t in enumerate(mine):
                if not t:
                    continue
                o = other[i] if i < len(other) else ""
                out.append(
                    (("DOI " + t) if i == 2 else t, bool(o) and o.casefold() != t.casefold())
                )
            return out

        grid.addWidget(CompareCardView(a.caption, rows(fields_a, fields_b), shaded=False), 1)
        if b is not None:
            grid.addWidget(CompareCardView(b.caption, rows(fields_b, fields_a), shaded=True), 1)
        self.body.addLayout(grid)
        if v.similarity is not None:
            self.body.addWidget(SimilarityBar(v.similarity))

    def _form(self, v: ReviewView) -> None:
        cur = v.current
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        fields: list[tuple[str, str, Any]] = []
        if v.is_web:
            fields.append(("title", "标题", cur.get("title")))
        fields += [
            ("year", "年份", cur.get("year")),
            ("journal", "期刊", cur.get("journal")),
            ("journal_abbr", "期刊缩写", None),
            ("condensed_title", "短标题（citekey 末段）", None),
        ]
        for i, (key, label, value) in enumerate(fields):
            need = v.missing == key
            cell = QVBoxLayout()
            cell.setSpacing(3)
            cell.addWidget(
                TextLine(
                    label + (" · 必填" if need else ""), theme.font(11), theme.INK_3, height=16
                )
            )
            e = _field_edit(value, "（不填保持原样）" if not need else "填写…")
            self.inputs[key] = e
            cell.addWidget(e)
            grid.addLayout(cell, i // 2, i % 2)
        self.body.addLayout(grid)

    def _choices(self, v: ReviewView) -> None:
        self.choices = {}
        box = QVBoxLayout()
        box.setSpacing(6)
        for act in v.actions:
            text, help_text = action_text(v.kind, act)
            card = ChoiceCard(act, text, help_text)
            card.picked.connect(self.pick)
            self.choices[act] = card
            box.addWidget(card)
            if act == "use_doi":
                found = next((d for _l, d, _t in reversed(v.dois)), "")
                e = _field_edit(found, "DOI")
                self.inputs["doi"] = e
                box.addWidget(e)
            if act == "bind":
                cb = QComboBox()
                cb.setEditable(True)
                cb.setFixedHeight(32)
                for ck, _s, _t in v.candidates:
                    cb.addItem(ck)
                self.citekey_box = cb
                box.addWidget(cb)
        self.body.addLayout(box)
        self.pick(v.actions[0] if v.actions else "")

    def pick(self, key: str) -> None:
        self.chosen = key
        for k, c in self.choices.items():
            c.set_on(k == key)

    def show_error(self, text: str) -> None:
        self.error_line.set_text(text)
        self.error_line.setVisible(bool(text))

    def decision(self) -> dict[str, Any]:
        """当前选中的决定（判别联合的一个变体）；参数取输入框，空的不传。"""
        v = self.view
        assert v is not None
        d: dict[str, Any] = {"action": self.chosen}
        if self.chosen == "use_doi":
            d["doi"] = self.inputs["doi"].text().strip()
        elif self.chosen == "bind" and self.citekey_box is not None:
            d["citekey"] = self.citekey_box.currentText().strip()
        elif self.chosen == "ingest" and v.kind == "metadata_missing":
            for key, e in self.inputs.items():
                t = e.text().strip()
                if not t:
                    continue
                if key == "year":
                    if not t.isdigit():
                        raise ValueError("年份要填四位数字")
                    d["year"] = int(t)
                else:
                    d[key] = t
        return d


# ---- 查新 ----


class HitPanel(KindPanel):
    def fill(self, hit: Any, position: str) -> None:
        self.clear_body()
        badges: list[QWidget] = [KindBadge.for_kind("hit")]
        meta = " · ".join(
            x for x in (hit.journal, str(hit.year) if hit.year else "", hit.doi or "") if x
        )
        self.set_head(badges, hit.title or hit.doi or hit.key, meta)
        facts = QHBoxLayout()
        facts.setSpacing(8)
        for label, value in (
            ("分类", hit.category or "—"),
            ("出版日期", hit.publication_date or "—"),
            ("开放获取", "是" if hit.is_oa else ("否" if hit.is_oa is False else "未知")),
        ):
            cell = FactCell(label)
            cell.set_value(value)
            facts.addWidget(cell, 1)
        self.body.addLayout(facts)
        if hit.authors:
            names = ", ".join(hit.authors[:6]) + (" 等" if len(hit.authors) > 6 else "")
            self.add_text(names, size=12.5, color=theme.INK_2)
        if hit.abstract:
            self.add_heading("摘要")
            self.add_text(hit.abstract, size=14)
        else:
            self.add_text("这条候选没有摘要。", size=13, color=theme.INK_3)
        self.body.addStretch(1)
        self.set_tools(
            [("open", "打开原文"), ("export", "导出 RIS/BibTeX…")]
        )  # 操作条放不下五个按钮
        self.set_buttons(
            [
                ("meta", "只入题录（无 PDF）", "", "go"),
                ("want", "下载 PDF 入库", "", "go"),  # Enter 仍是它；提示省掉，操作条放不下
                ("dismiss", "忽略", "", "normal"),
                ("later", "稍后", "S", "normal"),
            ]
        )
        self.ok.buttons["want"].setToolTip("Enter")
        self.ok.set_status("")


# ---- 待下载 ----


class AssistPanel(QFrame):
    """协助下载运行中的状态（规格 09 第 8.3 节）：扩展状态灯、暂停横幅、逐篇状态、进度。"""

    stop_requested = Signal()
    open_settings = Signal()  # login_failed 暂停时的"打开设置"
    STATE_TEXT = {
        "waiting": "排队中",
        "opened": "已打开",
        "claimed": "正在取",
        "handoff": "浏览器已下载",
        "caught": "已接住",
        "failed": "未取到",
        "left": "未接住",
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("assist")
        self.setStyleSheet(
            f"#assist {{ background: {theme.PANEL}; border: 1px solid {theme.LINE_2};"
            f" border-radius: 12px; }}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(6)
        head = QHBoxLayout()
        self.light = TextLine("", theme.font(12.5, weight=QFont.Weight.DemiBold), height=22)
        head.addWidget(self.light, 1)
        self.stop = BarButton("结束本次", variant="danger")
        self.stop.clicked.connect(self.stop_requested)
        head.addWidget(self.stop)
        lay.addLayout(head)
        self.paused = wrap_label("", theme.font(12.5), theme.DANGER)
        lay.addWidget(self.paused)
        self.settings_btn = ActionButton("打开设置")
        self.settings_btn.clicked.connect(self.open_settings)
        self.settings_btn.setVisible(False)
        srow = QHBoxLayout()
        srow.addWidget(self.settings_btn)
        srow.addStretch(1)
        lay.addLayout(srow)
        self.items = wrap_label("", theme.font(12.5), theme.INK)
        lay.addWidget(self.items)
        self.progress = TextLine("", theme.font(12), theme.INK_2, height=20)
        lay.addWidget(self.progress)

    def set_live(self, live: dict[str, Any], now: datetime | None = None) -> None:
        now = now or datetime.now()
        ext = live.get("extension") or {}
        status = ext.get("status")
        seen = ext.get("last_seen_at")
        fresh = False
        if seen:
            try:
                fresh = (now - datetime.fromisoformat(str(seen))).total_seconds() <= 60
            except ValueError:
                fresh = False
        paused = live.get("paused")
        if status == "listening" and isinstance(paused, dict):
            # 暂停后扩展不再来问，"最近一次连接"会变旧；此时说"等待连接"是误导
            light, color = "● 已暂停（见下方提示）", theme.DANGER
        elif status == "listening" and fresh:
            light, color = "● 扩展已连接", theme.SUCCESS
        elif status == "listening":
            light, color = "● 等待扩展连接（Edge 是否已打开？扩展是否已启用？）", "#9A7A1F"
        elif status == "port_busy":
            light, color = "● 扩展接收端未启动（端口被占用），本次只能手动下载", "#9A7A1F"
        elif status == "stopped":
            light, color = "● 已结束", theme.INK_3
        else:
            light, color = "● 未使用扩展：请在打开的页面上手动点下载", theme.INK_3
        self.light.set_text(light)
        self.light.set_color(color)
        self.paused.setText(str(paused.get("hint", "")) if isinstance(paused, dict) else "")
        self.paused.setVisible(bool(paused))
        self.settings_btn.setVisible(
            isinstance(paused, dict) and paused.get("reason") == "login_failed"
        )
        lines = []
        caught = 0
        items = live.get("items") or []
        for it in items:
            state = str(it.get("state", ""))
            caught += state == "caught"
            via = {"extension": "扩展", "watch": "手动"}.get(str(it.get("via")), "")
            outcome = FAILURE_TEXT.get(str(it.get("outcome")), "") if it.get("outcome") else ""
            tail = " · ".join(x for x in (via, outcome, it.get("citekey") or "") if x)
            title = str(it.get("title") or it.get("doi") or "")
            lines.append(
                f"{self.STATE_TEXT.get(state, state)}　{title}" + (f"（{tail}）" if tail else "")
            )
        self.items.setText("\n".join(lines))
        parts = [f"已接住 {caught} / {len(items)}"]
        nxt = ext.get("next_claim_at")
        if nxt:
            try:
                secs = (datetime.fromisoformat(str(nxt)) - now).total_seconds()
                if secs > 0:
                    parts.append(f"下一篇约 {timedelta_text(secs)} 后")
            except ValueError:
                pass
        deadline = live.get("deadline_at")
        if deadline:
            try:
                secs = (datetime.fromisoformat(str(deadline)) - now).total_seconds()
                parts.append(f"剩余 {timedelta_text(secs)}")
            except ValueError:
                pass
        self.progress.set_text(" · ".join(parts))


class WantPanel(KindPanel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.assist = AssistPanel()
        self.assist.setVisible(False)
        self.status_line = wrap_label("", theme.font(12), theme.INK_2)
        self.view: WantView | None = None

    def fill(self, v: WantView, position: str) -> None:
        self.view = v
        it = v.item
        # 面板常驻：先摘下来，免得 clear_body 删掉
        for w in (self.assist, self.status_line):
            w.setParent(None)
        self.clear_body()
        badges: list[QWidget] = [KindBadge.for_kind("want")]
        if it.status == "failed":
            badges.append(KindBadge.sub("下载失败"))
        meta = " · ".join(x for x in (it.journal, str(it.year) if it.year else "", it.doi) if x)
        self.set_head(badges, it.title or it.doi or it.id, meta)
        s = v.status
        st = [
            f"今日机构/扩展下载 {s.today_institutional} / {s.daily_limit}",
            f"今日开放获取 {s.today_oa}",
            "扩展已配对" if s.extension_paired else "扩展未配对（设置 → 浏览器扩展）",
        ]
        if s.watch_dir:
            st.append(f"监视目录 {s.watch_dir}" + ("" if s.watch_dir_exists else "（不存在）"))
        if not s.contact_email_set:
            st.append("联系邮箱未设置（开放获取下载需要）")
        self.status_line = wrap_label("　·　".join(st), theme.font(12), theme.INK_2)
        self.body.addWidget(self.status_line)
        self.body.addWidget(self.assist)
        facts = QHBoxLayout()
        facts.setSpacing(8)
        reason = FAILURE_TEXT.get(it.failure_reason or "", it.failure_reason or "—")
        for label, value in (
            ("状态", WANT_STATUS.get(it.status, it.status)),
            ("尝试次数", str(it.attempts)),
            ("失败原因", reason if it.status == "failed" else "—"),
            ("来源", it.source_field or "—"),
        ):
            cell = FactCell(label)
            cell.set_value(value)
            facts.addWidget(cell, 1)
        self.body.addLayout(facts)
        if it.detail:
            self.add_text(it.detail, size=12.5, color=theme.INK_3)
        self.add_text(
            "协助下载会在你的默认浏览器里逐个打开文献页面；请保持 Edge 已登录出版商"
            "（机构登录）。遇到人机验证或登录页时会暂停，请在该页面处理。",
            size=12.5,
            color=theme.INK_2,
        )
        self.body.addStretch(1)
        tools = [
            ("assist_all", f"协助下载全部想要的（{v.wanted_total}）"),
            ("oa", "下载开放获取"),
        ]
        if it.status == "failed":
            tools.append(("reset", "重置为想要"))
        self.set_tools(tools)
        self.tool_buttons["assist_all"].setEnabled(v.wanted_total > 0)
        self.set_buttons(
            [
                ("assist", "协助下载", "Enter", "go"),
                ("dismiss", "忽略", "", "normal"),
                ("later", "稍后", "S", "normal"),
            ]
        )
        self.ok.allow("assist", bool(it.doi), "" if it.doi else "没有 DOI，不能协助下载")
        self.ok.set_status(position)

    def set_live(self, live: dict[str, Any] | None) -> None:
        self.assist.setVisible(live is not None)
        if live is not None:
            self.assist.set_live(live)


# ---- 入库失败 ----


class ErrorPanel(KindPanel):
    def fill(self, v: ErrorView, position: str) -> None:
        self.clear_body()
        e = v.entry
        where = "源文件还在收件夹" if v.source_found else "源文件已不在收件夹"
        self.set_head(
            [KindBadge.for_kind("error")],
            e.original_name,
            " · ".join(x for x in (f"{relative_time(e.at)}失败", where) if x),
        )
        self.add_heading("原因")
        self.add_text(e.detail or "（没有记录原因）", size=14)
        if not v.source_found:
            self.add_text(
                "源文件不在库的收件夹里（可能是从别处拖入的，或已被移走）。把文件重新拖进来即可重试；"
                "也可以把这条移到回收区。",
                size=12.5,
                color=theme.INK_2,
            )
        self.body.addStretch(1)
        self.set_buttons(
            [
                ("retry", "重试", "Enter", "go"),
                ("discard", "移到回收区", "", "danger"),
                ("later", "稍后", "S", "normal"),
            ]
        )
        self.ok.allow("retry", v.source_found, "" if v.source_found else "源文件已不在收件夹")
        self.ok.set_status(position)
