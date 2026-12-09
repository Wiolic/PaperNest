from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    LIBRARY_NOT_FOUND = "library_not_found"
    LIBRARY_FORMAT_TOO_NEW = "library_format_too_new"
    NOTE_INVALID = "note_invalid"
    CITEKEY_INVALID = "citekey_invalid"
    CITEKEY_NOT_FOUND = "citekey_not_found"
    CITEKEY_EXISTS = "citekey_exists"
    LIBRARY_EXISTS = "library_exists"
    CONFIG_INVALID = "config_invalid"
    FILE_EXISTS = "file_exists"
    VOCAB_CONFLICT = "vocab_conflict"
    LOCKED = "locked"
    LLM_OUTPUT_INVALID = "llm_output_invalid"
    EXTERNAL_SERVICE = "external_service"
    NOT_SUPPORTED = "not_supported"
    INVALID_ARGUMENT = "invalid_argument"
    CONFIRMATION_REQUIRED = "confirmation_required"
    CREDENTIALS_MISSING = "credentials_missing"
    CREDENTIALS_INVALID = "credentials_invalid"
    JOB_NOT_FOUND = "job_not_found"
    REVIEW_NOT_FOUND = "review_not_found"
    NOT_FOUND = "not_found"  # 非 citekey 对象（wanted、查新运行、候选等）找不到
    REVIEW_CLOSED = "review_closed"
    SOURCE_MISSING = "source_missing"
    CANCELLED = "cancelled"
    RATE_LIMITED = "rate_limited"  # 机构下载今日额度已用完时单独发起的请求
    UNAUTHORIZED = "unauthorized"
    BAD_HOST = "bad_host"
    WORD_UNAVAILABLE = "word_unavailable"  # details.reason 见 WORD_REASONS
    INTERNAL = "internal"


class PaperNestError(Exception):
    """所有可预期错误的基类；入口层据 `code` 映射为退出码或 HTTP 状态。"""

    def __init__(
        self,
        code: ErrorCode | str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code: str = str(code)
        self.message: str = message
        self.details: dict[str, Any] = details or {}


# word_unavailable 的 details.reason 取值与中文文案（specs/10-word.md 第 9 节）
WORD_REASONS: dict[str, str] = {
    "not_running": "没有检测到正在运行的 Word，请先打开要编辑的文档",
    "no_document": "Word 里没有打开的文档",
    "busy": "Word 正忙，请关掉 Word 里打开的对话框后再试",
    "ambiguous": "有多份文档匹配，请选择其中一份",
    "unsaved": "请先保存文档",
    "protected": "文档是只读或受保护的",
}


def word_unavailable(reason: str, **details: Any) -> PaperNestError:
    """构造 Word 不可用错误；reason 必须是 WORD_REASONS 之一。"""
    if reason not in WORD_REASONS:
        raise ValueError(f"未知的 word_unavailable reason：{reason!r}")
    return PaperNestError(
        ErrorCode.WORD_UNAVAILABLE, WORD_REASONS[reason], {**details, "reason": reason}
    )
