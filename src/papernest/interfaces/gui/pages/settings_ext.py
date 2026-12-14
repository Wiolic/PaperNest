"""设置 → 浏览器扩展（第 6 段约定，规格 09 第 7.2 节）：状态、安装步骤、生成/重新配对令牌。

令牌由 `acquire_extension.apply_pair` 在工作线程里生成，直接交给 `TokenDialog` 显示一次；
本面板不保存令牌，不写日志、QSettings。
"""

from __future__ import annotations

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QHBoxLayout

from papernest.interfaces.gui import theme
from papernest.interfaces.gui.dialogs.settings_dialogs import TokenDialog
from papernest.interfaces.gui.pages.settings import SettingsPage, SettingsPanel
from papernest.interfaces.gui.pages.settings_autologin import AutologinBlock
from papernest.interfaces.gui.widgets.buttons import ActionButton
from papernest.interfaces.gui.widgets.common import TextLine
from papernest.interfaces.gui.widgets.settings import SettingsCard, StatusPill, note_label
from papernest.services import acquire_extension as ext
from papernest.services.acquire_extension import ExtensionStatus, PairPlan

EDGE_EXTENSIONS = "edge://extensions"
STEPS = (
    "① 点“打开扩展文件夹”。",
    "② 在 Edge 地址栏打开 edge://extensions（可点“复制地址”）。",
    "③ 打开“开发人员模式”→“加载解压缩的扩展”→ 选刚才的文件夹。",
    "④ 点下方“生成配对令牌”，把令牌粘贴到扩展选项页，点“测试连接”。",
)


class ExtensionPanel(SettingsPanel):
    def __init__(self, page: SettingsPage) -> None:
        super().__init__(page)
        self.status: ExtensionStatus | None = None
        self.token_dialog: TokenDialog | None = None
        body = self.build_frame("浏览器扩展")
        self.sub_line.set_text("PaperNest 下载助手：在你自己的 Edge 里自动下载订阅文献")

        card = SettingsCard("状态")
        row = QHBoxLayout()
        self.pill = StatusPill("读取中…", "off")
        row.addWidget(self.pill)
        row.addStretch(1)
        card.body_layout.addLayout(row)
        self.port_line = TextLine("", theme.font(13), theme.INK_2, height=22)
        self.dir_line = TextLine("", theme.font(13), theme.INK_2, height=22)
        card.body_layout.addWidget(self.port_line)
        card.body_layout.addWidget(self.dir_line)
        body.addWidget(card)

        self.steps_card = SettingsCard("安装步骤")
        for s in STEPS:
            self.steps_card.body_layout.addWidget(note_label(s, theme.INK, 13))
        btns = QHBoxLayout()
        self.reveal_btn = ActionButton("打开扩展文件夹")
        self.reveal_btn.clicked.connect(self.reveal)
        self.copy_btn = ActionButton("复制地址")
        self.copy_btn.clicked.connect(self.copy_address)
        btns.addWidget(self.reveal_btn)
        btns.addWidget(self.copy_btn)
        btns.addStretch(1)
        self.steps_card.body_layout.addLayout(btns)
        body.addWidget(self.steps_card)

        pair = SettingsCard(
            "配对",
            "令牌只显示一次；软件只把它存在系统凭据库里。重新配对后旧令牌立即失效。",
        )
        prow = QHBoxLayout()
        self.pair_btn = ActionButton("生成配对令牌", primary=True)
        self.pair_btn.clicked.connect(self.pair)
        prow.addWidget(self.pair_btn)
        prow.addStretch(1)
        pair.body_layout.addLayout(prow)
        body.addWidget(pair)
        self.autologin = AutologinBlock(self)
        body.addWidget(self.autologin)
        body.addStretch(1)

    def load(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        self.run(lambda: ext.extension_status(ctx), self._show)
        self.autologin.load()

    def _show(self, st: object) -> None:
        assert isinstance(st, ExtensionStatus)
        self.status = st
        self.pill.set_status("已配对" if st.paired else "未配对", "ok" if st.paired else "off")
        self.port_line.set_text(f"接收端口：{st.port}（只在本机 127.0.0.1）")
        self.dir_line.set_text(f"扩展目录：{st.path or '找不到（安装包里没有 extension/）'}")
        self.reveal_btn.setEnabled(st.path is not None)
        # 未配对展开安装步骤，已配对收起
        self.steps_card.setVisible(not st.paired)
        self.pair_btn.set_text("重新配对…" if st.paired else "生成配对令牌")

    def reveal(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        self.run(lambda: ext.reveal_dir(ctx), lambda _r: None)

    def copy_address(self) -> None:
        QGuiApplication.clipboard().setText(EDGE_EXTENSIONS)
        self.copy_btn.flash("已复制")

    def show_token(self, token: str, port: int) -> None:
        """显示令牌对话框；测试里替换。"""
        dlg = TokenDialog(token, port, self.window())
        self.token_dialog = dlg
        dlg.exec()
        self.token_dialog = None

    def pair(self) -> None:
        if self.session is None:
            return
        ctx = self.session.ctx
        reset = bool(self.status and self.status.paired)

        def planned(plan: object) -> None:
            assert isinstance(plan, PairPlan)
            if plan.action == "reset" and not self.confirm(
                "重新配对", "旧令牌立即失效，需要在扩展里重新粘贴。继续？", "重新配对"
            ):
                return
            port = plan.port
            self.run(lambda: ext.apply_pair(ctx, reset=reset), lambda t: made(t, port))

        def made(token: object, port: int) -> None:
            assert isinstance(token, str)
            self.load()
            self.show_token(token, port)

        self.run(lambda: ext.plan_pair(ctx, reset=reset), planned)
