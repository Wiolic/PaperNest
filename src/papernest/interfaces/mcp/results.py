"""工具返回值：成功给 JSON，出错给 isError 结果，结构与 REST 的错误体同构。"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from mcp_types import CallToolResult, TextContent
from pydantic import BaseModel, ValidationError

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.jobs import scrub, scrub_text

_log = logging.getLogger(__name__)


def to_json(value: Any) -> Any:
    """服务层返回值转 JSON 可序列化结构；顶层列表包进 {"items": [...]}，保证结构化结果是对象。"""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, list):
        return {"items": [to_json(v) for v in value]}
    if isinstance(value, dict):
        return {str(k): _inner(v) for k, v in value.items()}
    return {"value": value}


def _inner(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, list | tuple):
        return [_inner(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _inner(v) for k, v in value.items()}
    return value


def _result(payload: dict[str, Any], *, is_error: bool) -> CallToolResult:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=payload,
        is_error=is_error,
    )


def error_result(code: str, message: str, details: dict[str, Any] | None = None) -> CallToolResult:
    body = {"error": {"code": code, "message": message, "details": details or {}}}
    return _result(scrub(body), is_error=True)


def run(fn: Callable[[], Any]) -> CallToolResult:
    """执行一个工具体：PaperNestError 与参数校验错误转成 isError 结果，其余未预期异常记日志、
    只返回通用的 internal，不把异常文字交给 agent（可能带路径或密钥）。"""
    try:
        return _result(to_json(fn()), is_error=False)
    except PaperNestError as e:
        return error_result(e.code, scrub_text(e.message), _plain(e.details))
    except ValidationError as e:
        return error_result(
            ErrorCode.INVALID_ARGUMENT,
            f"参数不合法：{e.error_count()} 处错误",
            {"errors": e.errors(include_url=False, include_input=False, include_context=False)},
        )
    except Exception:
        _log.exception("MCP 工具内部错误")
        return error_result(ErrorCode.INTERNAL, "内部错误，详情见 .papernest/logs/mcp.log")


def _plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_plain(v) for v in value]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)
