"""首次无库（第 6 段约定）：启动时找不到库或库打不开时弹出。

打开已有库（系统目录对话框）、新建库（plan → 确认 → 建）、最近的库（存在的可点）、退出。
读写（最近列表、建库）在工作线程里做，对话框等结果时转本地事件循环。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEventLoop
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QDialog, QFileDialog, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from papernest.core.errors import PaperNestError
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.dialogs.settings_dialogs import InitPlanDialog, NewLibraryDialog
from papernest.interfaces.gui.text import APP_NAME
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.settings import note_label
from papernest.interfaces.gui.worker import run_in_thread
from papernest.services import settings as svc
from papernest.services.settings import InitPlan, LibraryInfo, RecentLibrary


def wait_for(fn: Callable[[], Any]) -> Any:
    """在工作线程里做 fn，本线程转事件循环等结果；出错原样抛出。"""
    loop = QEventLoop()
    box: dict[str, Any] = {}

    def done(r: object) -> None:
        box["ok"] = r
        loop.quit()

    def fail(e: BaseException) -> None:
        box["err"] = e
        loop.quit()

    run_in_thread(fn, done, fail)
    if not box:
        loop.exec()
    if "err" in box:
        raise box["err"]
    return box["ok"]


class FirstRunDialog(QDialog):
    def __init__(self, reason: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(APP_NAME)
        self.setMinimumWidth(520)
        self.chosen: Path | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 18)
        lay.setSpacing(10)
        lay.addWidget(
            TextLine(
                "没有打开文献库",
                theme.font(18, weight=QFont.Weight.Bold),
                theme.INK,
                height=28,
            )
        )
        lay.addWidget(note_label("打开一个已有的文献库，或新建一个。", theme.INK_2, 13))
        if reason:
            lay.addWidget(note_label(reason, theme.INK_3, 12))
        self.error = note_label("", theme.DANGER, 12.5)
        self.error.setVisible(False)
        lay.addWidget(self.error)
        row = QHBoxLayout()
        self.open_btn = QPushButton("打开已有库…")
        self.new_btn = QPushButton("新建库…")
        self.new_btn.setProperty("primary", True)
        for b in (self.open_btn, self.new_btn):
            b.setFixedHeight(32)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.open_btn.clicked.connect(self.open_existing)
        self.new_btn.clicked.connect(self.new_library)
        self.recent_box = QVBoxLayout()
        self.recent_box.setSpacing(4)
        lay.addLayout(self.recent_box)
        self.recent_buttons: dict[str, QPushButton] = {}
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        quit_btn = QPushButton("退出")
        quit_btn.setFixedHeight(30)
        quit_btn.clicked.connect(self.reject)
        bottom.addWidget(quit_btn)
        lay.addLayout(bottom)
        self._fill_recent()

    def _fill_recent(self) -> None:
        try:
            recent: list[RecentLibrary] = wait_for(svc.recent_libraries)
        except Exception:  # noqa: BLE001 - 最近列表读不到不影响打开/新建
            recent = []
        alive = [r for r in recent if r.exists]
        if not alive:
            return
        self.recent_box.addWidget(
            TextLine(
                "最近的库", theme.font(12.5, weight=QFont.Weight.DemiBold), theme.INK_2, height=22
            )
        )
        for r in alive[:5]:
            b = QPushButton(r.path)
            b.setFixedHeight(30)
            b.setStyleSheet("text-align: left; padding: 0 12px;")
            b.clicked.connect(lambda _c=False, p=r.path: self.pick(Path(p)))
            self.recent_box.addWidget(b)
            self.recent_buttons[r.path] = b

    # ---- 动作（测试里替换 pick_folder / ask_new_library / confirm_init） ----

    def pick_folder(self) -> Path | None:
        folder = QFileDialog.getExistingDirectory(self, "选择文献库文件夹")
        return Path(folder) if folder else None

    def ask_new_library(self) -> tuple[Path, str] | None:
        dlg = NewLibraryDialog(self)
        return dlg.value() if dlg.exec() == NewLibraryDialog.DialogCode.Accepted else None

    def confirm_init(self, plan: InitPlan) -> bool:
        return InitPlanDialog(plan, self).exec() == InitPlanDialog.DialogCode.Accepted

    def pick(self, path: Path) -> None:
        self.chosen = path
        self.accept()

    def show_error(self, text: str) -> None:
        self.error.setText(text)
        self.error.setVisible(True)

    def open_existing(self) -> None:
        path = self.pick_folder()
        if path is None:
            return
        if not wait_for(lambda: (path / "papernest.toml").is_file()):
            self.show_error(f"这个文件夹里没有文献库（papernest.toml）：{path}")
            return
        self.pick(path)

    def new_library(self) -> None:
        got = self.ask_new_library()
        if got is None:
            return
        path, name = got
        try:
            plan: InitPlan = wait_for(lambda: svc.plan_init_library(path, name))
            if not self.confirm_init(plan):
                return
            info: LibraryInfo = wait_for(lambda: svc.init_library(path, name))
        except PaperNestError as e:
            self.show_error(e.message)
            return
        self.pick(Path(info.root))

    def choose(self) -> Path | None:
        return self.chosen if self.exec() == QDialog.DialogCode.Accepted else None
