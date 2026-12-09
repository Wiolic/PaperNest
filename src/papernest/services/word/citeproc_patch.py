"""citeproc-py 的 `Group` 通用运行时补丁（与样式无关）。

缺陷位置：citeproc/model.py 的 `Group.process`。它用静态的 `child.calls_variable()` 判断
"组内是否调用了变量"，而 `Choose.calls_variable`（经 `Parent`）把**所有**分支里的变量都算进去，
包括这次没执行到的分支。于是 `<group><text value="[M]"/><choose><if variable="medium">…
<else-if variable="URL DOI">…</choose></group>` 在 medium、URL、DOI 都为空时，组被当成
"调用了变量但全为空"而整体丢弃。CSL 规范只算实际执行分支里的变量（citeproc-js 即如此）。

补丁：`Group.process` 执行期间记下当前条目；`Choose.calls_variable` 在有当前条目时，
先"探测"哪个分支会被选中（复用 `If.render` 的条件判断，到 `render_children` 时抛出标记
异常即停），只返回该分支的 `calls_variable()`；没有分支命中则为 False。
"""

from __future__ import annotations

import contextvars
import importlib.metadata
import logging
import threading
from typing import Any

log = logging.getLogger(__name__)

# 补丁只针对测试过的版本；其他版本的内部实现可能已变（或已修复）
TESTED_VERSION = "0.12.3"

_lock = threading.Lock()
_applied = False
_current_item: contextvars.ContextVar[Any] = contextvars.ContextVar("_cp_item", default=None)
_probing: contextvars.ContextVar[bool] = contextvars.ContextVar("_cp_probing", default=False)


class _Selected(Exception):
    """探测时：该分支条件成立，已走到 render_children。"""


def apply() -> bool:
    """打补丁；幂等。返回当前是否已生效。"""
    global _applied
    with _lock:
        if _applied:
            return True
        try:
            version = importlib.metadata.version("citeproc-py")
            from citeproc import model
        except Exception:  # noqa: BLE001
            log.warning("未安装 citeproc-py，跳过 Group 补丁")
            return False
        if version != TESTED_VERSION:
            log.warning(
                "citeproc-py 版本 %s 与测试过的 %s 不符，未打 Group 补丁；"
                "GB/T 样式的 [M]/[D]/[Z] 等标识可能缺失",
                version,
                TESTED_VERSION,
            )
            return False

        orig_process = model.Group.process
        orig_calls = model.Choose.calls_variable
        orig_render_children = model.Parent.render_children

        def process(self: Any, item: Any, *args: Any, **kwargs: Any) -> Any:
            token = _current_item.set(item)
            try:
                return orig_process(self, item, *args, **kwargs)
            finally:
                _current_item.reset(token)

        def render_children(self: Any, *args: Any, **kwargs: Any) -> Any:
            if _probing.get():
                raise _Selected
            return orig_render_children(self, *args, **kwargs)

        def calls_variable(self: Any) -> bool:
            item = _current_item.get()
            if item is None:
                return bool(orig_calls(self))
            for branch in self.getchildren():
                token = _probing.set(True)
                try:
                    branch.render(item)
                except _Selected:
                    return bool(branch.calls_variable())
                except model.ConditionFailed:
                    continue
                except Exception:  # noqa: BLE001
                    return bool(orig_calls(self))
                finally:
                    _probing.reset(token)
            return False

        model.Group.process = process
        model.Choose.calls_variable = calls_variable
        model.Parent.render_children = render_children
        _applied = True
        return True
