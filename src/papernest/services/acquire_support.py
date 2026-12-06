"""下载的辅助件：可注入的时钟与随机源、URL 清洗、结果校验（规格 08 第 6.4 节）、文件名（6.3）。

URL 一律只记"主机 + 路径"：查询串里常带会话令牌，不能进 `acquire_log.detail`，也不能进 job_log。
"""

from __future__ import annotations

import contextlib
import os
import random as _random
import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from rapidfuzz import fuzz

from papernest.adapters.pdf_text import find_dois
from papernest.core.errors import PaperNestError
from papernest.core.state import WantedItem
from papernest.core.textsim import normalize_title, strip_html
from papernest.services.context import ServiceContext
from papernest.services.ingest import sanitize_filename

__all__ = [
    "AcquireRuntime",
    "Validation",
    "build_filename",
    "safe_url",
    "scrub_urls",
    "validate_pdf",
]

TITLE_RATIO = 0.90
_URL_RE = re.compile(r"https?://[^\s\"'<>)\]]+")


@dataclass
class AcquireRuntime:
    """时钟、睡眠、随机源；测试里注入假的，正式运行用真实实现（`now` 是本地时间，不带时区）。"""

    now: Callable[[], datetime] = field(default=datetime.now)
    sleep: Callable[[float], None] = field(default=time.sleep)
    random: Callable[[], float] = field(default=_random.random)


def safe_url(url: str) -> str:
    """只留主机与路径：去掉查询串、片段与 `user:pass@`。"""
    parts = urlsplit(url.strip())
    if not parts.hostname:
        return parts.path
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.hostname}{port}{parts.path}"


def scrub_urls(text: str) -> str:
    return _URL_RE.sub(lambda m: safe_url(m.group(0)), text)


@dataclass(frozen=True)
class Validation:
    outcome: Literal["ok", "not_pdf", "too_large", "mismatch"]
    note: str | None = None


def validate_pdf(
    ctx: ServiceContext, data: bytes, *, doi: str | None, title: str | None, max_bytes: int
) -> Validation:
    """规格 6.4：魔数 → 大小 → 前两页里找目标 DOI 或标题；抽不出字放行并留注记。"""
    if not data.startswith(b"%PDF-"):
        return Validation("not_pdf", "内容不是 PDF（常见于登录页或错误页）")
    if len(data) > max_bytes:
        return Validation("too_large", f"文件超过大小上限 {max_bytes} 字节")
    extractor = ctx.require_pdf_text()
    fd, tmp_name = tempfile.mkstemp(suffix=".pdf", prefix="papernest-acquire-")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            pdf = extractor.extract(tmp, max_pages=2)
        except PaperNestError as e:
            return Validation("not_pdf", f"PDF 打不开：{e.message}")
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()
    text = pdf.text()
    if pdf.is_scanned or not text.strip():
        return Validation("ok", "无法校验（扫描件）")
    if doi and doi in find_dois(text):
        return Validation("ok")
    ntitle = normalize_title(title) if title else ""
    if ntitle and fuzz.partial_ratio(ntitle, normalize_title(text)) / 100 >= TITLE_RATIO:
        return Validation("ok")
    return Validation("mismatch", "文件里找不到目标 DOI，标题也对不上（疑似下错了文章）")


def build_filename(item: WantedItem, data: bytes) -> str:
    """`<年份>-<第一作者姓或 unknown>-<标题前 8 个词>.pdf`，再交 `sanitize_filename` 净化。"""
    year = str(item.year) if item.year else "unknown"
    family = ""
    if item.authors:
        tokens = re.findall(r"[^\W_]+", item.authors[0])
        family = tokens[-1] if tokens else ""
    words = re.sub(r"[^\w\-]+", " ", strip_html(item.title or "")).split()[:8]
    title = "-".join(words) or (re.sub(r"[^\w]+", "-", item.doi or "") or "untitled")
    return sanitize_filename(f"{year}-{family or 'unknown'}-{title}.pdf", data)
