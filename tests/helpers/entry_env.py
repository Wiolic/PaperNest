"""REST 与 MCP 入口测试共用：把替身装进每一个 ServiceContext（应用自己的与任务线程里的）。"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from papernest.adapters.pdf_text import PdfiumExtractor
from papernest.core.state import DiscoveryHit
from papernest.services.context import ServiceContext
from tests.helpers.acquire_env import FakeCrossref, FakeUnpaywall
from tests.helpers.fake_browser import FakeBrowserSession
from tests.helpers.ingest_fixture import FixtureLLM

DOI = "10.5555/e.0001"


def install_fakes(monkeypatch: pytest.MonkeyPatch, **adapters: Any) -> dict[str, Any]:
    """让 `ServiceContext.open(adapters=…)` 无论哪种模式都装上同一批替身；返回这批替身。

    默认给 Unpaywall、Crossref、LLM 与浏览器会话各一个；传 None 表示不装（如 browser=None）。
    """
    kit: dict[str, Any] = {
        "unpaywall": FakeUnpaywall(),
        "crossref": FakeCrossref(),
        "llm": FixtureLLM(),
        "browser": FakeBrowserSession(),
    }
    kit.update(adapters)

    def fake_install(self: ServiceContext, *, online: bool) -> None:
        self.pdf_text = PdfiumExtractor()
        for name, value in kit.items():
            setattr(self, name, value)

    monkeypatch.setattr(ServiceContext, "_install_adapters", fake_install)
    return kit


def freeze_today(monkeypatch: pytest.MonkeyPatch, day: date) -> None:
    monkeypatch.setattr("papernest.services.discovery._today", lambda: day)


def make_run(ctx: ServiceContext, *hits: DiscoveryHit) -> str:
    """直接往 state 里放一次查新记录与候选，返回 run id。"""
    run = ctx.state.discovery_run_create("虚构催化剂", "backfill", "2022-01-01", None, {})
    ctx.state.discovery_hits_put(run.id, [h.model_copy(update={"run_id": run.id}) for h in hits])
    return run.id


def make_hit(doi: str, title: str, **kw: Any) -> DiscoveryHit:
    return DiscoveryHit(
        run_id="",
        key=f"doi:{doi}",
        doi=doi,
        title=title,
        journal="Nature",
        year=2025,
        category="Ir",
        authors=["Ann Author"],
        oa_url="https://oa.example.org/p.pdf",
        **kw,
    )
