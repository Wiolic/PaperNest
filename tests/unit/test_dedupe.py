"""services/dedupe.py（规格 05 第 7 节，R01、R05）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from papernest.adapters.base import TitleMatch, WorkMeta
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.textsim import MISSING_DOI_VALUES, MISSING_TITLE_VALUES
from papernest.services import dedupe
from papernest.services.context import ServiceContext
from tests.helpers.ingest_fixture import make_crossref, make_ctx

NICKEL = "2023-JACS-Nickel-Catalyst-Selective"
NICKEL_TITLE = "Nickel single-atom catalysts: toward selective CO2 reduction"
LAYERED = "2021-Science-Layered-Oxide-Transport"


@pytest.fixture
def ctx(small_lib_path: Path) -> ServiceContext:
    c = make_ctx(small_lib_path, crossref=make_crossref()[0])
    c.index.sync()
    return c


def test_layer1_doi_hit_ignores_title_and_url_forms(ctx: ServiceContext) -> None:
    r = dedupe.check(ctx, doi="https://doi.org/10.1000/FIX.0001", title="Totally different")
    assert (r.verdict, r.layer, r.match) == ("duplicate", "doi", NICKEL)


def test_exclude_removes_doi_and_title_candidates(ctx: ServiceContext) -> None:
    r = dedupe.check(ctx, doi="10.1000/fix.0001", title=NICKEL_TITLE, exclude=[NICKEL])
    assert r.verdict == "new"


def test_layer2_title_hit_when_new_has_no_doi(ctx: ServiceContext) -> None:
    r = dedupe.check(ctx, doi=None, title="Layered oxide transport property")
    assert (r.verdict, r.layer, r.match) == ("duplicate", "title", LAYERED)
    assert r.similarity is not None and r.similarity >= 0.9


def test_layer2_title_hit_when_old_has_no_doi(ctx: ServiceContext) -> None:
    # 库里这篇没有 DOI：新文献即使带 DOI 也算重复
    r = dedupe.check(ctx, doi="10.5555/fx.whatever", title="Layered oxide transport properties")
    assert (r.verdict, r.layer, r.match) == ("duplicate", "title", LAYERED)


def test_title_below_threshold_is_new(ctx: ServiceContext) -> None:
    r = dedupe.check(ctx, doi="10.5555/fx.n1", title="Completely unrelated fictional study")
    assert r.verdict == "new"
    assert r.layer is None and r.match is None


def test_layer3_verified_as_different_papers_passes_with_warning(ctx: ServiceContext) -> None:
    r = dedupe.check(ctx, doi="10.5555/fx.c09", title="Ruthenium acid stability: a short study II")
    assert r.verdict == "new"
    assert r.layer == "title"
    assert r.match == "2021-JACS-Ruthenium-Acid-Stability"
    assert any("已核实为不同文献" in w for w in r.warnings)
    assert r.detail["new_doi"] == "10.5555/fx.c09"
    assert r.detail["match_doi"] == "10.1000/fix.0012"
    assert r.detail["crossref_available"] is True


def test_layer3_unverifiable_goes_to_review_with_payload(ctx: ServiceContext) -> None:
    r = dedupe.check(
        ctx,
        doi="10.5555/fx.c10",
        title="Nickel single-atom catalysts: towards selective CO2 reduction",
    )
    assert (r.verdict, r.layer, r.match) == ("suspect", "title", NICKEL)
    assert r.detail["new_crossref_title"] is None
    assert r.detail["match_crossref_title"] == NICKEL_TITLE
    assert r.detail["match_doi"] == "10.1000/fix.0001"


def test_layer3_without_crossref_is_suspect(small_lib_path: Path) -> None:
    c = make_ctx(small_lib_path)
    c.index.sync()
    r = dedupe.check(
        c,
        doi="10.5555/fx.c10",
        title="Nickel single-atom catalysts: towards selective CO2 reduction",
    )
    assert r.verdict == "suspect"
    assert r.detail["crossref_available"] is False
    assert "不可用" in r.reason


def test_layer3_crossref_external_error_is_suspect(small_lib_path: Path) -> None:
    class Down:
        def by_doi(self, doi: str) -> WorkMeta | None:
            raise PaperNestError(ErrorCode.EXTERNAL_SERVICE, "down")

        def search_title(self, title: str, *, threshold: float) -> TitleMatch | None:
            raise PaperNestError(ErrorCode.EXTERNAL_SERVICE, "down")

    c = make_ctx(small_lib_path)
    c.crossref = Down()
    c.index.sync()
    r = dedupe.check(
        c,
        doi="10.5555/fx.c10",
        title="Nickel single-atom catalysts: towards selective CO2 reduction",
    )
    assert r.verdict == "suspect"
    assert r.detail["crossref_available"] is False


def test_layer3_other_crossref_errors_propagate(small_lib_path: Path) -> None:
    class Broken:
        def by_doi(self, doi: str) -> WorkMeta | None:
            raise PaperNestError(ErrorCode.INTERNAL, "bug")

        def search_title(self, title: str, *, threshold: float) -> TitleMatch | None:
            return None

    c = make_ctx(small_lib_path)
    c.crossref = Broken()
    c.index.sync()
    with pytest.raises(PaperNestError):
        dedupe.check(
            c,
            doi="10.5555/fx.c10",
            title="Nickel single-atom catalysts: towards selective CO2 reduction",
        )


def test_missing_doi_placeholders_single_definition(ctx: ServiceContext) -> None:
    """dedupe 只认 core.textsim 里那一份占位值：占位 DOI 不查层一，占位标题不进层二。"""
    for placeholder in sorted(MISSING_DOI_VALUES):
        r = dedupe.check(ctx, doi=placeholder, title="Brand new fictional topic number seven")
        assert r.verdict == "new", placeholder
    # 库里有 DOI 为空的文献（Layered-Oxide…、Sparse record）：占位 DOI 不得与它们"相同"
    r = dedupe.check(ctx, doi="N/A", title="Layered oxide transport properties")
    assert (r.verdict, r.layer) == ("duplicate", "title")  # 因标题而重复，而非 DOI 命中
    for placeholder in sorted(MISSING_TITLE_VALUES):
        r = dedupe.check(ctx, doi=None, title=placeholder)
        assert r.verdict == "new", placeholder
        assert "标题缺失" in r.reason


def test_missing_title_still_checks_doi_layer(ctx: ServiceContext) -> None:
    r = dedupe.check(ctx, doi="10.1000/fix.0001", title="unknown")
    assert (r.verdict, r.layer) == ("duplicate", "doi")
