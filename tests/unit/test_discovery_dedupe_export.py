"""查新去重（规格 08 第 4.4 节每一行）与导出（4.6）。"""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest

from papernest.core import textsim
from papernest.core.textsim import title_similarity
from papernest.prompts import ingest_extract
from papernest.services import discovery as svc
from papernest.services.discovery import DiscoverParams, DiscoverResult
from papernest.services.jobs import run_foreground
from tests.helpers.discovery_env import (
    FIELD,
    Q1,
    Q2,
    FakeOpenAlex,
    open_ctx,
    set_discovery_toml,
    work,
)

SRC = Path(svc.__file__).parent


def go(ctx, **kw):  # type: ignore[no-untyped-def]
    rec = run_foreground(
        ctx, "discover", DiscoverParams(field=FIELD, **kw).model_dump(mode="json"), console=False
    )
    assert rec.status == "succeeded", rec.error
    return DiscoverResult.model_validate(rec.result)


def one_hit_run(lib: Path, monkeypatch: pytest.MonkeyPatch, *works, setup=None):  # type: ignore[no-untyped-def]
    ctx = open_ctx(lib, FakeOpenAlex({Q1: list(works), Q2: []}), monkeypatch=monkeypatch)
    if setup:
        setup(ctx)
    res = go(ctx)
    return ctx, res, {h.key: h for h in svc.list_hits(ctx, res.run_id)}


@pytest.fixture
def lib(small_lib_path: Path) -> Path:
    return small_lib_path


