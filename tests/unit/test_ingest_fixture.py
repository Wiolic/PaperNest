"""入库样例自身的一致性：每个情形的文件、LLM 响应、Crossref 回放与预期互相对得上。

第 3 段的全流程测试依赖这些样例；这里不测 ingest 本身，只用已有的 dedupe、si_pairing 与适配层
按规格 05 第 3、6、7 节的规则逐文件推演一遍，保证预期值（台账、审核 kind、citekey）不是空想。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from rapidfuzz import fuzz

from papernest.adapters.crossref import CrossrefApi
from papernest.adapters.pdf_text import find_dois
from papernest.core import citekey as ck
from papernest.core.models import IngestCfg, normalize_doi
from papernest.core.note_io import read_note
from papernest.core.textsim import normalize_title, title_similarity
from papernest.prompts.ingest_extract import IngestExtraction, schema_for
from papernest.prompts.si_identify import SiIdentification
from papernest.services import dedupe, si_pairing
from papernest.services.context import ServiceContext
from tests.helpers.ingest_fixture import (
    FixtureFile,
    FixtureLLM,
    IngestFixture,
    build_sources,
    configure_library,
    load_fixture,
    load_llm_responses,
    make_crossref,
    make_ctx,
    tree_snapshot,
)

FX = load_fixture()
RESPONSES = load_llm_responses()


@pytest.fixture
def built(small_lib_path: Path, tmp_path: Path) -> tuple[Path, Any]:
    configure_library(FX, small_lib_path)
    return small_lib_path, build_sources(FX, small_lib_path, tmp_path / "external")


def test_all_twenty_cases_covered_and_ids_unique() -> None:
    covered = {c for f in FX.files for c in f.cases}
    assert covered == set(range(1, 21))
    ids = [f.id for f in FX.files]
    assert len(ids) == len(set(ids))
    assert FX.version == 1


def test_files_are_generated_in_both_roots(built: tuple[Path, Any]) -> None:
    lib, src = built
    assert src.inbox_root == lib / "inbox"
    for f in FX.files:
        p = src.path(f.id)
        assert p.is_file(), f.id
        assert (lib / "inbox" in p.parents) == (f.root == "inbox")
    assert src.path("c18a").read_bytes() == src.path("c18b").read_bytes()
    assert src.path("c18a") != src.path("c18b")
    assert src.path("c04_si").suffix == ".PDF"  # 大写扩展名保留
    assert (lib / "inbox").is_dir() and not str(src.external_root).startswith(str(lib))


def test_scanned_pdf_and_word_files_read_back(built: tuple[Path, Any]) -> None:
    _lib, src = built
    from papernest.adapters.pdf_text import PdfiumExtractor

    ex = PdfiumExtractor()
    scanned = ex.extract(src.path("c12"))
    assert scanned.is_scanned and scanned.page_count == 2
    first = ex.extract(src.path("c01"), max_pages=1, max_chars=3000)
    assert not first.is_scanned
    assert "[fx:c01]" in first.text()
    assert "DOI: 10.5555/fx.c01" in first.text()
    word = ex.extract(src.path("c05_si3"))
    assert "Fictional word-format" in word.text()


def test_every_llm_response_validates_against_the_real_schema() -> None:
    strict = schema_for(FX.section_ids)
    for f in FX.files:
        if f.llm is None:
            continue
        data = RESPONSES[f.llm]
        schema = SiIdentification if f.expect.get("role") == "orphan" else strict
        assert schema.model_validate(data) is not None, f.id
    # 没有响应文件的文件不应带 llm，反之亦然
    assert {f.llm for f in FX.files if f.llm} == set(RESPONSES)


def test_totals_match_files() -> None:
    assert FX.totals["llm_calls"] == sum(
        1 for f in FX.files if f.expect.get("llm_calls") == 1 and f.id != "c18b"
    )
    assert FX.totals["plan_files"] == sum(1 for f in FX.files if f.expect["in_plan"])


def test_fixture_llm_dispatches_by_marker_and_rejects_unknown(built: tuple[Path, Any]) -> None:
    from papernest.adapters.pdf_text import PdfiumExtractor

    lib, src = built
    llm = FixtureLLM()
    text = PdfiumExtractor().extract(src.path("c01")).text()
    out = llm.complete_json("summarize", "sys", text, schema_for(FX.section_ids))
    assert out.doi == "10.5555/fx.c01"
    assert llm.count("c01") == 1 and llm.count() == 1
    with pytest.raises(AssertionError):
        llm.complete_json("summarize", "sys", "no marker here", schema_for(FX.section_ids))
    with pytest.raises(AssertionError, match="没有预置响应"):
        llm.complete_json("summarize", "sys", "[fx:c19]", schema_for(FX.section_ids))
    _ = lib


def test_fixture_llm_error_response() -> None:
    from papernest.adapters.llm import LLMOutputError

    llm = FixtureLLM({"bad": {"__error__": "llm_output"}})
    with pytest.raises(LLMOutputError):
        llm.complete_json("summarize", "s", "[fx:bad]", schema_for(FX.section_ids))


def test_expected_citekeys_unique_valid_and_derive_from_llm_fields(small_lib_path: Path) -> None:
    ctx = make_ctx(small_lib_path)
    known = {k.casefold() for k in ctx.library.known_citekeys()}
    seen: set[str] = set()
    for f in FX.files:
        key = f.expect.get("citekey")
        if not key or f.expect.get("role"):
            continue
        ck.validate(key)
        assert key.casefold() not in known and key.casefold() not in seen, f.id
        seen.add(key.casefold())
        if f.expect["ledger"]["outcome"] != "ingested":
            continue
        ex = IngestExtraction.model_validate(RESPONSES[f.id])
        abbr = ctx.vocab.journal_abbr(ex.journal) or ex.journal_abbr
        assert ex.condensed_title is not None
        assert ck.build(ex.year, abbr, ex.condensed_title) == key, f.id


def test_folder_pairing_matches_expected_roles(built: tuple[Path, Any]) -> None:
    lib, src = built
    cfg = ingest_cfg(lib)
    folders: dict[Path, list[FixtureFile]] = {}
    for f in FX.files:
        if f.expect["in_plan"]:
            folders.setdefault(src.path(f.id).parent, []).append(f)
    assert len(folders) >= 10
    for members in folders.values():
        r = si_pairing.classify_folder([src.path(m.id) for m in members], cfg)
        for m in members:
            p = src.path(m.id)
            role = m.expect.get("role")
            if role is None:
                assert p in r.mains, m.id
            elif role == "si_of":
                assert p in r.pairs[src.path(m.expect["main"])], m.id
            elif role == "weak_si":
                assert r.weak == {src.path(m.expect["main"]): p}, m.id
            elif role == "orphan":
                assert p in r.unpaired_si, m.id


def ingest_cfg(lib: Path) -> IngestCfg:
    from papernest.core.library import Library

    return Library.open(lib).config.ingest


def test_excluded_folder_and_dup_file_expectations(built: tuple[Path, Any]) -> None:
    lib, src = built
    excluded = FX.by_id("c19")
    assert excluded.expect["in_plan"] is False
    assert excluded.path.split("/")[0] in ingest_cfg(lib).exclude_folder_names
    dup = FX.by_id("c18b")
    assert dup.expect["plan_skip"] == "same_batch_duplicate"


def local_doi_hit(ctx: ServiceContext, path: Path) -> bool:
    """规格 05 第 3.3 节第 3 步：第 1 页 DOI 命中库内文献且标题 partial_ratio ≥ 90。"""
    page = ctx.require_pdf_text().extract(path, max_pages=1).text()
    norm_page = normalize_title(page)
    for doi in find_dois(page):
        for hit in ctx.index.find_by_doi(doi):
            row = ctx.index.get(hit)
            assert row is not None
            if fuzz.partial_ratio(normalize_title(row.title), norm_page) >= 90:
                return True
    return False


def test_local_doi_precheck_only_hits_the_intended_file(built: tuple[Path, Any]) -> None:
    lib, src = built
    ctx = make_ctx(lib)
    ctx.index.sync()
    hits = {
        f.id
        for f in FX.files
        if f.kind == "pdf" and f.expect["in_plan"] and local_doi_hit(ctx, src.path(f.id))
    }
    assert hits == {f.id for f in FX.files if f.expect.get("dedupe_layer") == "doi_local"}
    assert hits == {"c06"}
    # 案例 7：第 1 页确实含库内 DOI，只是标题对不上
    page = ctx.require_pdf_text().extract(src.path("c07"), max_pages=1).text()
    assert any(ctx.index.find_by_doi(d) for d in find_dois(page))


def resolve(cr: CrossrefApi, ex: IngestExtraction, threshold: float) -> dict[str, Any]:
    """规格 05 第 6 节的核实规则（只为校验样例，不是 ingest 的实现）。"""
    if ex.doi:
        w = cr.by_doi(ex.doi)
        if (
            w is not None
            and w.work_type == "journal-article"
            and title_similarity(w.title, ex.title or "") >= threshold
        ):
            return {"status": "verified", "source": "crossref_doi", "doi": w.doi, "work": w}
        m = cr.search_title(ex.title or "", threshold=threshold)
        if m is None:
            return {"status": "unverified", "source": "llm", "doi": ex.doi, "work": None}
        if m.work.doi == ex.doi:
            return {"status": "verified", "source": "crossref_doi", "doi": ex.doi, "work": m.work}
        return {
            "status": "conflict",
            "source": "llm",
            "doi": ex.doi,
            "found": m.work.doi,
            "work": m.work,
        }
    m = cr.search_title(ex.title or "", threshold=threshold)
    if m is None:
        return {"status": "none", "source": "llm", "doi": None, "work": None}
    return {"status": "verified", "source": "crossref_title", "doi": m.work.doi, "work": m.work}


def test_crossref_replay_covers_every_lookup_and_matches_expectations(
    built: tuple[Path, Any],
) -> None:
    lib, _src = built
    cr, transport = make_crossref()
    ctx = make_ctx(lib, crossref=cr)
    ctx.index.sync()
    threshold = ctx.library.config.ingest.crossref_title_threshold
    checked = 0
    for f in FX.files:
        if not f.llm or f.expect.get("role") == "orphan":
            continue
        if f.id in {"c06", "c13", "c18b"}:
            continue
        ex = IngestExtraction.model_validate(RESPONSES[f.id])
        if not ex.is_journal_article:
            continue
        res = resolve(cr, ex, threshold)
        checked += 1
        e = f.expect
        if "doi_status" in e:
            assert res["status"] == e["doi_status"], f.id
        if "source" in e:
            assert res["source"] == e["source"], f.id
        if "doi" in e:
            assert res["doi"] == e["doi"], f.id
        if e.get("found_doi"):
            assert res["found"] == e["found_doi"], f.id
        # 3.3 第 8 步：查重
        if res["status"] == "conflict" or f.id == "c14":
            continue
        title = res["work"].title if res["work"] else (ex.title or "")
        verdict = dedupe.check(ctx, doi=res["doi"], title=title)
        layer = e.get("dedupe_layer")
        if layer == "title":
            assert (verdict.verdict, verdict.layer) == ("duplicate", "title"), f.id
            assert verdict.match == e["ledger"]["citekey"]
        elif layer == "title_suspect":
            assert verdict.verdict == "suspect", f.id
            assert verdict.match == e["match"]
        elif layer == "title_distinct":
            assert verdict.verdict == "new" and verdict.warnings, f.id
        else:
            assert verdict.verdict == "new", (f.id, verdict)
    assert checked >= 14
    assert len(transport.requests) > 20


def test_metadata_missing_and_journal_expectations(small_lib_path: Path) -> None:
    ctx = make_ctx(small_lib_path)
    # 14：年份缺失，且 Crossref 查不到，所以进 metadata_missing(year)
    ex14 = IngestExtraction.model_validate(RESPONSES["c14"])
    assert ex14.year is None and ex14.doi is None
    assert FX.by_id("c14").expect["review"] == {"kind": "metadata_missing", "reason": "year"}
    # 15a：词表没有的新期刊，抽取给出可用缩写；15b：缩写已被别的期刊占用
    ex_a = IngestExtraction.model_validate(RESPONSES["c15a"])
    assert ctx.vocab.journal(ex_a.journal) is None
    ctx.vocab.add_journal(ex_a.journal or "", ex_a.journal_abbr or "", unreviewed=True)
    ex_b = IngestExtraction.model_validate(RESPONSES["c15b"])
    assert ctx.vocab.journal(ex_b.journal) is None
    from papernest.core.errors import ErrorCode, PaperNestError

    with pytest.raises(PaperNestError) as ei:
        ctx.vocab.add_journal(ex_b.journal or "", ex_b.journal_abbr or "")
    assert ei.value.code == ErrorCode.VOCAB_CONFLICT
    # 15a 的标签不在词表，入库时会自动新增 unreviewed
    assert not ctx.vocab.normalize_tag(ex_a.tags[0])[1]
    # 其余标签都在词表里
    for f in FX.files:
        if f.llm and f.id not in {"c15a", "c13", "c17a", "c17b"}:
            ex = IngestExtraction.model_validate(RESPONSES[f.id])
            assert all(ctx.vocab.normalize_tag(t)[1] for t in ex.tags), f.id


def test_orphan_expectations_follow_identify_orphan(built: tuple[Path, Any]) -> None:
    lib, src = built
    ctx = make_ctx(lib, llm=FixtureLLM())
    ctx.index.sync()
    for fid in ("c17a", "c17b", "c17c"):
        f = FX.by_id(fid)
        m = si_pairing.identify_orphan(ctx, src.path(fid), "job")
        assert m.action == f.expect["orphan"], fid
        if f.expect["orphan"] == "review":
            assert m.reason == f.expect["review"]["reason"], fid
        if "best" in f.expect:
            assert m.best is not None and m.best[0] == f.expect["best"]
        if f.expect["orphan"] == "bind":
            assert m.best is not None and m.best[0] == f.expect["ledger"]["citekey"]
    assert ctx.llm is not None and isinstance(ctx.llm, FixtureLLM)
    assert ctx.llm.count() == 2  # c17c 是 .doc，不调 LLM


def test_binding_orphan_c17a_produces_expected_file_and_si_files(built: tuple[Path, Any]) -> None:
    lib, src = built
    ctx = make_ctx(lib)
    target = FX.by_id("c17a").expect["ledger"]["citekey"]
    plan = si_pairing.plan_bind(ctx, target, [src.path("c17a")])
    assert plan.dest_names == [FX.by_id("c17a").expect["dest"]]
    si_pairing.apply_bind(ctx, plan)
    note = read_note(ctx.library.note_path(target), ctx.library.config.note.sections)
    assert note.paper.si_files == plan.dest_names


def test_external_source_snapshot_is_stable_under_read_only_helpers(
    built: tuple[Path, Any],
) -> None:
    lib, src = built
    before = tree_snapshot(src.external_root)
    ctx = make_ctx(lib, llm=FixtureLLM(), crossref=make_crossref()[0])
    for fid in ("c01", "c17a", "c17b", "c17c", "c12"):
        ctx.require_pdf_text()
        if FX.by_id(fid).kind != "doc":
            ctx.pdf_text.extract(src.path(fid))  # type: ignore[union-attr]
    assert tree_snapshot(src.external_root) == before
    assert len(before) >= 20


def test_normalized_doi_in_fixture_matches_prefix_convention() -> None:
    for name, data in RESPONSES.items():
        doi = data.get("doi")
        if doi:
            assert normalize_doi(doi) == doi
            assert doi.startswith("10.5555/fx."), name


def test_fixture_description_mentions_existing_library() -> None:
    assert isinstance(FX, IngestFixture)
    assert "library_small" in FX.description
