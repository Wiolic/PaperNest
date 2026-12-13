"""URL 规划与"只有题录"条目（规格 10e 第 6.3 节）：落地页 DOI 命中无主文件条目不判"已在库"。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest

from papernest.services.context import ServiceContext
from papernest.services.ingest_web import plan_ingest_urls
from tests.helpers.web_ingest_env import FakeClock, FakeWeb, WebLLM, html_page, make_web_ctx

OWNED = "https://journal.example.org/owned"
CK = "2023-JACS-Nickel-Catalyst-Selective"
DOI = "10.1000/fix.0001"
NOW = datetime(2026, 12, 10, 10, 0)
HTML = (
    f"<html><head><meta name='citation_doi' content='{DOI}'>"
    "<meta name='citation_title' content='Some Title'></head><body><p>x</p></body></html>"
)


@pytest.fixture
def web() -> FakeWeb:
    page = html_page("paper_landing.html", OWNED).model_copy(update={"body": HTML.encode()})
    return FakeWeb({OWNED: page})


@pytest.fixture
def ctx(small_lib_path: Path, web: FakeWeb) -> Iterator[ServiceContext]:
    c = make_web_ctx(small_lib_path, web, WebLLM())
    yield c
    c.close()


def _plan(ctx: ServiceContext):  # noqa: ANN202
    clock = FakeClock()
    return plan_ingest_urls(
        ctx, [OWNED], now=lambda: NOW, monotonic=clock.monotonic, sleep=clock.sleep
    )


def test_landing_doi_with_main_file_is_in_library(ctx: ServiceContext) -> None:
    it = _plan(ctx).items[0]
    assert it.route == "paper_landing" and it.in_library == CK and not it.selectable


def test_landing_doi_without_main_file_is_selectable_for_wanted(ctx: ServiceContext) -> None:
    main = ctx.library.main_file(CK)
    assert main is not None
    main.unlink()
    ctx.index.sync()
    it = _plan(ctx).items[0]
    assert it.route == "paper_landing" and it.in_library is None and it.selectable
    assert CK in (it.reason or "") and "自动挂回" in (it.reason or "")


def test_webpage_entry_with_same_doi_still_counts_as_in_library(ctx: ServiceContext) -> None:
    from papernest.core.note_io import dump_note, read_note

    lib = ctx.library
    main = lib.main_file(CK)
    assert main is not None
    main.unlink()
    note = read_note(lib.note_path(CK), lib.config.note.sections)
    paper = note.paper.model_copy(update={"entry_type": "webpage"})
    lib.atomic_write(lib.note_path(CK), dump_note(note.model_copy(update={"paper": paper})))
    ctx.index.sync()
    it = _plan(ctx).items[0]
    assert it.in_library == CK and not it.selectable


def test_apply_adds_wanted_with_prefilled_citekey(ctx: ServiceContext) -> None:
    from papernest.services.ingest_web import IngestUrlReport, apply_ingest_urls

    main = ctx.library.main_file(CK)
    assert main is not None
    main.unlink()
    ctx.index.sync()
    plan = _plan(ctx)
    rec = apply_ingest_urls(ctx, plan.plan_id, [0], now=lambda: NOW)
    assert rec.status == "succeeded" and rec.result is not None
    [r] = IngestUrlReport.model_validate(rec.result).results
    assert r.outcome == "wanted"
    [w] = ctx.state.wanted_list()
    assert w.doi == DOI and w.citekey == CK
