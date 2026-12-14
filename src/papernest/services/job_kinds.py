"""登记全部任务种类：任务种类靠 import 服务模块注册，入口层统一 import 本模块。

`JobRunner` 续跑（`job resume`）与后台提交只按种类名查注册表；谁没 import 对应服务模块，
这个种类就"不存在"。把全部 import 集中在这里，入口启动时只需 import 一次。
"""

from __future__ import annotations

from papernest.services import (
    acquire,
    acquire_assist,
    citations,
    discovery,
    ingest,
    ingest_meta,
    ingest_web,
    performance,
    regenerate,
    topics,
)
from papernest.services.word import autocite, selcite

# 与各服务模块里 register(JobKind(name=...)) 的名字一一对应
JOB_KIND_NAMES = (
    "ingest",
    "ingest_url",
    "ingest_meta",
    "cite",
    "topic_draft",
    "performance",
    "regenerate",
    "discover",
    "acquire",
    "acquire_assist",
    "word_autocite",
    "word_cite_selection",
)

# 引用一下，免得格式化工具把"只为副作用而 import"的行当成无用
_REGISTERING_MODULES = (
    acquire,
    acquire_assist,
    citations,
    discovery,
    ingest,
    ingest_meta,
    ingest_web,
    performance,
    regenerate,
    topics,
    autocite,
    selcite,
)


def ensure_registered() -> tuple[str, ...]:
    """返回已登记的任务种类名（调用本函数即保证相应模块已被 import）。"""
    return JOB_KIND_NAMES
