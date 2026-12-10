"""界面上的中文名（任务种类、任务状态、页面）。"""

from __future__ import annotations

# 与 services.job_kinds.JOB_KIND_NAMES 一一对应（tests/gui/test_gui_static.py 检查覆盖）
JOB_KIND_LABELS: dict[str, str] = {
    "ingest": "入库",
    "ingest_url": "网址入库",
    "cite": "引文献",
    "topic_draft": "综述起草",
    "performance": "性能数据",
    "regenerate": "重新生成",
    "discover": "查新",
    "acquire": "下载",
    "acquire_assist": "协助下载",
    "word_autocite": "自动建议引用",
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
