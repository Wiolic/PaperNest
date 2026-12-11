"""程序启动：单实例、日志、启动画面 → 打开库（工作线程）→ 主窗口；未预期错误的对话框。"""

from __future__ import annotations

import getpass
import hashlib
import logging
import sys
import time
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.gui import theme
from papernest.interfaces.gui.paths import config_dir, log_dir
from papernest.interfaces.gui.session import GuiSession
from papernest.interfaces.gui.splash import MIN_SHOW_MS, Splash
from papernest.interfaces.gui.text import APP_NAME
from papernest.interfaces.gui.widgets.icons import app_icon
from papernest.interfaces.gui.worker import run_in_thread
from papernest.services.context import AdapterMode
from papernest.services.jobs import scrub_text

_log = logging.getLogger("papernest.gui")

# 打开库失败时进"选择库"对话框的错误码；其他错误直接报错退出
_NO_LIBRARY = {
    ErrorCode.LIBRARY_NOT_FOUND,
    ErrorCode.CONFIG_INVALID,
    ErrorCode.LIBRARY_FORMAT_TOO_NEW,
}


# ---- 单实例 ----


def instance_name(user: str | None = None) -> str:
    """本机命名管道名：含用户名哈希，不同 Windows 用户互不干扰，也不在名字里露出用户名。"""
    who = user if user is not None else getpass.getuser()
    digest = hashlib.sha1(who.encode("utf-8")).hexdigest()[:12]
    return f"papernest-gui-{digest}"


