"""中文在控件里上下居中（规格 10c 第 3.3 节）：离屏渲染，扫描墨迹上下沿，空隙差 ≤ 1px。

后续各段新增的自绘控件（标签胶囊、筛选、收件色块、分类行、添加条、操作条按钮…）都要加进来。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QRectF, Qt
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


# ---- 第 2 段：文献页的自绘控件 ----


@pytest.mark.parametrize("text", ["析氧", "水电解", "CO2RR", "原位表征"])
def test_tag_chip(qtbot, text: str) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.chips import TagChip

    c = TagChip(text, theme.tag_style(text, None))
    qtbot.addWidget(c)

    def clear() -> None:
        c.label = ""

    diff, top, bottom = gap_diff(c, c.label_rect(), clear)
    _check(f"标签 {text}", diff, top, bottom)


@pytest.mark.parametrize(
    "text", ["全部", "★4 以上", "有研究笔记", "仅顶刊", "有 PDF", "仅题录", "年份 ▾"]
)
@pytest.mark.parametrize("checked", [False, True])
def test_filter_chip(qtbot, text: str, checked: bool) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.chips import FilterChip

    c = FilterChip(text, checked=checked)
    qtbot.addWidget(c)

    def clear() -> None:
        c.label = ""

    diff, top, bottom = gap_diff(c, c.label_rect(), clear)
    _check(f"筛选 {text}", diff, top, bottom)


@pytest.mark.parametrize("text", ["固定", "已固定"])
def test_detail_tool_chip(qtbot, text: str) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.detail import ToolChip

    c = ToolChip(text)
    c.set_on(text == "已固定")
    qtbot.addWidget(c)

    def clear() -> None:
        c.label = ""

    diff, top, bottom = gap_diff(c, c.label_rect(), clear)
    _check(f"详情按钮 {text}", diff, top, bottom)


def test_link_line(qtbot) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.common import LinkLine

    w = LinkLine("管理")
    qtbot.addWidget(w)

    def clear() -> None:
        w.label = ""

    diff, top, bottom = gap_diff(w, QRectF(w.rect()), clear)
    _check("管理链接", diff, top, bottom)


def test_table_header_cells(qtbot) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.paper_list import COLUMNS, PaperListModel, PaperTable

    model = PaperListModel()
    t = PaperTable(model)
    t.resize(900, 300)
    qtbot.addWidget(t)
    t.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    t.show()
    h = t.header_view
    for i in range(len(COLUMNS)):
        for hover in (-1, i):
            h.hover = hover
            saved = list(h.labels)
            box = h.label_rect(i)

            def clear(i: int = i) -> None:
                h.labels[i] = ""
                h.viewport().update()

            diff, top, bottom = gap_diff(h, box, clear)
            h.labels[:] = saved
            _check(f"列头 {COLUMNS[i][1]}", diff, top, bottom)


def test_compact_header_cells(qtbot) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.paper_list import CompactHeader, PaperListModel

    h = CompactHeader(PaperListModel())
    h.resize(420, 28)
    qtbot.addWidget(h)
    for i in range(len(h.KEYS)):
        saved = list(h.labels)

        def clear(i: int = i) -> None:
            h.labels[i] = ""

        diff, top, bottom = gap_diff(h, h.label_rect(i), clear)
        h.labels[:] = saved
        _check(f"紧凑列头 {h.KEYS[i][1]}", diff, top, bottom)


@pytest.mark.parametrize("active", [False, True])
def test_sidebar_tag_row(qtbot, active: bool) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.library_data import TagInfo
    from papernest.interfaces.gui.widgets.tag_list import NAME_LEFT, ROW_H, TagListView

    v = TagListView()
    v.resize(184, 80)
    qtbot.addWidget(v)
    v.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    v.show()
    v.tag_model.set_tags([TagInfo("原位表征", 39, None)])
    v.set_active("原位表征" if active else None)
    box = QRectF(NAME_LEFT, 0, 90, ROW_H)

    def clear() -> None:
        v.tag_model.set_tags([TagInfo("", 39, None)])

    diff, top, bottom = gap_diff(v.viewport(), box, clear)
    _check("侧栏标签行", diff, top, bottom)


def test_inline_row_tags(qtbot) -> None:  # type: ignore[no-untyped-def]
    """列表行里委托画的标签：与 TagChip 同一画法，按行内的整像素位置量。"""
    from PySide6.QtGui import QPainter

    from papernest.interfaces.gui.widgets.chips import TAG_H, paint_tag, tag_width

    class Row(QWidget):
        name = "膜电极"

        def paintEvent(self, event: object) -> None:  # noqa: N802
            p = QPainter(self)
            p.fillRect(self.rect(), theme.CARD)
            w = tag_width("膜电极")
            paint_tag(p, QRectF(8, 33, w, TAG_H), self.name, theme.tag_style("膜电极", None))
            p.end()

    r = Row()
    r.resize(200, 62)
    qtbot.addWidget(r)

    def clear() -> None:
        r.name = ""

    diff, top, bottom = gap_diff(r, QRectF(8, 33, 60, TAG_H), clear)
    _check("行内标签", diff, top, bottom)


# ---- 第 3 段：文献页编辑的自绘控件 ----


@pytest.mark.parametrize("text", ["析氧", "CO2RR", "原位表征"])
def test_removable_tag_chip(qtbot, text: str) -> None:  # type: ignore[no-untyped-def]
    """可删标签：字按墨迹居中；× 不算进字的框。"""
    from papernest.interfaces.gui.widgets.chips import TagChip

    c = TagChip(text, theme.tag_style(text, None), removable=True)
    qtbot.addWidget(c)
    assert c.label_rect().right() <= c.x_rect().left() + 1

    def clear() -> None:
        c.label = ""

    diff, top, bottom = gap_diff(c, c.label_rect(), clear)
    _check(f"可删标签 {text}", diff, top, bottom)


@pytest.mark.parametrize("on", [False, True])
def test_add_tag_chip(qtbot, on: bool) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.chips import AddTagChip

    c = AddTagChip()
    c.set_on(on)
    qtbot.addWidget(c)

    def clear() -> None:
        c.label = ""

    # 只量字：左右各让出虚线框
    box = QRectF(c.rect()).adjusted(4, 0, -4, 0)
    diff, top, bottom = gap_diff(c, box, clear)
    _check("+ 标签", diff, top, bottom)


@pytest.mark.parametrize(
    ("text", "primary", "caret", "enabled"),
    [
        ("打开 PDF", True, False, True),
        ("打开 SI", False, False, False),
        ("复制 citekey", False, False, True),
        ("插入到 Word", False, False, True),
        ("更多", False, True, True),
        ("已复制", False, False, True),
        ("保存", True, False, True),
        ("放弃", False, False, True),
        ("找 PDF", True, False, True),
        ("附上 PDF…", False, False, True),
        ("按全文重写笔记", False, False, True),
        ("导入题录…", False, False, True),
        ("导出 RIS/BibTeX…", False, False, True),
    ],
)
def test_action_button(qtbot, text: str, primary: bool, caret: bool, enabled: bool) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.buttons import BUTTON_H, ActionButton

    b = ActionButton(text, primary=primary, caret=caret)
    b.setEnabled(enabled)
    qtbot.addWidget(b)
    assert b.height() == BUTTON_H

    def clear() -> None:
        b.label = ""

    diff, top, bottom = gap_diff(b, b.label_rect(), clear)
    _check(f"按钮 {text}", diff, top, bottom)


@pytest.mark.parametrize("kind", ["head", "tag", "new"])
def test_tag_picker_rows(qtbot, kind: str) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.dialogs.tag_picker import Option, TagPicker
    from papernest.interfaces.gui.library_data import TagInfo

    picker = TagPicker([TagInfo("配位化学", 9, None)], theme.tag_styler({}), [])
    qtbot.addWidget(picker)
    picker.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    row = {"head": Option("head", "常用"), "tag": Option("tag", "配位化学", 9)}.get(
        kind, Option("new", "配位")
    )
    lst = picker.list
    lst.resize(236, 40)
    lst.set_options([row])
    lst.current = -1  # 不画选中底，只量字
    box = lst.label_rect(0)

    def clear() -> None:
        lst.options = [Option(row.kind, "", row.count)] if kind != "new" else []
        lst.update()

    if kind == "new":
        # "新建标签"行：前缀与引号里的名字整体量
        def clear_new() -> None:
            lst.options = []
            lst.update()

        diff, top, bottom = gap_diff(lst, box, clear_new)
    else:
        diff, top, bottom = gap_diff(lst, box, clear)
    _check(f"候选行 {kind}", diff, top, bottom)


def test_note_edit_hint(qtbot) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.detail import EDIT_HINT

    t = TextLine(EDIT_HINT, theme.font(11.5), height=26)
    t.resize(220, 26)
    qtbot.addWidget(t)
    diff, top, bottom = gap_diff(t, QRectF(t.rect()), lambda: t.set_text(""))
    _check("编辑提示", diff, top, bottom)


# ---- 第 4 段：收件页的自绘控件 ----


@pytest.mark.parametrize(
    ("kind", "sub"),
    [
        ("new", ""),
        ("review", ""),
        ("hit", ""),
        ("want", ""),
        ("error", ""),
        ("", "重复"),
        ("", "下载失败"),
    ],
)
def test_kind_badge(qtbot, kind: str, sub: str) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.inbox_list import KindBadge

    b = KindBadge.sub(sub) if sub else KindBadge.for_kind(kind)
    qtbot.addWidget(b)

    def clear() -> None:
        b.label = ""

    diff, top, bottom = gap_diff(b, b.label_rect(), clear)
    _check(f"色块 {kind or sub}", diff, top, bottom)


@pytest.mark.parametrize("key", ["all", "new", "review", "hit", "want", "error"])
@pytest.mark.parametrize("active", [False, True])
def test_category_rows(qtbot, monkeypatch: pytest.MonkeyPatch, key: str, active: bool) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets import inbox_list
    from papernest.interfaces.gui.widgets.inbox_list import CategoryRows

    c = CategoryRows()
    c.resize(184, c.sizeHint().height())
    qtbot.addWidget(c)
    c.set_counts({"all": 11, "new": 3, "review": 3, "hit": 2, "want": 2, "error": 1})
    c.set_active(key if active else ("new" if key == "all" else "all"))
    box = c.label_rect(key)

    def clear() -> None:
        monkeypatch.setattr(
            inbox_list,
            "CATEGORIES",
            tuple((k, "" if k == key else n) for k, n in inbox_list.CATEGORIES),
        )

    diff, top, bottom = gap_diff(c, box, clear)
    _check(f"分类行 {key}", diff, top, bottom)


@pytest.mark.parametrize("part", ["title", "hint"])
def test_add_bar(qtbot, monkeypatch: pytest.MonkeyPatch, part: str) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets import inbox_list
    from papernest.interfaces.gui.widgets.inbox_list import AddBar

    a = AddBar()
    a.resize(820, a.height())  # 窄于 full_width() 时两行字收起，只留图标
    qtbot.addWidget(a)
    a.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    a.show()
    assert not a.compact
    box = a.title_rect() if part == "title" else a.hint_rect()

    def clear() -> None:
        monkeypatch.setattr(inbox_list, "ADD_TITLE" if part == "title" else "ADD_HINT", "")

    diff, top, bottom = gap_diff(a, box, clear)
    _check(f"添加条 {part}", diff, top, bottom)


@pytest.mark.parametrize(
    ("text", "key", "variant"),
    [
        ("通过", "Enter", "go"),
        ("提交", "Enter", "go"),
        ("稍后", "S", "normal"),
        ("删掉", "", "danger"),
        ("移到回收区", "", "danger"),
        ("加入待下载", "Enter", "go"),
        ("下载 PDF 入库", "Enter", "go"),
        ("只入题录（无 PDF）", "", "go"),
        ("按查到的入库", "Enter", "go"),
        ("按文件的入库", "", "normal"),
        ("仍然入库", "", "normal"),
        ("按全文重写", "Enter", "go"),
        ("保留现有笔记", "", "normal"),
        ("忽略", "", "normal"),
    ],
)
@pytest.mark.parametrize("large", [False, True])
def test_bar_button(qtbot, text: str, key: str, variant: str, large: bool) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.buttons import BarButton

    b = BarButton(text, key, variant=variant, large=large)
    qtbot.addWidget(b)
    box = b.label_rect()

    def clear() -> None:
        b.label = ""

    diff, top, bottom = gap_diff(b, box, clear)
    _check(f"操作条按钮 {text}", diff, top, bottom)


@pytest.mark.parametrize("on", [False, True])
@pytest.mark.parametrize("help_text", ["", "把它当作新文献入库"])
def test_choice_card(qtbot, on: bool, help_text: str) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.inbox_detail import ChoiceCard

    c = ChoiceCard("skip", "跳过，不入库", help_text)
    c.resize(420, c.height())
    qtbot.addWidget(c)
    c.set_on(on)

    def clear() -> None:
        c.text = ""

    diff, top, bottom = gap_diff(c, c.label_rect(), clear)
    _check("决定项", diff, top, bottom)


# ---- 第 5 段：写作页 ----


@pytest.mark.parametrize("active", [False, True])
@pytest.mark.parametrize(
    ("label", "icon", "trailing"),
    [
        ("Word", "word", ""),
        ("引文献", "cite", ""),
        ("综述", "topic", ""),
        ("单原子 CO2RR", None, "14 篇"),
        ("配位环境的不对称… · 今天", None, ""),
    ],
)
def test_writing_side_rows(
    qtbot, active: bool, label: str, icon: str | None, trailing: str
) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.writing import SideItem, SideRows

    rows = SideRows()
    rows.resize(184, 40)
    rows.set_items([SideItem("k", label, icon, trailing)])
    rows.set_active("k" if active else "")
    qtbot.addWidget(rows)
    box = rows.label_rect(0)

    def clear() -> None:
        rows.items = [SideItem("k", "", icon, trailing)]

    diff, top, bottom = gap_diff(rows, box, clear)
    _check(f"写作侧栏行 {label}", diff, top, bottom)


@pytest.mark.parametrize("part", ["value", "caption"])
@pytest.mark.parametrize(("value", "caption"), [("12", "处引用"), ("尚未使用", "当前样式")])
def test_stat_cell(qtbot, part: str, value: str, caption: str) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.writing import StatCell

    c = StatCell(caption)
    c.resize(150, 62)
    c.set_value(value)
    qtbot.addWidget(c)
    box = c.value_rect() if part == "value" else c.caption_rect()

    def clear() -> None:
        if part == "value":
            c.value = ""
        else:
            c.caption = ""

    diff, top, bottom = gap_diff(c, box, clear)
    _check(f"状态格 {value}/{caption} {part}", diff, top, bottom)


@pytest.mark.parametrize("verdict", ["support", "contradict", "unclear"])
def test_verdict_badge(qtbot, verdict: str) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.writing import VerdictBadge

    b = VerdictBadge(verdict)
    qtbot.addWidget(b)

    def clear() -> None:
        b.label = ""

    diff, top, bottom = gap_diff(b, b.label_rect(), clear)
    _check(f"判断色块 {b.label}", diff, top, bottom)


@pytest.mark.parametrize(
    ("prefix", "value", "dot", "part"),
    [
        ("样式", "ACS", False, "prefix"),
        ("样式", "ACS", False, "value"),
        ("样式", "GB/T 7714 顺序编码", False, "value"),
        ("", "第三章 单原子催化 v4.docx", True, "value"),
    ],
)
def test_select_button(qtbot, prefix: str, value: str, dot: bool, part: str) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.writing import SelectButton

    b = SelectButton(prefix, value, dot=dot)
    qtbot.addWidget(b)
    box = b.prefix_rect() if part == "prefix" else b.value_rect()

    left = b._left()

    def clear() -> None:
        if part == "prefix":
            b._left = lambda: left  # type: ignore[method-assign]  # 值的位置不动
            b.prefix = ""
        else:
            b.value = ""

    diff, top, bottom = gap_diff(b, box, clear)
    _check(f"下拉 {prefix}{value} {part}", diff, top, bottom)


@pytest.mark.parametrize("part", ["title", "meta", "number", "trailing"])
@pytest.mark.parametrize("danger", [False, True])
def test_item_row(qtbot, part: str, danger: bool) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.writing import ItemRow

    r = ItemRow(
        "单原子镍位点的配位壳层调控", "Joule · 2025", number="[1]", trailing="3 处", danger=danger
    )
    r.resize(360, 48)
    qtbot.addWidget(r)
    box = {
        "title": r.title_rect(),
        "meta": r.meta_rect(),
        "number": r.number_rect(),
        "trailing": r.trailing_rect(),
    }[part]

    def clear() -> None:
        setattr(r, part, " ")  # 空格：不画字，但各段的位置不变

    diff, top, bottom = gap_diff(r, box, clear)
    _check(f"条目行 {part}", diff, top, bottom)


@pytest.mark.parametrize(
    ("text", "tone"),
    [
        ("已设置（系统凭据库）", "ok"),
        ("未设置", "off"),
        ("已配对", "ok"),
        ("当前", "ok"),
        ("已不存在", "warn"),
    ],
)
def test_status_pill(qtbot, text: str, tone: str) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.settings import StatusPill

    pill = StatusPill(text, tone)
    qtbot.addWidget(pill)
    box = pill.label_rect()

    def clear() -> None:
        pill.label = ""

    diff, top, bottom = gap_diff(pill, box, clear)
    _check(f"状态色块 {text}", diff, top, bottom)


@pytest.mark.parametrize("active", [False, True])
@pytest.mark.parametrize(
    ("label", "icon"),
    [
        ("文献库", "db"),
        ("LLM 密钥", "key"),
        ("课题说明", "user"),
        ("词表", "vocab"),
        ("库配置", "cfg"),
        ("浏览器扩展", "ext"),
        ("维护", "tool"),
        ("用量", "chart"),
    ],
)
def test_settings_side_rows(qtbot, active: bool, label: str, icon: str) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.writing import SideItem, SideRows

    rows = SideRows()
    rows.resize(184, 40)
    rows.set_items([SideItem("k", label, icon)])
    rows.set_active("k" if active else "")
    qtbot.addWidget(rows)
    box = rows.label_rect(0)

    def clear() -> None:
        rows.items = [SideItem("k", "", icon)]

    diff, top, bottom = gap_diff(rows, box, clear)
    _check(f"设置侧栏行 {label}", diff, top, bottom)


@pytest.mark.parametrize("text", ["标签词表", "期刊与顶刊", "近 7 天", "全部"])
def test_settings_card_title_and_label(qtbot, text: str) -> None:  # type: ignore[no-untyped-def]
    from PySide6.QtGui import QFont

    line = TextLine(text, theme.font(14.5, weight=QFont.Weight.DemiBold), theme.INK, height=22)
    line.resize(200, 22)
    qtbot.addWidget(line)

    def clear() -> None:
        line.set_text("")

    diff, top, bottom = gap_diff(line, QRectF(line.rect()), clear)
    _check(f"卡片标题 {text}", diff, top, bottom)


def test_help_link(qtbot, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets import sidebar

    w = sidebar.HelpLink()
    w.resize(184, w.height())
    qtbot.addWidget(w)

    def clear() -> None:
        monkeypatch.setattr(sidebar, "HELP_TEXT", "")

    diff, top, bottom = gap_diff(w, w.label_rect(), clear)
    _check("侧栏使用说明", diff, top, bottom)


# ---- 10e 验收修整：导入题录对话框、任务对话框 ----


@pytest.mark.parametrize("text", ["按摘要写简版笔记（约 3 次 LLM）", "只入题录"])
@pytest.mark.parametrize("checked", [False, True])
def test_check_box(qtbot, text: str, checked: bool) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.widgets.check import CheckBox

    c = CheckBox(text)
    c.setChecked(checked)
    c.resize(c.sizeHint())
    qtbot.addWidget(c)
    diff, top, bottom = gap_diff(c, c.label_rect(), lambda: c.setText(""))
    _check(f"勾选框 {text}", diff, top, bottom)


def test_meta_import_header_cells(qtbot) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.dialogs.meta_import import COLUMNS, MetaTable

    t = MetaTable([])
    t.resize(900, 200)
    qtbot.addWidget(t)
    t.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    t.show()
    h = t.header_view
    for i in range(1, len(COLUMNS)):
        saved = list(h.labels)

        def clear(i: int = i) -> None:
            h.labels[i] = ""
            h.viewport().update()

        diff, top, bottom = gap_diff(h, h.label_rect(i), clear)
        h.labels[:] = saved
        _check(f"导入题录列头 {COLUMNS[i]}", diff, top, bottom)


@pytest.mark.parametrize(
    ("text", "col"),
    [("虚构的中文题录：示例合金", 1), ("无 DOI", 4), ("新", 5), ("无效", 5)],
)
def test_meta_import_cells(qtbot, text: str, col: int) -> None:  # type: ignore[no-untyped-def]
    """表格行里的中文：标题、"无 DOI"、判定色块。"""
    from papernest.interfaces.gui.dialogs.meta_import import MetaTable
    from papernest.services.ingest_meta import MetaPlanItem

    verdict = "invalid" if text == "无效" else "new"
    item = MetaPlanItem(key="k", title=text if col == 1 else "T", verdict=verdict)  # type: ignore[arg-type]
    t = MetaTable([item])
    t.resize(900, 120)
    qtbot.addWidget(t)
    t.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    t.show()
    rect = QRectF(t.visualRect(t.model().index(0, col)))
    rect.setHeight(rect.height() - 1)  # 底边分隔线不算
    if col == 5:
        from papernest.interfaces.gui.widgets.inbox_list import BADGE_H

        top = float(int(rect.top() + (rect.height() - BADGE_H) / 2))
        rect = QRectF(rect.left() + 8, top, rect.width() - 16, BADGE_H)

    def clear() -> None:
        if col == 1:
            t.plan_items[0] = item.model_copy(update={"title": " "})
        elif col == 4:
            t.plan_items[0] = item.model_copy(update={"doi": " "})
        else:
            t.plan_items[0] = item.model_copy(update={"verdict": "zz"})
        t.viewport().update()

    if col == 5:
        from papernest.interfaces.gui.dialogs import meta_import

        # 色块底色留着，只去掉字：把判定文字换成空串
        saved = dict(meta_import.VERDICT_TEXT)

        def clear_badge() -> None:
            meta_import.VERDICT_TEXT[verdict] = ""
            t.viewport().update()

        try:
            diff, top_gap, bottom_gap = gap_diff(t.viewport(), rect, clear_badge)
        finally:
            meta_import.VERDICT_TEXT.clear()
            meta_import.VERDICT_TEXT.update(saved)
    else:
        diff, top_gap, bottom_gap = gap_diff(t.viewport(), rect, clear)
    _check(f"导入题录格 {text}", diff, top_gap, bottom_gap)


@pytest.mark.parametrize(
    ("text", "sub"),
    [("新建一条虚构的题录", ""), ("入库：无", ""), ("文件第 3 条", "疑似重复")],
)
def test_job_result_row(qtbot, text: str, sub: str) -> None:  # type: ignore[no-untyped-def]
    from papernest.interfaces.gui.dialogs.jobs_dialog import ResultRow
    from papernest.interfaces.gui.jobs_data import ResultLine

    r = ResultRow(ResultLine(text, sub))
    r.resize(420, r.height())
    qtbot.addWidget(r)
    box = QRectF(r.rect())

    def clear() -> None:
        r.line = ResultLine("", "")

    diff, top, bottom = gap_diff(r, box, clear)
    _check(f"结果行 {text}", diff, top, bottom)
