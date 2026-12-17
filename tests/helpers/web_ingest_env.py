"""网址入库测试的共用环境：替身抓取器、脚本化 LLM、假时钟（全部不触网）。"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from papernest.adapters.base import FetchedPage, M, Tier
from papernest.adapters.pdf_text import PdfiumExtractor
from papernest.adapters.web import FailReason, WebFetchError
from papernest.services.context import ServiceContext
from tests.helpers.minipdf import make_pdf

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "web"
FETCHED_AT = datetime(2026, 12, 10, 9, 30)

SECTIONS = {
    "summary": "虚构样例：三句话总结。第二句。第三句。",
    "problem_conclusion": "虚构样例：研究问题与核心结论。",
    "method_points": "虚构样例：方法要点。",
    "key_results": "虚构样例：关键数据。",
    "relevance": "未配置课题背景。",
    "caveats": "未见局限性讨论。",
    "further_reading": "未见引用线索。",
}


def llm_reply(**kw: Any) -> dict[str, Any]:
    """P01 的虚构返回；默认故意给出会被抽取结果覆盖的值，并判成 article、带 DOI。"""
    base: dict[str, Any] = {
        "entry_type": "article",
        "title": "LLM Title (should lose)",
        "authors": ["LLM Author"],
        "year": 1999,
        "journal": "LLM Journal",
        "doi": "10.5555/llm.should.be.dropped",
        "journal_abbr": "LLMJ",
        "condensed_title": "Llm-Condensed-Title",
        "type": "experimental",
        "tags": ["电催化"],
        "keywords": ["fictional alpha", "fictional beta", "stability", "catalysis", "interface"],
        "methods": "虚构方法",
        "characterization": [],
        "system": "虚构体系",
        "sections": dict(SECTIONS),
    }
    base.update(kw)
    return base


class WebLLM:
    """记录每次调用的 system 与 user；按调用顺序或固定返回。"""

    def __init__(self, reply: dict[str, Any] | None = None) -> None:
        self.reply = reply if reply is not None else llm_reply()
        self.calls: list[tuple[str, str]] = []  # (system, user)
        self._lock = threading.Lock()

    def complete_json(
        self,
        tier: Tier,
        system: str,
        user: str,
        schema: type[M],
        *,
        job_id: str | None = None,
        on_event: Callable[[str], None] | None = None,
        thinking: bool = True,
        timeout: float | None = None,
    ) -> M:
        with self._lock:
            self.calls.append((system, user))
        return schema.model_validate(self.reply)

    def complete_text(
        self, tier: Tier, system: str, user: str, *, job_id: str | None = None
    ) -> str:
        raise AssertionError("网址入库不应调用 complete_text")


def html_page(
    name: str, url: str, *, charset: str | None = "utf-8", ctype: str = "text/html"
) -> FetchedPage:
    return FetchedPage(
        final_url=url,
        status=200,
        content_type=ctype,
        charset=charset,
        body=(FIX / name).read_bytes(),
        fetched_at=FETCHED_AT,
    )


def pdf_page(url: str, text: str = "Fictional Study of Things") -> FetchedPage:
    return FetchedPage(
        final_url=url,
        status=200,
        content_type="application/pdf",
        charset=None,
        body=make_pdf([text]),
        fetched_at=FETCHED_AT,
    )


@dataclass
class FakeWeb:
    """按网址返回预置页面或抛 WebFetchError；`log` 记录请求顺序。"""

    pages: dict[str, FetchedPage | WebFetchError] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)

    def fetch(self, url: str) -> FetchedPage:
        self.log.append(url)
        hit = self.pages[url]
        if isinstance(hit, WebFetchError):
            raise hit
        return hit


def fail(reason: FailReason, message: str, status: int | None = None) -> WebFetchError:
    return WebFetchError(reason, message, status=status)


class FakeClock:
    """假时钟：sleep 只推进时间，不真的睡；`sleeps` 记录每次时长。"""

    def __init__(self) -> None:
        self.t = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds

    def advance(self, seconds: float) -> None:
        self.t += seconds


def make_web_ctx(library: Path, web: FakeWeb, llm: WebLLM | None = None) -> ServiceContext:
    ctx = ServiceContext.open(library)
    ctx.pdf_text = PdfiumExtractor()
    ctx.web = web
    ctx.llm = llm  # type: ignore[assignment]
    return ctx
