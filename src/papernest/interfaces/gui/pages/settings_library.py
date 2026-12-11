"""设置 → 文献库（第 6 段约定）：当前库、最近的库与切换、打开其他库、新建库、关于。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QWidget

from papernest import __version__
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.dialogs.settings_dialogs import InitPlanDialog, NewLibraryDialog
from papernest.interfaces.gui.pages.settings import SettingsPage, SettingsPanel
from papernest.interfaces.gui.paths import log_dir
from papernest.interfaces.gui.text import CREDIT
from papernest.interfaces.gui.widgets.buttons import ActionButton
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.settings import SettingsCard, StatusPill, note_label
from papernest.services import settings as svc
from papernest.services.settings import InitPlan, LibraryInfo, RecentLibrary


def _same(a: str, b: str) -> bool:
    import os

    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


class LibraryPanel(SettingsPanel):
    def __init__(self, page: SettingsPage) -> None:
        super().__init__(page)
        self.info: LibraryInfo | None = None
        self.recent: list[RecentLibrary] = []
        body = self.build_frame("文献库")
        self.open_btn = ActionButton("打开其他库…")
        self.new_btn = ActionButton("新建库…")
        self.open_btn.clicked.connect(self.open_other)
        self.new_btn.clicked.connect(self.new_library)
        self.add_head_button(self.open_btn)
        self.add_head_button(self.new_btn)

        self.current_card = SettingsCard("当前库")
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(6)
        self.facts: dict[str, TextLine] = {}
        for i, (k, label) in enumerate(
            (
                ("name", "库名"),
                ("root", "位置"),
                ("format", "格式版本"),
                ("papers", "篇数"),
                ("vocab", "词表"),
            )
        ):
            grid.addWidget(TextLine(label, theme.font(13), theme.INK_2, height=24), i, 0)
            value = TextLine("…", theme.font(13), theme.INK, height=24)
            self.facts[k] = value
            grid.addWidget(value, i, 1)
        grid.setColumnStretch(1, 1)
        self.current_card.body_layout.addLayout(grid)
        body.addWidget(self.current_card)

        self.recent_card = SettingsCard(
            "最近的库", "切换后主窗口换成新库（不重启程序）；有任务在运行时会先问你。"
        )
        self.recent_box = QWidget()
        self.recent_layout = QGridLayout(self.recent_box)
        self.recent_layout.setContentsMargins(0, 0, 0, 0)
        self.recent_layout.setHorizontalSpacing(10)
        self.recent_layout.setVerticalSpacing(6)
        self.recent_card.body_layout.addWidget(self.recent_box)
        self.recent_rows: list[tuple[RecentLibrary, ActionButton | None]] = []
        self.remove_buttons: dict[str, ActionButton] = {}
        body.addWidget(self.recent_card)

        about = SettingsCard("关于")
        about.body_layout.addWidget(
            TextLine(
                f"PaperNest {__version__.split('.dev')[0]}",
                theme.font(13, weight=QFont.Weight.Medium),
                theme.INK,
                height=22,
            )
        )
        about.body_layout.addWidget(TextLine(CREDIT, theme.font(12.5), theme.INK_2, height=20))
        row = QHBoxLayout()
        self.log_btn = ActionButton("打开日志文件夹")
        self.log_btn.clicked.connect(self.open_logs)
        row.addWidget(self.log_btn)
        row.addStretch(1)
        about.body_layout.addLayout(row)
        about.body_layout.addWidget(note_label(f"日志在 {log_dir()}，不含密钥。", theme.INK_3, 12))
        body.addWidget(about)
        body.addStretch(1)

    # ---- 读 ----

    def load(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx

        def read() -> tuple[LibraryInfo, list[RecentLibrary]]:
            return svc.library_info(ctx), svc.recent_libraries()

        self.run(read, self._loaded)

    def _loaded(self, data: object) -> None:
        assert isinstance(data, tuple)
        info, recent = data
        self.info, self.recent = info, recent
        self.sub_line.set_text(f"{info.name} · {info.root} · 格式 v{info.format_version}")
        self.facts["name"].set_text(info.name)
        self.facts["root"].set_text(info.root)
        self.facts["format"].set_text(f"v{info.format_version}")
        self.facts["papers"].set_text(f"{info.papers} 篇")
        v = info.vocab
        self.facts["vocab"].set_text(
            f"标签 {v.tags} · 期刊 {v.journals} · 表征方法 {v.characterization}"
        )
        self._fill_recent()

    def _fill_recent(self) -> None:
        while self.recent_layout.count():
            item = self.recent_layout.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.hide()
                w.deleteLater()
        self.recent_rows = []
        self.remove_buttons = {}
        current = self.info.root if self.info else ""
        rows = self.recent or []
        if not rows:
            self.recent_layout.addWidget(
                TextLine("还没有记录", theme.font(13), theme.INK_3, height=24), 0, 0
            )
            return
        for i, r in enumerate(rows):
            color = theme.INK if r.exists else theme.INK_3
            self.recent_layout.addWidget(TextLine(r.path, theme.font(13), color, height=28), i, 0)
            btn: ActionButton | None = None
            if current and _same(r.path, current):
                self.recent_layout.addWidget(StatusPill("当前", "ok"), i, 1)
            elif not r.exists:
                self.recent_layout.addWidget(StatusPill("已不存在", "off"), i, 1)
            else:
                btn = ActionButton("切换")
                btn.clicked.connect(lambda p=r.path: self.switch_to(Path(p)))
                self.recent_layout.addWidget(btn, i, 1)
            if not (current and _same(r.path, current)):
                rm = ActionButton("移除")
                rm.setToolTip("只从这个列表里去掉，不删除文件夹")
                rm.clicked.connect(lambda _=False, p=r.path: self.forget(p))
                self.recent_layout.addWidget(rm, i, 2)
                self.remove_buttons[r.path] = rm
            self.recent_rows.append((r, btn))
        self.recent_layout.setColumnStretch(0, 1)

    def forget(self, path: str) -> None:
        def done(recent: object) -> None:
            assert isinstance(recent, list)
            self.recent = recent
            self._fill_recent()

        self.run(lambda: svc.forget_recent_library(path), done)

    # ---- 切换与新建 ----

    def switch_to(self, path: Path) -> None:
        self.page.request_switch(path)

    def pick_folder(self) -> Path | None:
        """系统目录对话框；测试里替换。"""
        folder = QFileDialog.getExistingDirectory(self.window(), "选择文献库文件夹")
        return Path(folder) if folder else None

    def open_other(self) -> None:
        path = self.pick_folder()
        if path is not None:
            self.switch_to(path)

    def ask_new_library(self) -> tuple[Path, str] | None:
        dlg = NewLibraryDialog(self.window())
        return dlg.value() if dlg.exec() == NewLibraryDialog.DialogCode.Accepted else None

    def confirm_init(self, plan: InitPlan) -> bool:
        dlg = InitPlanDialog(plan, self.window())
        return dlg.exec() == InitPlanDialog.DialogCode.Accepted

    def new_library(self) -> None:
        got = self.ask_new_library()
        if got is None:
            return
        path, name = got

        def planned(plan: object) -> None:
            assert isinstance(plan, InitPlan)
            if not self.confirm_init(plan):
                return
            self.run(lambda: svc.init_library(path, name), created)

        def created(info: object) -> None:
            assert isinstance(info, LibraryInfo)
            self.notify(f"已新建文献库“{info.name}”：{info.root}")
            if self.confirm("新建文献库", f"切换到新库“{info.name}”？", "切换"):
                self.switch_to(Path(info.root))

        self.run(lambda: svc.plan_init_library(path, name), planned)

    def open_logs(self) -> None:
        folder = log_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