def test_row1_dismissed_by_doi_and_by_title_when_a_doi_is_missing(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def setup(ctx):  # type: ignore[no-untyped-def]
        ctx.state.wanted_add(
            id="w-d1", doi="10.5555/d.0001", title="Dismissed paper on Ir", status="dismissed"
        )
        ctx.state.wanted_add(id="w-d2", doi="10.5555/d.0002", title="Another dismissed Ir work")
        ctx.state.wanted_update("w-d2", status="dismissed")

    _, _, hits = one_hit_run(
        lib,
        monkeypatch,
        work("10.5555/d.0001", "Totally different title"),  # DOI 相等
        work(None, "Another dismissed Ir work"),  # 本身无 DOI：比标题
        work(
            "10.5555/d.9999", "Another dismissed Ir work"
        ),  # 双方都有 DOI 且不同：不当作 dismissed
        setup=setup,
    )
    assert hits["doi:10.5555/d.0001"].status == "dismissed"
    assert hits["doi:10.5555/d.0001"].wanted_id == "w-d1"
    no_doi = next(h for h in hits.values() if h.doi is None)
    assert no_doi.status == "dismissed" and no_doi.wanted_id == "w-d2"
    assert hits["doi:10.5555/d.9999"].status == "new"


def test_row2_in_library_by_doi_then_title(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, hits = one_hit_run(
        lib,
        monkeypatch,
        work("10.1000/FIX.0009", "Some other wording entirely"),  # 大小写经 normalize_doi
        work(None, "Layered oxide transport properties"),
    )
    by_doi = hits["doi:10.1000/fix.0009"]
    assert (by_doi.status, by_doi.matched_by, by_doi.matched_citekey) == (
        "in_library",
        "doi",
        "2020-NatEnergy-Solid-State-Battery",
    )
    by_title = next(h for h in hits.values() if h.doi is None)
    assert by_title.status == "in_library" and by_title.matched_by == "title"
    assert by_title.matched_citekey == "2021-Science-Layered-Oxide-Transport"
    assert by_title.similarity == 1.0


def test_title_threshold_boundary(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = "Layered oxide transport properties", "Layered oxide transport propertieZ and more"
    sim = title_similarity(a, b)
    assert 0.5 < sim < 1.0
    set_discovery_toml(lib, title_duplicate_threshold=sim)
    _, _, hits = one_hit_run(lib, monkeypatch, work(None, b))
    assert next(iter(hits.values())).status == "in_library"  # 恰好等于阈值：算重复
    set_discovery_toml(lib, title_duplicate_threshold=min(sim + 0.01, 1.0))
    # 重复的 [discovery] 段会让 toml 无效，改写文件
    text = (lib / "papernest.toml").read_text(encoding="utf-8").split("\n[discovery]")[0]
    (lib / "papernest.toml").write_text(
        text + f"\n[discovery]\ntitle_duplicate_threshold = {min(sim + 0.01, 1.0)}\n",
        encoding="utf-8",
    )
    _, _, hits = one_hit_run(lib, monkeypatch, work(None, b))
    assert next(iter(hits.values())).status == "new"


def _cache(ctx, sha: str, doi: str | None, title: str) -> None:  # type: ignore[no-untyped-def]
    ctx.state.extract_cache_put(
        sha,
        ingest_extract.PROMPT_VERSION,
        ctx.library.config.llm.model_summarize,
        {"doi": doi, "title": title},
    )


def test_row3_excluded_via_ledger_and_extract_cache(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def setup(ctx):  # type: ignore[no-untyped-def]
        ctx.state.ledger_put("a" * 64, "ex.pdf", "excluded")
        _cache(ctx, "a" * 64, "10.5555/x.0001", "Excluded earlier paper")
        ctx.state.ledger_put("b" * 64, "nocache.pdf", "excluded")  # 没有抽取缓存：不参与

    _, _, hits = one_hit_run(
        lib,
        monkeypatch,
        work("10.5555/x.0001", "Excluded earlier paper"),
        work("10.5555/x.0002", "Excluded earlier paper"),  # 标题相似也算
        work("10.5555/x.0003", "Nocache paper unrelated to anything"),
        setup=setup,
    )
    assert hits["doi:10.5555/x.0001"].status == "excluded"
    assert hits["doi:10.5555/x.0001"].matched_by == "doi"
    assert hits["doi:10.5555/x.0002"].status == "excluded"
    assert hits["doi:10.5555/x.0002"].matched_by == "title"
    assert hits["doi:10.5555/x.0003"].status == "new"


def test_row4_in_inbox_from_ledger_and_downloaded_wanted(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def setup(ctx):  # type: ignore[no-untyped-def]
        ctx.state.ledger_put("c" * 64, "p.pdf", "pending_review")
        _cache(ctx, "c" * 64, "10.5555/i.0001", "Pending review paper")
        ctx.state.ledger_put("d" * 64, "q.pdf", "in_progress")
        _cache(ctx, "d" * 64, None, "Claimed paper being ingested")
        ctx.state.wanted_add(id="w-dl", doi="10.5555/i.0003", title="Downloaded paper")
        ctx.state.wanted_update("w-dl", status="downloaded", inbox_path="acquired/x.pdf")

    _, _, hits = one_hit_run(
        lib,
        monkeypatch,
        work("10.5555/i.0001", "Whatever"),
        work(None, "Claimed paper being ingested"),
        work("10.5555/i.0003", "Whatever else"),
        setup=setup,
    )
    assert {h.status for h in hits.values()} == {"in_inbox"}


def test_row5_wanted_and_row6_new(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def setup(ctx):  # type: ignore[no-untyped-def]
        ctx.state.wanted_add(id="w-1", doi="10.5555/w.0001", title="Wanted paper")
        ctx.state.wanted_add(id="w-2", doi="10.5555/w.0002", title="Failed paper")
        ctx.state.wanted_update("w-2", status="failed")

    _, res, hits = one_hit_run(
        lib,
        monkeypatch,
        work("10.5555/w.0001", "Wanted paper"),
        work("10.5555/w.0002", "Different"),
        work("10.5555/w.0003", "Brand new paper"),
        setup=setup,
    )
    assert (hits["doi:10.5555/w.0001"].status, hits["doi:10.5555/w.0001"].wanted_id) == (
        "wanted",
        "w-1",
    )
    assert hits["doi:10.5555/w.0002"].status == "wanted"  # 其他状态都算
    assert (
        hits["doi:10.5555/w.0003"].status == "new" and hits["doi:10.5555/w.0003"].wanted_id is None
    )
    assert res.counts["wanted"] == 2 and res.counts["new"] == 1


def test_priority_dismissed_beats_in_library_beats_wanted(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def setup(ctx):  # type: ignore[no-untyped-def]
        ctx.state.wanted_add(id="w-x", doi="10.1000/fix.0009", title="x", status="dismissed")
        ctx.state.wanted_add(id="w-y", doi="10.1000/fix.0001", title="y")  # 既在库又在 wanted

    _, _, hits = one_hit_run(
        lib,
        monkeypatch,
        work("10.1000/fix.0009", "Solid-state battery interfaces"),
        work("10.1000/fix.0001", "Nickel single-atom catalysts"),
        setup=setup,
    )
    assert hits["doi:10.1000/fix.0009"].status == "dismissed"
    assert hits["doi:10.1000/fix.0001"].status == "in_library"


def test_first_seen_run(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeOpenAlex({Q1: [work("10.5555/f.0001", "Seen in the first run")], Q2: []})
    ctx = open_ctx(lib, fake, monkeypatch=monkeypatch)
    r1 = go(ctx)
    fake.works[Q1].append(work("10.5555/f.0002", "Only in the second run"))
    r2 = go(ctx)
    hits = {h.key: h for h in svc.list_hits(ctx, r2.run_id)}
    assert hits["doi:10.5555/f.0001"].first_seen_run == r1.run_id  # 以前出现过
    assert hits["doi:10.5555/f.0002"].first_seen_run == r2.run_id  # 本次首次出现
    first = {h.key: h for h in svc.list_hits(ctx, r1.run_id)}
    assert first["doi:10.5555/f.0001"].first_seen_run == r1.run_id


def test_dedupe_never_touches_library_files(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = {p: p.read_bytes() for p in (lib / "notes").glob("*.md")}
    one_hit_run(lib, monkeypatch, work("10.1000/fix.0009", "Solid-state battery interfaces"))
    assert {p: p.read_bytes() for p in (lib / "notes").glob("*.md")} == before


def test_missing_doi_placeholders_single_definition(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 源码里没有自己的占位值集合，也不直接引用那个集合
    for name in ("discovery.py", "discovery_dedupe.py", "discovery_export.py"):
        src = (SRC / name).read_text(encoding="utf-8")
        assert "MISSING_DOI_VALUES" not in src, name
        assert '"n/a"' not in src.lower() and '"not available"' not in src.lower(), name
    # 行为上跟着 textsim 走：往那一份里加一个占位词，discovery 立即认它是"没有 DOI"
    monkeypatch.setattr(textsim, "MISSING_DOI_VALUES", textsim.MISSING_DOI_VALUES | {"tbd-doi"})
    _, _, hits = one_hit_run(
        lib,
        monkeypatch,
        work("tbd-doi", "Paper with a custom placeholder DOI", oa_id="W901"),
        work("N/A", "Paper with the stock placeholder DOI", oa_id="W902"),
    )
    assert set(hits) == {"openalex:W901", "openalex:W902"}
    assert all(h.doi is None for h in hits.values())


# ---- 导出 ----


def _export_setup(lib: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    def setup(ctx):  # type: ignore[no-untyped-def]
        ctx.state.wanted_add(id="w-1", doi="10.5555/e.0009", title="Already wanted paper on Ir")

    works = [
        work("10.5555/e.0001", "IrO2 catalyst study", year=2023, is_oa=True),
        work("10.5555/e.0002", "Ruthenium based anode", year=2025),
        work("10.5555/e.0003", "Unclassified catalyst topic", year=2024),
        work("10.5555/e.0004", "Another Ir study", year=2025),
        work("10.1000/fix.0009", "Solid-state battery interfaces"),
        work("10.5555/e.0009", "Already wanted paper on Ir"),
    ]
    return one_hit_run(lib, monkeypatch, *works, setup=setup)


def test_export_xlsx_columns_widths_and_order(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, res, _ = _export_setup(lib, monkeypatch)
    xlsx = Path(res.xlsx_path)
    assert xlsx.parent == lib / "exports" / "discovery" and xlsx.suffix == ".xlsx"
    short = res.run_id[2:]
    assert xlsx.name == f"{FIELD}-20261205-{short}.xlsx"
    wb = openpyxl.load_workbook(xlsx)
    assert wb.sheetnames == ["candidates"]
    ws = wb["candidates"]
    rows = list(ws.iter_rows(values_only=True))
    assert list(rows[0]) == [
        "Title", "Authors", "Journal", "Year", "DOI", "Link", "Status", "Category", "Note",
    ]  # fmt: skip
    widths = [ws.column_dimensions[c].width for c in "ABCDEFGHI"]
    assert widths == [55, 35, 30, 8, 22, 35, 18, 14, 30]
    body = rows[1:]
    assert len(body) == 6  # 全部命中都列
    statuses = [r[6] for r in body]
    assert statuses[:4] == ["new"] * 4 and set(statuses[4:]) == {"in_library", "wanted"}
    # new 内：按分类（Ir-based 在 Ru-based 前，Unclear 最后）再年份倒序
    assert [r[0] for r in body[:4]] == [
        "Another Ir study",
        "IrO2 catalyst study",
        "Ruthenium based anode",
        "Unclassified catalyst topic",
    ]
    first = body[1]
    assert first[1] == "Ann Author; Bo Writer" and first[4] == "10.5555/e.0001"
    assert first[5] == "https://doi.org/10.5555/e.0001" and first[7] == "Ir-based"
    assert "OA" in first[8]
    lib_row = next(r for r in body if r[6] == "in_library")
    assert "2020-NatEnergy-Solid-State-Battery" in lib_row[8]


def test_export_summary_header_and_only_new(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, res, _ = _export_setup(lib, monkeypatch)
    text = Path(res.summary_path).read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines[0] == "共 6 条候选, 4 条需要下载（按分类列出, 1 条已在库跳过）"
    assert lines[1] == "已在 inbox 0 条，已排除 0 条，已在待下载清单 1 条，已标不要 0 条"
    assert "## Ir-based（2）" in text and "## Unclear（1）" in text
    assert "- IrO2 catalyst study | Nature 2025 | 10.5555/e.0001" in text.replace("2023", "2025")
    assert "Solid-state battery" not in text and "Already wanted" not in text  # 只列 new
    assert "分类为关键词粗分，交叉体系请人工核实" in text
    assert Path(res.summary_path).name.endswith(".summary.txt")


def test_export_run_is_repeatable_and_marks_earlier_sightings(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeOpenAlex({Q1: [work("10.5555/r.0001", "Repeat study of Ir")], Q2: []})
    ctx = open_ctx(lib, fake, monkeypatch=monkeypatch)
    go(ctx)
    r2 = go(ctx)
    ex = svc.export_run(ctx, r2.run_id)
    assert ex.xlsx_path.is_file() and ex.summary_path.is_file()
    assert "| 以前出现过" in ex.summary
    ws = openpyxl.load_workbook(ex.xlsx_path)["candidates"]
    note = next(ws.iter_rows(min_row=2, values_only=True))[8]
    assert "以前出现过（" in note
    # 状态联动后再导出：命中改成 wanted，summary 不再列它
    key = "doi:10.5555/r.0001"
    ctx.state.discovery_hit_update(r2.run_id, key, status="wanted")
    assert "Repeat study" not in svc.export_run(ctx, r2.run_id).summary


def test_export_uses_shared_xlsx_helper() -> None:
    assert "openpyxl" not in (SRC / "discovery_export.py").read_text(encoding="utf-8")
    assert "openpyxl" not in (SRC / "discovery.py").read_text(encoding="utf-8")
    assert "write_xlsx_table" in (SRC / "discovery_export.py").read_text(encoding="utf-8")
