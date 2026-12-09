"""pywin32 实现的占位（规格 10 第 4.3 节）；由后续子代理替换为真正的 COM 端口。"""

from __future__ import annotations

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.word.port import WordPort


def get_word_port() -> WordPort:
    raise PaperNestError(ErrorCode.NOT_SUPPORTED, "Word 集成尚未实现", {"adapter": "Word"})
