"""综述块（规格 10c 第 5.4 节，第 5 段约定）。

侧栏"主题"列 `list_topics`；主区头部 + 左编辑右预览 + 底部状态条。读文件、校验、起草预览、
保存、导出都在工作线程；主线程只管界面。库里的主题文件只有用户点"保存"并确认 diff 后才写。
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.dialogs.tags import PlanDialog
from papernest.interfaces.gui.dialogs.topic_dialogs import (
    NewTopicDialog,
    NewTopicInput,
    SaveDiffDialog,
    mono_font,
)
from papernest.interfaces.gui.pages.writing import WritingPage, WritingPanel
from papernest.interfaces.gui.widgets.buttons import ActionButton
from papernest.interfaces.gui.widgets.common import LinkLine, TextLine
from papernest.interfaces.gui.widgets.markdown import MarkdownView
from papernest.interfaces.gui.widgets.paper_list import EmptyState
from papernest.interfaces.gui.widgets.writing import SideItem, SideRows
from papernest.services import jobs, topics
from papernest.services.papers import PaperSelection

CHECK_DELAY_MS = 500
LINE_COLOR = "#EBE6DB"
BAR_BG = "#FCFBF8"
MAX_MISSING_LINKS = 8
# 与 services.topics 的 [[citekey]] 口径一致（别名、锚点只取前面的 citekey）
_WIKI = re.compile(r"\[\[([^\[\]\n|#]+?)\s*(?:[|#][^\[\]\n]*)?\]\]")


def _u16(text: str, index: int) -> int:
    """Python 字符下标 → Qt 的 UTF-16 位置（生僻字占两个单位）。"""
    return len(text[:index].encode("utf-16-le")) // 2


class CiteHighlighter(QSyntaxHighlighter):
    """[[citekey]] 蓝字蓝底；库里找不到的红字红底。"""

    def __init__(self, document: Any) -> None:
        super().__init__(document)
        self.missing: set[str] = set()
        self.ok_format = QTextCharFormat()
        self.ok_format.setForeground(QColor(theme.DEEP_BLUE))
        self.ok_format.setBackground(QColor(theme.SEL_BG))
        self.bad_format = QTextCharFormat()
        self.bad_format.setForeground(QColor(theme.DANGER))
        self.bad_format.setBackground(QColor(theme.DANGER_BG))

    def set_missing(self, missing: set[str]) -> None:
        if missing != self.missing:
            self.missing = set(missing)
            self.rehighlight()

    def highlightBlock(self, text: str) -> None:  # noqa: N802
        for m in _WIKI.finditer(text):
            fmt = self.bad_format if m.group(1).strip() in self.missing else self.ok_format
            start = _u16(text, m.start())
            self.setFormat(start, _u16(text, m.end()) - start, fmt)


class TopicEditor(QPlainTextEdit):
    def __init__(self) -> None:
        super().__init__()
        self.highlighter = CiteHighlighter(self.document())
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFont(mono_font(13))
        self.setStyleSheet(
            f"QPlainTextEdit {{ background: {theme.CARD}; border: none; padding: 12px 16px;"
            f" color: {theme.INK}; {theme.qss_font(mono_font(13))} }}"
        )
        self.setTabStopDistance(28)

    def jump_to(self, citekey: str) -> bool:
        """把光标移到该 [[citekey]] 第一次出现处并选中、聚焦；没找到返回 False。"""
        text = self.toPlainText()
        for m in _WIKI.finditer(text):
            if m.group(1).strip() == citekey:
                cur = self.textCursor()
                cur.setPosition(_u16(text, m.start()))
                cur.setPosition(_u16(text, m.end()), QTextCursor.MoveMode.KeepAnchor)
                self.setTextCursor(cur)
                self.setFocus()
                self.ensureCursorVisible()
                return True
        return False


def _fit(line: TextLine) -> TextLine:
    """状态条里的字按内容定宽（TextLine 默认横向拉伸）。"""
    line.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    line.setFixedWidth(line.sizeHint().width())
    return line


class TopicsPanel(WritingPanel):
    def __init__(self, page: WritingPage) -> None:
        super().__init__(page)
        self.topics: list[topics.TopicInfo] = []
        self.current = ""  # 当前主题名；新建未保存时是用户填的名字
        self.has_file = False
        self.loaded_text = ""  # 上次载入/保存的文字；dirty = 编辑器文字不同于它
        self.check: topics.TopicCheck | None = None
        self.pending_job: tuple[str, str] | None = None  # (job_id, 主题名)：等起草结果
        self._gen = 0  # 校验代次
        self._load_gen = 0  # 读文件代次
        self.check_timer = QTimer(self)
        self.check_timer.setSingleShot(True)
        self.check_timer.setInterval(CHECK_DELAY_MS)
        self.check_timer.timeout.connect(self._run_check)
        self._build()
        self._side = self._build_side()

    # ---- 界面 ----

    def _build_side(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(4)
        head = QHBoxLayout()
        head.setContentsMargins(10, 0, 10, 0)
        head.addWidget(
            TextLine("主题", theme.font(12, weight=QFont.Weight.DemiBold), theme.INK_3, height=22)
        )
        self.new_link = LinkLine("新建")
        self.new_link.clicked.connect(self.new_topic)
        head.addWidget(self.new_link)
        lay.addLayout(head)
        self.side_rows = SideRows()
        self.side_rows.clicked.connect(self._on_side_click)
        lay.addWidget(self.side_rows)
        lay.addStretch(1)
        return w

    def side_widget(self) -> QWidget:
        return self._side

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(12)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)

        self.empty = EmptyState()
        self.empty.set_text("还没有综述", "点左侧“主题”旁的“新建”，从标签或关键词开始")
        self.stack.addWidget(self.empty)

        content = QWidget()
        col = QVBoxLayout(content)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(8)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.title_line = TextLine(
            "", theme.font(theme.FS_PAGE_TITLE, weight=QFont.Weight.Bold), theme.INK, height=30
        )
        self.sub_line = TextLine("", theme.font(12.5), theme.INK_3, height=18)
        titles.addWidget(self.title_line)
        titles.addWidget(self.sub_line)
        head.addLayout(titles, 1)
        self.export_btn = ActionButton("导出 docx")
        self.draft_btn = ActionButton("LLM 起草…")
        self.save_btn = ActionButton("保存", primary=True)
        for b in (self.export_btn, self.draft_btn, self.save_btn):
            head.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
        self.export_btn.clicked.connect(self.export_docx)
        self.draft_btn.clicked.connect(self.draft_current)
        self.save_btn.clicked.connect(self.save)
        col.addLayout(head)

        card = QWidget()
        card.setObjectName("topic-card")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        card.setStyleSheet(
            f"#topic-card {{ background: {theme.CARD}; border: 1px solid {theme.LINE};"
            f" border-radius: 12px; }}"
        )
        cl = QVBoxLayout(card)
        cl.setContentsMargins(1, 1, 1, 1)
        cl.setSpacing(0)
        split = QHBoxLayout()
        split.setSpacing(0)
        self.editor = TopicEditor()
        self.editor.textChanged.connect(self._on_edit)
        split.addWidget(self.editor, 1)
        rule = QFrame()
        rule.setFixedWidth(1)
        rule.setStyleSheet(f"background: {LINE_COLOR};")
        split.addWidget(rule)
        self.preview = MarkdownView(size=14)
        self.preview.paper_link.connect(self.open_paper)
        holder = QWidget()
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(18, 14, 18, 14)
        hl.addWidget(self.preview)
        hl.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(holder)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")
        holder.setStyleSheet("background: transparent;")
        split.addWidget(scroll, 1)
        cl.addLayout(split, 1)
        cl.addWidget(self._build_bar())
        col.addWidget(card, 1)
        self.stack.addWidget(content)
        self.content = content
        self.stack.setCurrentWidget(self.empty)
        self._refresh_ui()

    def _build_bar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("topic-bar")
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        bar.setStyleSheet(
            f"#topic-bar {{ background: {BAR_BG}; border-top: 1px solid {LINE_COLOR};"
            f" border-bottom-left-radius: 11px; border-bottom-right-radius: 11px; }}"
        )
        bar.setFixedHeight(38)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(16, 0, 16, 0)
        lay.setSpacing(6)
        self.count_line = _fit(TextLine("引用 0 篇", theme.font(12.5), theme.INK_2, height=20))
        lay.addWidget(self.count_line)
        self.missing_label = _fit(TextLine("", theme.font(12.5), theme.DANGER, height=20))
        lay.addWidget(self.missing_label)
        self.missing_box = QHBoxLayout()
        self.missing_box.setSpacing(8)
        lay.addLayout(self.missing_box)
        self.missing_links: list[LinkLine] = []
        lay.addStretch(1)
        self.dirty_line = _fit(
            TextLine("有未保存的修改", theme.font(12.5), theme.NOTE_INK, height=20)
        )
        lay.addWidget(self.dirty_line)
        return bar

    # ---- 状态 ----

    @property
    def dirty(self) -> bool:
        return bool(self.current) and self.editor.toPlainText() != self.loaded_text

    def _modified_label(self) -> str:
        info = next((t for t in self.topics if t.slug == self.current), None)
        if info is None or not self.has_file:
            return "尚未保存"
        try:
            when = datetime.fromisoformat(info.modified).astimezone().strftime("%m-%d")
        except ValueError:
            return "上次保存 ?"
        return f"上次保存 {when}"

    def _refresh_ui(self) -> None:
        if not self.current:
            self.stack.setCurrentWidget(self.empty)
            return
        self.stack.setCurrentWidget(self.content)
        self.title_line.set_text(self.current)
        n = len(self.check.citekeys) if self.check else 0
        self.sub_line.set_text(f"引用 {n} 篇 · {self._modified_label()}")
        self.count_line.set_text(f"引用 {n} 篇")
        _fit(self.count_line)
        missing = self.check.missing if self.check else []
        self.missing_label.set_text(f"{len(missing)} 篇找不到：" if missing else "")
        _fit(self.missing_label)
        for w in self.missing_links:
            self.missing_box.removeWidget(w)
            w.deleteLater()
        self.missing_links = []
        for key in missing[:MAX_MISSING_LINKS]:
            link = LinkLine(key)
            link.clicked.connect(lambda k=key: self.editor.jump_to(k))
            self.missing_box.addWidget(link)
            self.missing_links.append(link)
        if len(missing) > MAX_MISSING_LINKS:
            more = _fit(TextLine("……", theme.font(12.5), theme.INK_3, height=20))
            self.missing_box.addWidget(more)
            self.missing_links.append(more)  # type: ignore[arg-type]
        self.dirty_line.setVisible(self.dirty)
        self.side_rows.set_active(self.current if self.has_file else "")

    def _set_side_items(self) -> None:
        self.side_rows.set_items(
            [SideItem(t.slug, t.slug, trailing=f"{t.citekeys} 篇") for t in self.topics]
        )
        self.side_rows.set_active(self.current if self.has_file else "")

    # ---- 钩子 ----

    def on_session(self) -> None:
        self.current = ""
        self.has_file = False
        self.loaded_text = ""
        self.check = None
        self.pending_job = None
        self.editor.setPlainText("")
        self.topics = []
        self._set_side_items()
        self._refresh_ui()
        if self.session is not None:
            self.reload_topics()

    def on_shown(self) -> None:
        if self.session is not None:
            self.reload_topics()

    def on_jobs_idle(self) -> None:
        if self.session is None:
            return
        self.reload_topics()
        if self.pending_job is not None:
            self._fetch_draft()

    def can_leave(self) -> bool:
        if not self.dirty:
            return True
        ans = self.ask_unsaved()
        if ans == "discard":
            self._discard()
            return True
        if ans == "save":
            # 保存要先预览 diff、在工作线程里写，做不到同步返回：留在原处，保存完成后用户再切
            self.save()
        return False

    # ---- 可在测试里替换的提问 ----

    def ask_unsaved(self) -> str:
        """有未保存修改时问：返回 "save" / "discard" / "cancel"。"""
        box = QMessageBox(self.window())
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("综述有未保存的修改")
        box.setText(f"“{self.current}”有未保存的修改，怎么处理？")
        save = box.addButton("保存", QMessageBox.ButtonRole.AcceptRole)
        discard = box.addButton("放弃修改", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save:
            return "save"
        if clicked is discard:
            return "discard"
        return "cancel"

    def confirm_replace(self) -> bool:
        ans = QMessageBox.question(
            self.window(),
            "替换编辑器内容",
            f"“{self.current}”有未保存的修改，用新内容替换吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return ans == QMessageBox.StandardButton.Yes

    def confirm_save(self, plan: topics.TopicSavePlan) -> bool:
        dlg = SaveDiffDialog(plan, self.window())
        return dlg.exec() == SaveDiffDialog.DialogCode.Accepted

    def ask_new_topic(self, fixed_name: str | None = None) -> NewTopicInput | None:
        dlg = NewTopicDialog(fixed_name=fixed_name, parent=self.window())
        if dlg.exec() != NewTopicDialog.DialogCode.Accepted:
            return None
        return dlg.value()

    def confirm_digest(self, digest: topics.Digest, draft: bool) -> bool:
        notes = [f"疑似重复：{d.a} 与 {d.b}" for d in digest.duplicates]
        notes += list(digest.warnings)
        keys = [p.citekey for p in digest.papers][:20]
        n = len(digest.papers)
        dlg = PlanDialog(
            "让 LLM 起草" if draft else "新建综述",
            f"命中 {n} 篇文献",
            keys,
            n,
            ok_text="开始起草" if draft else "载入编辑器",
            notes=notes,
            parent=self.window(),
        )
        return dlg.exec() == PlanDialog.DialogCode.Accepted

    # ---- 主题列表与载入 ----

    def reload_topics(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        self.run(lambda: topics.list_topics(ctx), self._on_topics)

    def _on_topics(self, result: Any) -> None:
        self.topics = list(result)
        self._set_side_items()
        if not self.current and self.topics:
            self.open_topic(self.topics[0].slug)
        else:
            self._refresh_ui()

    def _on_side_click(self, key: str) -> None:
        if key == self.current:
            return
        if self.dirty:
            ans = self.ask_unsaved()
            if ans == "cancel":
                self.side_rows.set_active(self.current if self.has_file else "")
                return
            if ans == "save":
                self.save(after=lambda: self.open_topic(key))
                return
        self.open_topic(key)

    def open_topic(self, slug: str) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        self._load_gen += 1
        gen = self._load_gen

        def done(text: Any) -> None:
            if gen == self._load_gen:
                self._install(slug, str(text), baseline=str(text), has_file=True)

        self.run(lambda: topics.read_topic(ctx, slug), done)

    def _install(self, name: str, text: str, *, baseline: str, has_file: bool) -> None:
        """把 name 与文字放进编辑器；baseline 是"已保存"的版本，不同于 text 即未保存态。"""
        self.current = name
        self.has_file = has_file
        self.loaded_text = baseline
        self.check = None
        self.editor.setPlainText(text)
        self.editor.moveCursor(QTextCursor.MoveOperation.Start)
        self._set_side_items()
        self._refresh_ui()
        self._run_check()

    def _discard(self) -> None:
        if self.has_file:
            self.editor.setPlainText(self.loaded_text)
        else:
            self.current = ""
            self.editor.setPlainText("")
            self.check = None
        self._refresh_ui()

    # ---- 编辑、校验、预览 ----

    def _on_edit(self) -> None:
        if not self.current:
            return
        self.dirty_line.setVisible(self.dirty)
        self.check_timer.start()

    def _run_check(self) -> None:
        self.check_timer.stop()
        if self.session is None or not self.current:
            return
        ctx = self.session.ctx
        text = self.editor.toPlainText()
        self._gen += 1
        gen = self._gen

        def done(result: Any) -> None:
            if gen != self._gen:
                return  # 期间又改了，丢弃过期结果
            self.check = result
            self.editor.highlighter.set_missing(set(result.missing))
            self.preview.set_markdown(text)
            self._refresh_ui()

        self.run(lambda: topics.check_topic(ctx, text), done)

    # ---- 保存 ----

    def save(self, after: Any = None) -> None:
        if self.session is None or not self.current:
            return
        ctx = self.session.ctx
        name = self.current
        text = self.editor.toPlainText()

        def planned(plan: Any) -> None:
            if not self.confirm_save(plan):
                return

            def applied(_path: Any) -> None:
                self._saved(plan, text)
                if after is not None:
                    after()

            self.run(lambda: topics.apply_save_topic(ctx, plan), applied)

        self.run(lambda: topics.plan_save_topic(ctx, name, text), planned)

    def _saved(self, plan: topics.TopicSavePlan, sent: str) -> None:
        # 以"发出去的文字"为基线：期间继续编辑的内容仍算未保存
        self.current = plan.slug
        self.has_file = True
        self.loaded_text = sent
        self.reload_topics()
        self._refresh_ui()
        self.notify("已保存")

    # ---- 新建与起草 ----

    def new_topic(self) -> None:
        if self.session is None:
            return
        inp = self.ask_new_topic(None)
        if inp is not None:
            self._start(inp)

    def draft_current(self) -> None:
        if self.session is None:
            return
        if not self.current:
            self.new_topic()
            return
        inp = self.ask_new_topic(self.current)
        if inp is not None:
            self._start(NewTopicInput(self.current, inp.tags, inp.keyword_regex, True))

    def _selection(self, inp: NewTopicInput) -> PaperSelection:
        return PaperSelection(tags=inp.tags, keyword_regex=inp.keyword_regex or None)

    def _start(self, inp: NewTopicInput) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        sel = self._selection(inp)

        def done(digest: Any) -> None:
            if not self.confirm_digest(digest, inp.draft):
                return
            if inp.draft:
                params = topics.DraftParams(name=inp.name, selection=sel)
                job_id = self.session.runner.submit("topic_draft", params.model_dump(mode="json"))
                self.pending_job = (job_id, inp.name)
                self.notify("已开始起草，进度见左下角任务卡")
                return
            lines = [f"# {inp.name}", ""] + [f"- [[{p.citekey}]] {p.title}" for p in digest.papers]
            self._load_new(inp.name, "\n".join(lines) + "\n")

        self.run(lambda: topics.build_digest(ctx, sel), done)

    def _load_new(self, name: str, text: str) -> None:
        """新内容载入编辑器（未保存态）；当前有未保存修改时先问是否替换。"""
        if self.dirty and not self.confirm_replace():
            return
        same = bool(self.current) and name == self.current and self.has_file
        self._install(
            name,
            text,
            baseline=self.loaded_text if same else "",
            has_file=same,
        )

    def _fetch_draft(self) -> None:
        if self.session is None or self.pending_job is None:
            return
        ctx = self.session.ctx
        job_id, name = self.pending_job

        def done(rec: Any) -> None:
            if self.pending_job is None or self.pending_job[0] != job_id:
                return
            if rec.status in ("queued", "running"):
                return  # 还没结束，下次任务空闲时再取
            self.pending_job = None
            if rec.status == "succeeded" and rec.result:
                result = topics.DraftResult.model_validate(rec.result)
                self._load_new(name, result.markdown)
            else:
                err = rec.error or {}
                self.notify("起草没有成功：" + str(err.get("message") or rec.message or rec.status))

        self.run(lambda: jobs.get_job(ctx, job_id), done)

    # ---- 导出 ----

    def export_docx(self) -> None:
        if self.session is None or not self.current:
            return
        if not self.has_file:
            self.notify("还没有保存，请先保存再导出")
            return
        ctx = self.session.ctx
        name = self.current

        def done(res: Any) -> None:
            self.notify(f"已导出：{res.path}")
            folder = Path(res.path).parent
            if self.ask_reveal(folder):
                self.run(lambda: ctx.opener(folder), lambda _r: None)

        self.run(lambda: topics.export_topic_docx(ctx, name), done)

    def ask_reveal(self, folder: Path) -> bool:
        """导出后问是否打开所在文件夹（第 5 段待决 8 的裁决）；测试里替换。"""
        ans = QMessageBox.question(
            self.window(),
            "已导出",
            f"已导出到 {folder}。打开所在文件夹？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return ans == QMessageBox.StandardButton.Yes