class SingleInstance(QObject):
    """第一个实例监听；后来的实例连上去说一声 "raise" 后退出。"""

    activated = Signal()

    def __init__(self, name: str | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.name = name or instance_name()
        self._server: QLocalServer | None = None

    def notify_existing(self, timeout_ms: int = 500) -> bool:
        """已有实例在跑时通知它并返回 True。"""
        sock = QLocalSocket()
        sock.connectToServer(self.name)
        if not sock.waitForConnected(timeout_ms):
            return False
        sock.write(b"raise\n")
        sock.flush()
        sock.waitForBytesWritten(timeout_ms)
        sock.disconnectFromServer()
        return True

    def listen(self) -> bool:
        server = QLocalServer(self)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(self.name):
            # 上次崩溃留下的残余管道：清掉再试
            QLocalServer.removeServer(self.name)
            if not server.listen(self.name):
                _log.warning("单实例监听失败：%s", server.errorString())
                return False
        server.newConnection.connect(self._on_connection)
        self._server = server
        return True

    def _on_connection(self) -> None:
        assert self._server is not None
        while (sock := self._server.nextPendingConnection()) is not None:
            buf = bytearray()

            def read(sock: QLocalSocket = sock, buf: bytearray = buf) -> None:
                buf.extend(bytes(sock.readAll().data()))
                if b"raise" in buf:
                    buf.clear()
                    self.activated.emit()

            # 对方可能在我们连上 readyRead 之前就写完并断开：先读一次已到的数据
            sock.readyRead.connect(read)
            sock.disconnected.connect(read)
            read()
            # 连接对象归 server 所有、随它释放；这里不 deleteLater（与 server.close 抢着删会崩）

    def close(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None


# ---- 日志与错误 ----


def setup_logging(folder: Path | None = None) -> Path | None:
    """库外滚动日志：5 个 × 1MB；写不了就只打到 stderr。"""
    target = folder or log_dir()
    try:
        target.mkdir(parents=True, exist_ok=True)
        path = target / "gui.log"
        handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    except OSError:
        return None
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("papernest")
    if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        root.addHandler(handler)
    root.setLevel(logging.INFO)
    return path


def error_details(e: BaseException) -> str:
    text = "".join(traceback.format_exception(type(e), e, e.__traceback__))
    return scrub_text(text)  # 不让密钥进日志与剪贴板


def report_unexpected(e: BaseException, parent: QWidget | None = None) -> None:
    details = error_details(e)
    _log.error("未预期的错误\n%s", details)
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("出错了")
    box.setText("出错了：操作没有完成。详情已写入日志。")
    box.setDetailedText(details)
    copy = box.addButton("复制详情", QMessageBox.ButtonRole.ActionRole)
    box.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
    box.exec()
    if box.clickedButton() is copy:
        QGuiApplication.clipboard().setText(details)


def error_text(e: BaseException) -> str:
    return e.message if isinstance(e, PaperNestError) else str(e)


def gui_settings() -> QSettings:
    return QSettings(str(config_dir() / "gui.ini"), QSettings.Format.IniFormat)


# ---- 启动 ----


class _StepRelay(QObject):
    # 工作线程 → 主线程：启动画面的步骤
    step = Signal(int, str)


class Launcher(QObject):
    """启动画面 → 打开库 → 主窗口。ready/failed 信号供测试等待。"""

    ready = Signal(object)  # MainWindow
    failed = Signal(object)  # BaseException
    switched = Signal(object)  # 换库后的新 MainWindow

    def __init__(
        self,
        library: Path | None,
        *,
        adapters: AdapterMode = "online",
        settings: QSettings | None = None,
        interactive: bool = True,
        min_show_ms: int = MIN_SHOW_MS,
        on_screen: bool = True,
    ) -> None:
        super().__init__()
        self.library = library
        self.adapters: AdapterMode = adapters
        self.settings = settings
        self.interactive = interactive  # False：测试里不弹对话框
        self.min_show_ms = min_show_ms
        self.on_screen = on_screen  # False：测试里渲染但不上屏
        self.splash = Splash()
        self.splash.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, not on_screen)
        self.window: QWidget | None = None
        self.session: GuiSession | None = None
        self._relay = _StepRelay()
        self._relay.step.connect(self.splash.set_step)
        self._t0 = 0.0

    def start(self) -> None:
        self._t0 = time.monotonic()
        if self.library is not None:
            self.splash.set_library(self.library.name)
        self.splash.show()
        self._open(self.library)

    def _open(self, path: Path | None) -> None:
        relay = self._relay
        adapters: AdapterMode = self.adapters
        run_in_thread(
            lambda: GuiSession.open(path, adapters=adapters, progress=relay.step.emit),
            self._on_opened,
            self._on_failed,
        )

    def _on_opened(self, session: object) -> None:
        from papernest.interfaces.gui.main_window import MainWindow

        assert isinstance(session, GuiSession)
        self.session = session
        self.splash.set_library(f"{session.library_name} · {session.paper_count} 篇")
        window = MainWindow(session, self.settings)
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, not self.on_screen)
        self.window = window
        wait = max(0, self.min_show_ms - int((time.monotonic() - self._t0) * 1000))
        QTimer.singleShot(wait, lambda: self._show(window))

    def _show(self, window: QWidget) -> None:
        self._wire(window)
        window.show()
        self.splash.close()
        from papernest.interfaces.gui.main_window import MainWindow

        if self.on_screen and isinstance(window, MainWindow):
            window.maybe_first_help()  # 第一次启动自动打开"快速上手"
        self.ready.emit(window)

    def _wire(self, window: QWidget) -> None:
        from papernest.interfaces.gui.main_window import MainWindow

        if isinstance(window, MainWindow):
            window.library_switched.connect(self._on_switched)

    def _on_switched(self, session: object) -> None:
        """换库：用新会话重建主窗口（沿用旧窗口位置大小），关旧窗口与旧会话。"""
        from papernest.interfaces.gui.main_window import MainWindow

        assert isinstance(session, GuiSession)
        old_window, old_session = self.window, self.session
        window = MainWindow(session, self.settings)
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, not self.on_screen)
        if old_window is not None:
            window.setGeometry(old_window.geometry())
        self.window, self.session = window, session
        self._wire(window)
        window.show()
        window.show_page("settings")
        if old_window is not None:
            # 不 deleteLater：放掉引用后由 Python 回收（测试夹具还拿着旧窗口时不会变成悬空对象）
            old_window.close()
        if old_session is not None:
            old_session.close()
        window.show_notice(f"已切换到 {session.library_name}")
        self.switched.emit(window)

    def _on_failed(self, e: BaseException) -> None:
        if (
            self.interactive
            and isinstance(e, PaperNestError)
            and e.code in _NO_LIBRARY
            and (path := self._ask_library(error_text(e)))
        ):
            self.splash.set_library(path.name)
            self._open(path)
            return
        self.splash.close()
        if self.interactive:
            if isinstance(e, PaperNestError):
                QMessageBox.warning(None, APP_NAME, f"打不开文献库：{e.message}")
            else:
                report_unexpected(e)
        self.failed.emit(e)

    def _ask_library(self, reason: str) -> Path | None:
        """首次无库：打开已有 / 新建（plan → 确认 → 建）/ 最近的库。"""
        from papernest.interfaces.gui.dialogs.first_run import FirstRunDialog

        self.splash.hide()
        dlg = FirstRunDialog(reason)
        path = dlg.choose()
        if path is not None:
            self.splash.show()
        return path

    def shutdown(self) -> None:
        if self.session is not None:
            self.session.close()
            self.session = None


def prepare_app(argv: list[str] | None = None) -> QApplication:
    existing = QApplication.instance()
    app = existing if isinstance(existing, QApplication) else QApplication(argv or sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_NAME)
    theme.load_fonts()
    app.setStyleSheet(theme.app_stylesheet())
    app.setWindowIcon(app_icon())
    return app


def run(library: Path | None = None, argv: list[str] | None = None) -> int:
    app = prepare_app(argv)
    single = SingleInstance()
    if single.notify_existing():
        return 0
    single.listen()
    setup_logging()
    launcher = Launcher(library, settings=gui_settings())

    def bring_front() -> None:
        w = launcher.window
        if w is not None:
            w.showNormal()
            w.raise_()
            w.activateWindow()

    single.activated.connect(bring_front)
    launcher.failed.connect(lambda _e: app.exit(1))
    launcher.start()
    try:
        return app.exec()
    finally:
        launcher.shutdown()
        single.close()
