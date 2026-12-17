"""知识功能（cite、topic、regenerate、perf）三入口测试共用：一个按 schema 分派的替身 LLM。

替身只在服务层的 LLM 适配器接口上工作，不触网。库用 library_small 的临时副本。
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from papernest.adapters.pdf_text import PdfiumExtractor
from papernest.prompts import cite_judge as P6
from papernest.prompts import cite_segment as P7
from papernest.prompts import ingest_extract as P1
from papernest.prompts import performance_extract as P5
from papernest.prompts import topic_draft as P8
from papernest.services.context import ServiceContext
from papernest.services.jobs import JobRunner
from tests.unit.test_performance import row
from tests.unit.test_regenerate import good
from tests.unit.test_topics import good_draft

RUTH = "2021-JACS-Ruthenium-Acid-Stability"  # skimmed
NICKEL = "2023-JACS-Nickel-Catalyst-Selective"  # read
SEG_ONE = {
    "claims": [{"text": "claim", "needs_citation": True, "keyword_regex": "ruthenium|zebrafish"}]
}


class KnowledgeLLM:
    """按 schema 返回预置回复：P07 拆论点、P06 判断、P08 草稿、P05 性能行、P01 重写。"""

    def __init__(self) -> None:
        self.calls: list[str] = []  # 每次调用的种类（segment/judge/draft/perf/extract），按顺序
        self.users: list[str] = []
        self._lock = threading.Lock()

    @staticmethod
    def _kind(schema: Any) -> str:
        if schema is P7.SegmentResult:
            return "segment"
        if issubclass(schema, P6.JudgeResult):
            return "judge"
        if issubclass(schema, P8.TopicDraft):
            return "draft"
        if issubclass(schema, P5.PerfExtraction):
            return "perf"
        if issubclass(schema, P1.IngestExtraction):
            return "extract"
        raise AssertionError(f"替身 LLM 不认识这个 schema：{schema}")

    def count(self, name: str | None = None) -> int:
        return len(self.calls) if name is None else self.calls.count(name)

    def complete_json(
        self,
        tier: Any,
        system: str,
        user: str,
        schema: Any,
        *,
        job_id: Any = None,
        on_event: Callable[[str], None] | None = None,
        thinking: bool = True,
        timeout: float | None = None,
    ) -> Any:
        kind = self._kind(schema)
        with self._lock:
            self.calls.append(kind)
            self.users.append(user)
        if kind == "segment":
            return schema.model_validate(SEG_ONE)
        if kind == "judge":
            batch = re.findall(r"^citekey: (\S+)$", user, flags=re.M)
            return schema.model_validate(
                {
                    "judgments": [
                        {"citekey": ck, "verdict": "support", "reason": f"理由-{ck}"}
                        for ck in batch
                    ]
                }
            )
        if kind == "draft":
            return schema.model_validate(good_draft(RUTH, NICKEL))
        if kind == "perf":
            return schema.model_validate({"rows": [row()]})
        return schema.model_validate(good())  # extract

    def complete_text(self, *a: Any, **k: Any) -> str:
        raise AssertionError


def prepare_library(root: Path) -> Path:
    """给每篇笔记补上方法要点与关键图表两节（含虚构词 zebrafish，便于检索），并写好 text/ 全文。"""
    (root / "text").mkdir(exist_ok=True)
    for note in sorted((root / "notes").glob("*.md")):
        ck = note.stem
        with note.open("a", encoding="utf-8", newline="\n") as f:
            f.write(f"\n## 方法要点\nMETHOD-{ck} 虚构方法。\n")
            f.write(f"\n## 关键图表与数据\nRESULT-{ck} zebrafish 数据。\n")
        (root / "text" / f"{ck}.txt").write_text(f"TEXT-{ck} " + "x" * 200, encoding="utf-8")
    return root


def ctx_factory(root: Path, llm: KnowledgeLLM | None) -> Callable[[], ServiceContext]:
    def factory() -> ServiceContext:
        ctx = ServiceContext.open(root)
        ctx.pdf_text = PdfiumExtractor()
        ctx.llm = llm  # type: ignore[assignment]
        return ctx

    return factory


def install_llm(monkeypatch: pytest.MonkeyPatch, llm: KnowledgeLLM | None) -> None:
    """让 CLI 里按模式装配适配器的 ServiceContext 用替身（含 offline 与 online）。"""

    def fake(self: ServiceContext, *, online: bool) -> None:
        self.pdf_text = PdfiumExtractor()
        self.llm = llm  # type: ignore[assignment]

    monkeypatch.setattr(ServiceContext, "_install_adapters", fake)


def swap_runtime(app: FastAPI, factory: Callable[[], ServiceContext]) -> None:
    """把 app.state 上的运行时换成带替身 LLM 的那套（同 test_flow_api 的做法）。"""
    old_runner: JobRunner = app.state.runner
    old_ctx = app.state.ctx
    app.state.ctx = factory()
    app.state.runner = JobRunner(factory)
    old_runner.shutdown(wait=False)
    old_ctx.close()
