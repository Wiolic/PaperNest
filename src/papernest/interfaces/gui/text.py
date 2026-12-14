"""界面上的中文名（任务种类、任务状态、页面）。"""

from __future__ import annotations

import re

# 与 services.job_kinds.JOB_KIND_NAMES 一一对应（tests/gui/test_gui_static.py 检查覆盖）
JOB_KIND_LABELS: dict[str, str] = {
    "ingest": "入库",
    "ingest_url": "网址入库",
    "ingest_meta": "导入题录",
    "cite": "引文献",
    "topic_draft": "综述起草",
    "performance": "性能数据",
    "regenerate": "重新生成",
    "discover": "查新",
    "acquire": "下载",
    "acquire_assist": "协助下载",
    "word_autocite": "自动建议引用",
    "word_cite_selection": "Word 选中引文献",
}

JOB_STATUS_LABELS: dict[str, str] = {
    "queued": "排队中",
    "running": "进行中",
    "succeeded": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
    "interrupted": "已中断",
}

# (键, 名称)；顺序即侧栏顺序与 Ctrl+1..4
PAGES: tuple[tuple[str, str], ...] = (
    ("library", "文献"),
    ("inbox", "收件"),
    ("writing", "写作"),
    ("settings", "设置"),
)

CREDIT = "Developed by Eggy"
APP_NAME = "PaperNest"
APP_SUBTITLE = "文献精读笔记库"


def job_kind_label(kind: str) -> str:
    return JOB_KIND_LABELS.get(kind, kind)


def job_status_label(status: str) -> str:
    return JOB_STATUS_LABELS.get(status, status)


# ---- 上下标一律平排（用户 2026-12-11 定）----
# 界面里化学式写成 RuO2、Co2+，不画下标/上标：同一行里混进上下标会把行距撑得不齐。
# 入库时 Crossref 标题的 <sub>/<sup> 已去掉；这里兜住手写笔记里的 HTML 标签与 Unicode 上下标字符。

_SCRIPT_TAG = re.compile(r"</?(?:sub|sup)\s*>", re.IGNORECASE)
_SCRIPT_CHARS = str.maketrans(
    "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾",
    "0123456789+-=()0123456789+-=()",
)


def flatten_scripts(text: str) -> str:
    """去掉 <sub>/<sup> 标签（保留内容），Unicode 上下标数字与符号换成普通字符。"""
    return _SCRIPT_TAG.sub("", text).translate(_SCRIPT_CHARS)
