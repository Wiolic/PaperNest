"""查新结果导出 RIS/BibTeX（规格 10e 第 9 节）：与题录解析器往返，摘要不丢。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import DiscoveryHit
from papernest.services.context import ServiceContext
from papernest.services.discovery_export import copy_export_to, export_refs
from papernest.services.refparse import parse_refs

ABS = "Fictional abstract about a fictional catalyst; with {braces} and 50% load."


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    yield c
    c.close()


def _run(ctx: ServiceContext) -> str:
    run = ctx.state.discovery_run_create("fictional", "backfill", None, None, {})
    ctx.state.discovery_hits_put(
        run.id,
        [
            DiscoveryHit(
                run_id=run.id,
                key="h1",
                doi="10.7777/exp.1",
                title="Fictional export one",
                authors=["Ada Fiction", "Bo Imagined"],
                journal="Fict. J.",
                year=2025,
                abstract=ABS,
            ),
            DiscoveryHit(run_id=run.id, key="h2", doi="10.7777/exp.2", title="Fictional two"),
            DiscoveryHit(run_id=run.id, key="h3", doi="10.7777/exp.3"),  # 没标题：跳过
        ],
    )
    return run.id


@pytest.mark.parametrize("fmt", ["ris", "bibtex"])
def test_round_trip(ctx: ServiceContext, fmt: str) -> None:
    run_id = _run(ctx)
    path = export_refs(ctx, run_id, fmt)  # type: ignore[arg-type]
    assert path.suffix == (".ris" if fmt == "ris" else ".bib")
    res = parse_refs(path.read_bytes(), path.name)
    assert res.format == fmt and not res.errors
    by_doi = {r.doi: r for r in res.records}
    assert set(by_doi) == {"10.7777/exp.1", "10.7777/exp.2"}
    one = by_doi["10.7777/exp.1"]
    assert one.title == "Fictional export one" and one.year == 2025
    assert one.abstract is not None and "fictional catalyst" in one.abstract


def test_selected_keys_and_errors(ctx: ServiceContext) -> None:
    run_id = _run(ctx)
    path = export_refs(ctx, run_id, "ris", ["h2"])
    assert [r.doi for r in parse_refs(path.read_bytes()).records] == ["10.7777/exp.2"]
    with pytest.raises(PaperNestError) as ei:
        export_refs(ctx, run_id, "ris", ["nope"])
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError) as ei:
        export_refs(ctx, "r-missing", "ris")
    assert ei.value.code == ErrorCode.NOT_FOUND


def test_copy_export_to(ctx: ServiceContext, tmp_path: Path) -> None:
    src = export_refs(ctx, _run(ctx), "bibtex")
    dest = copy_export_to(ctx, src, tmp_path / "out" / "x.bib")
    assert dest.read_bytes() == src.read_bytes()
    stray = tmp_path / "stray.bib"
    stray.write_text("x", encoding="utf-8")
    with pytest.raises(PaperNestError):
        copy_export_to(ctx, stray, tmp_path / "y.bib")
