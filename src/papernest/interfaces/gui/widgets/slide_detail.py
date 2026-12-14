"""列表 | 详情的分隔与滑出（规格 10c 第 5.2 节；10e 验收起收件页同样用）。

`Splitter` 画设计稿的分隔条；`DetailSlider` 管详情从右侧滑出/收起的动画，以及"固定""弹出"
两份宽度与固定状态的记忆（每页用自己的 QSettings 键）。打开与否由页面自己记，这里只问。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QEasingCurve, QObject, QRectF, QSettings, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QSplitter, QSplitterHandle, QWidget

from papernest.interfaces.gui import theme

SLIDE_MS = 150
DEFAULT_DETAIL_W = 560
MIN_DETAIL_W = 360
MIN_LIST_W = 340
GRIP_W = 10


class GripHandle(QSplitterHandle):
    """列表与详情之间的分隔条：2px 浅蓝线 + 中间一个小把手（设计稿 .grip）。"""

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(theme.CARD))
        p.fillRect(4, 0, 2, self.height(), QColor(theme.PRIMARY))
        mid = self.height() / 2
        p.setBrush(QColor(theme.CARD))
        p.setPen(QPen(QColor(theme.PRIMARY), 1.5))
        p.drawRoundedRect(QRectF(1.75, mid - 17.25, 6.5, 34.5), 3.5, 3.5)
        p.end()


class Splitter(QSplitter):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setHandleWidth(GRIP_W)
        self.setChildrenCollapsible(False)

    def createHandle(self) -> QSplitterHandle:  # noqa: N802
        h = GripHandle(self.orientation(), self)
        h.setToolTip("拖动调整列表与详情的宽度")
        return h


@dataclass(frozen=True)
class SlideKeys:
    """一页的 QSettings 键：是否固定、固定时宽度、弹出时宽度。"""

    pinned: str
    w_pinned: str
    w_popup: str


class DetailSlider(QObject):
    """详情（splitter 的第 2 格）的滑入、收起与宽度记忆。"""

    def __init__(
        self,
        splitter: QSplitter,
        detail: QWidget,
        keys: SlideKeys,
        *,
        is_pinned: Callable[[], bool],
        is_open: Callable[[], bool],
        min_list: int = MIN_LIST_W,
        default_w: int = DEFAULT_DETAIL_W,
    ) -> None:
        super().__init__(splitter)
        self.splitter = splitter
        self.detail = detail
        self.names = keys
        self.is_pinned = is_pinned
        self.is_open = is_open
        self.min_list = min_list
        self.default_w = default_w
        self.settings: QSettings | None = None
        self.anim: QVariantAnimation | None = None
        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, True)
        detail.setVisible(False)
        detail.setMinimumWidth(MIN_DETAIL_W)
        lst = splitter.widget(0)
        if lst is not None:
            lst.setMinimumWidth(min_list)
        splitter.splitterMoved.connect(lambda *_: self.save_width())

    # ---- 记忆 ----

    def stored_pinned(self) -> bool:
        if self.settings is None:
            return False
        return str(self.settings.value(self.names.pinned, "false")).lower() == "true"

    def _width_name(self) -> str:
        return self.names.w_pinned if self.is_pinned() else self.names.w_popup

    def width_setting(self) -> int:
        if self.settings is None:
            return self.default_w
        try:
            return int(str(self.settings.value(self._width_name(), self.default_w)))
        except (TypeError, ValueError):
            return self.default_w

    def save_width(self) -> None:
        if self.settings is None or not self.is_open() or self.anim is not None:
            return
        w = self.splitter.sizes()[1]
        if w > 0:
            self.settings.setValue(self._width_name(), w)

    def pin_changed(self, on: bool) -> None:
        """固定状态变了：记下来；两种状态宽度分别记住，切换时换成另一份。"""
        if self.settings is not None:
            self.settings.setValue(self.names.pinned, "true" if on else "false")
        if self.is_open():
            self.apply_width(self.width_setting())

    def apply_width(self, w: int) -> None:
        total = sum(self.splitter.sizes())
        w = max(MIN_DETAIL_W, min(w, total - self.min_list))
        self.splitter.setSizes([total - w, w])

    # ---- 开合 ----

    def show_now(self) -> None:
        """不带动画直接显示（启动时已固定）。"""
        self.detail.setMinimumWidth(MIN_DETAIL_W)
        self.detail.setVisible(True)
        self.apply_width(self.width_setting())

    def slide_in(self) -> None:
        # 正在收起时又要打开：从当前宽度接着滑回去，不先跳到 0
        start = self.splitter.sizes()[1] if self.detail.isVisible() else 0
        target = self.width_setting()
        total = sum(self.splitter.sizes()) or self.splitter.width()
        target = max(MIN_DETAIL_W, min(target, total - self.min_list - GRIP_W))
        self.detail.setMinimumWidth(0)
        self.detail.setVisible(True)
        self.splitter.setSizes([total - start, start])
        self._animate(start, target, done=lambda: self.detail.setMinimumWidth(MIN_DETAIL_W))

    def slide_out(self, done: Callable[[], None]) -> None:
        """收起；动画结束后藏起详情再调 `done`。被新的滑入打断时 `done` 不会被调。"""
        self.save_width()
        start = self.splitter.sizes()[1]
        self.detail.setMinimumWidth(0)

        def finished() -> None:
            self.detail.setVisible(False)
            done()

        self._animate(start, 0, done=finished)

    def _animate(self, start: int, end: int, *, done: Callable[[], None]) -> None:
        if self.anim is not None:
            self.anim.stop()  # stop 不发 finished：被打断的那次的收尾不做
        anim = QVariantAnimation(self)
        anim.setDuration(SLIDE_MS)
        anim.setStartValue(start)
        anim.setEndValue(end)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        total = sum(self.splitter.sizes())

        def step(v: object) -> None:
            w = int(v)  # type: ignore[call-overload]
            self.splitter.setSizes([max(0, total - w), w])

        def finished() -> None:
            self.anim = None
            done()

        anim.valueChanged.connect(step)
        anim.finished.connect(finished)
        self.anim = anim
        anim.start()
