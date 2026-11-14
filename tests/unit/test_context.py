from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from papernest.adapters.crossref import CrossrefApi
from papernest.adapters.llm import OpenAICompatLLM
from papernest.adapters.pdf_text import PdfiumExtractor
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.context import ServiceContext
from papernest.services.jobs import ConsoleJob, NullJob


@pytest.fixture(autouse=True)
def _no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAPERNEST_LLM_API_KEY", raising=False)
    monkeypatch.setattr("papernest.adapters.secrets.get_secret", lambda name: None)


def test_mode_none(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        assert ctx.llm is None and ctx.crossref is None and ctx.pdf_text is None
    finally:
        ctx.close()


def test_mode_offline(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path, adapters="offline")
    try:
        assert isinstance(ctx.pdf_text, PdfiumExtractor)
        assert ctx.crossref is None and ctx.llm is None and ctx.http is None
    finally:
        ctx.close()


def test_mode_online_without_key(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path, adapters="online")
    try:
        assert isinstance(ctx.crossref, CrossrefApi)
        assert ctx.openalex is not None and ctx.unpaywall is not None and ctx.pdf_text
        assert ctx.llm is None
        with pytest.raises(PaperNestError) as ei:
            ctx.require_llm()
        assert ei.value.code == ErrorCode.CREDENTIALS_MISSING
        assert "papernest config set-key" in ei.value.message
    finally:
        ctx.close()


def test_mode_online_with_key_records_usage(
    small_lib_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PAPERNEST_LLM_API_KEY", "sk-test-xyz")
    ctx = ServiceContext.open(small_lib_path, adapters="online")
    try:
        assert isinstance(ctx.llm, OpenAICompatLLM) and ctx.require_llm() is ctx.llm
        from papernest.adapters.base import UsageRecord

        ctx._record_usage(
            UsageRecord(
                at=datetime.now(), tier="extract", model="m", prompt_tokens=3, completion_tokens=1
            )
        )
        assert ctx.state.usage_summary()[0].prompt_tokens == 3
    finally:
        ctx.close()


def test_require_missing_adapter_not_supported(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        for fn in (ctx.require_crossref, ctx.require_pdf_text, ctx.require_unpaywall):
            with pytest.raises(PaperNestError) as ei:
                fn()
            assert ei.value.code == ErrorCode.NOT_SUPPORTED
    finally:
        ctx.close()


def test_jobs(capsys: pytest.CaptureFixture[str]) -> None:
    n = NullJob()
    n.progress(1, 2)
    n.log("x")
    n.check_cancelled()
    j = ConsoleJob()
    j.progress(1, 3, "处理中")
    j.log("hello")
    err = capsys.readouterr().err
    assert "[1/3] 处理中" in err and "hello" in err
    q = ConsoleJob(quiet=True)
    q.log("silent")
    assert capsys.readouterr().err == ""
    j.check_cancelled()
    j.cancel()
    with pytest.raises(PaperNestError) as ei:
        j.check_cancelled()
    assert ei.value.code == ErrorCode.CANCELLED


def test_console_job_sigint_sets_flag() -> None:
    import signal

    before = signal.getsignal(signal.SIGINT)
    with ConsoleJob(quiet=True) as j:
        signal.raise_signal(signal.SIGINT)
        with pytest.raises(PaperNestError):
            j.check_cancelled()
    assert signal.getsignal(signal.SIGINT) == before
