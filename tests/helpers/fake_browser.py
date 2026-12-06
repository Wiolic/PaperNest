"""机构下载的替身：按脚本返回 BrowserFetch，并记录每次调用的时刻（不 import playwright）。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from papernest.adapters.base import BrowserFetch, FetchOutcome, JobHandleLike


def fetch(
    outcome: FetchOutcome = "ok",
    data: bytes | None = None,
    *,
    host: str = "pubs.example.org",
    url: str = "https://pubs.example.org/doi/pdf/10.5555/x",
    method: Any = "template",
    steps: list[str] | None = None,
) -> BrowserFetch:
    return BrowserFetch(
        outcome=outcome,
        data=data,
        method=method if outcome == "ok" else None,
        host=host,
        final_url=url,
        http_status=200 if outcome == "ok" else None,
        steps=steps or [],
    )


class FakeBrowserSession:
    def __init__(
        self,
        script: list[BrowserFetch | Callable[[str], BrowserFetch]] | None = None,
        *,
        clock: Callable[[], datetime] = datetime.now,
        available: bool = True,
        default: BrowserFetch | None = None,
    ) -> None:
        self.script = list(script or [])
        self.clock = clock
        self.available = available
        self.default = default
        self.calls: list[tuple[str, datetime]] = []
        self.kwargs: list[dict[str, Any]] = []
        self.opened_urls: list[str | None] = []
        self.close_count = 0

    def is_available(self) -> bool:
        return self.available

    def open_login(self, url: str | None) -> None:
        self.opened_urls.append(url)

    def fetch_pdf(
        self,
        doi: str,
        *,
        max_bytes: int,
        timeout_s: float,
        challenge_wait_s: float,
        job: JobHandleLike | None,
    ) -> BrowserFetch:
        self.calls.append((doi, self.clock()))
        self.kwargs.append({"max_bytes": max_bytes, "challenge_wait_s": challenge_wait_s})
        if self.script:
            nxt = self.script.pop(0)
            return nxt(doi) if callable(nxt) else nxt
        if self.default is not None:
            return self.default
        raise AssertionError("FakeBrowserSession 的脚本用完了")

    def close(self) -> None:
        self.close_count += 1
