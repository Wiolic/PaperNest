"""挂回 PDF（规格 10e 第 6.1–6.4 节、第 7.2–7.3 节）：自动挂回、手动附上、找 PDF、体检与导出适配。

全部替身：真实 PDF 抽取（本地 pdfium）、脚本化 LLM、不连网。库用 library_small 的可写副本，
把"2023-JACS-Nickel-Catalyst-Selective"（DOI 10.1000/fix.0001）的主文件删掉来造"没有主文件的条目"。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import sha256_file
from papernest.core.note_io import dump_note, read_note
from papernest.core.state import DiscoveryHit
from papernest.services import acquire_wanted as aw
from papernest.services import attach, doctor, exports, overview, paper_edit, performance
from papernest.services.context import ServiceContext
from papernest.services.ingest import IngestParams, IngestReport
from papernest.services.jobs import run_foreground
from papernest.services.papers import PaperSelection
from tests.helpers.ingest_fixture import FIXTURE_DIR, FixtureLLM, make_ctx
from tests.helpers.minipdf import make_pdf, write_pdf

CK = "2023-JACS-Nickel-Catalyst-Selective"
DOI = "10.1000/fix.0001"
TITLE = "Nickel single-atom catalysts: toward selective CO2 reduction"
PAGE1 = (
    f"{TITLE}\n\nMira Ostrova, Daniel Kessler\n\nJournal of the American Chemical Society, 2023\n\n"
    f"DOI: {DOI}\n\nAbstract: a fictional abstract written for the PaperNest test fixtures."
)
PAGE2 = "1. Introduction\n\nThis fictional body text exists only for tests."


@pytest.fixture
def ctx(small_lib_path: Path) -> ServiceContext:
    return make_ctx(small_lib_path, llm=FixtureLLM({}))


def _drop_main(ctx: ServiceContext, ck: str = CK) -> None:
    main = ctx.library.main_file(ck)
    assert main is not None
    main.unlink()
    ctx.library.text_path(ck).unlink(missing_ok=True)
    ctx.index.sync()


def _edit_note(ctx: ServiceContext, ck: str = CK, **fields: Any) -> None:
    lib = ctx.library
    note = read_note(lib.note_path(ck), lib.config.note.sections)
    lib.atomic_write(
        lib.note_path(ck),
        dump_note(note.model_copy(update={"paper": note.paper.model_copy(update=fields)})),
    )
    ctx.index.sync()


def _inbox_pdf(ctx: ServiceContext, name: str, pages: list[str], sub: str = "t") -> Path:
    path = ctx.library.root / "inbox" / sub / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return write_pdf(path, pages)


def _ingest(ctx: ServiceContext, folder: Path) -> IngestReport:
    params = IngestParams(sources=[folder])
    rec = run_foreground(ctx, "ingest", params.model_dump(mode="json"), console=False)
    assert rec.status == "succeeded", rec.error
    assert rec.result is not None
    return IngestReport.model_validate(rec.result)


def _note_bytes(ctx: ServiceContext, ck: str = CK) -> bytes:
    return ctx.library.note_path(ck).read_bytes()


def _reviews(ctx: ServiceContext, kind: str) -> list[Any]:
    return [i for i in ctx.state.review_list(status=None) if i.kind == kind]


# ---- 6.1 入库流水线自动挂回 ----


def test_local_doi_hit_without_main_attaches(ctx: ServiceContext) -> None:
    _drop_main(ctx)
    before = _note_bytes(ctx)
    src = _inbox_pdf(ctx, "nickel.pdf", [PAGE1, PAGE2])
    pdf_bytes = src.read_bytes()
    report = _ingest(ctx, src.parent)

    assert not report.duplicates and not report.ingested and not report.errors
    [item] = report.attached
    assert item.citekey == CK and item.layer == "doi_local" and item.review_id is None
    main = ctx.library.main_file(CK)
    assert main is not None and main.read_bytes() == pdf_bytes
    assert not src.exists()  # 从 inbox 移走，不留副本
    assert not src.parent.exists()  # 空目录一并清掉
    assert "toward selective" in ctx.library.text_path(CK).read_text(encoding="utf-8")
    assert _note_bytes(ctx) == before  # 笔记一个字节都没动（没有 SI）
    entry = ctx.state.ledger_get(sha256_file(main))
    assert entry is not None and entry.outcome == "attached" and entry.citekey == CK
    assert not _reviews(ctx, "fulltext_rewrite")  # 全文笔记缺 PDF 挂回，不问
    assert ctx.index.get(CK).has_pdf  # type: ignore[union-attr]
    assert not ctx.state.triage_list() or all(t.citekey != CK for t in ctx.state.triage_list())


def test_attach_opens_fulltext_rewrite_review_for_abstract_note(ctx: ServiceContext) -> None:
    _drop_main(ctx)
    _edit_note(ctx, note_basis="abstract")
    src = _inbox_pdf(ctx, "nickel.pdf", [PAGE1, PAGE2])
    report = _ingest(ctx, src.parent)

    [item] = report.attached
    assert item.review_id is not None and item.review_id in report.review
    [rv] = _reviews(ctx, "fulltext_rewrite")
    assert rv.id == item.review_id and rv.status == "open"
    assert rv.payload["citekey"] == CK and rv.payload["note_basis"] == "abstract"
    assert rv.payload["pdf_name"] == "nickel.pdf"
    assert rv.payload["pages"] == 2 and rv.payload["char_count"] > 0
    # 题录与笔记其余字段不变，note_basis 也不因挂上 PDF 而改
    note = read_note(ctx.library.note_path(CK), ctx.library.config.note.sections)
    assert note.paper.note_basis == "abstract" and note.paper.title == TITLE


def test_main_present_stays_duplicate(ctx: ServiceContext) -> None:
    src = _inbox_pdf(ctx, "nickel.pdf", [PAGE1, PAGE2])
    report = _ingest(ctx, src.parent)
    assert not report.attached and report.duplicates[0].match == CK
    assert report.duplicates[0].layer == "doi_local"


def test_webpage_entry_is_not_attached(ctx: ServiceContext) -> None:
    _drop_main(ctx)
    _edit_note(ctx, entry_type="webpage")
    src = _inbox_pdf(ctx, "nickel.pdf", [PAGE1, PAGE2])
    report = _ingest(ctx, src.parent)
    assert not report.attached and report.duplicates[0].match == CK
    assert ctx.library.main_file(CK) is None


def test_attach_binds_si_and_only_touches_si_files(ctx: ServiceContext) -> None:
    _drop_main(ctx)
    src = _inbox_pdf(
        ctx, "Nickel single atom catalysts selective CO2 reduction.pdf", [PAGE1, PAGE2]
    )
    si = _inbox_pdf(
        ctx,
        "Nickel single atom catalysts selective CO2 reduction SI.pdf",
        ["Supporting Information\n\nFictional tables."],
    )
    before = read_note(ctx.library.note_path(CK), ctx.library.config.note.sections)
    report = _ingest(ctx, src.parent)

    [item] = report.attached
    assert item.si == [f"{CK}_SI.pdf"]
    assert (ctx.library.papers_dir / f"{CK}_SI.pdf").is_file() and not si.exists()
    after = read_note(ctx.library.note_path(CK), ctx.library.config.note.sections)
    assert after.paper.si_files == [f"{CK}_SI.pdf"]
    assert after.paper.model_copy(update={"si_files": []}) == before.paper.model_copy(
        update={"si_files": []}
    )
    assert after.sections == before.sections


def test_doi_layer_attach_after_extraction(ctx: ServiceContext) -> None:
    """首页没有 DOI（本地预查落空），LLM 抽出的 DOI 在库里：走 finalize_paper 的 doi 层。"""
    _drop_main(ctx)
    resp = json.loads((FIXTURE_DIR / "llm" / "c01.json").read_text(encoding="utf-8"))
    resp["doi"] = DOI
    llm = FixtureLLM({"att": resp})
    ctx.llm = llm
    src = _inbox_pdf(ctx, "x.pdf", ["A paper about nickel.\n[fx:att]", PAGE2])
    report = _ingest(ctx, src.parent)

    assert llm.count() == 1
    [item] = report.attached
    assert item.citekey == CK and item.layer == "doi"
    assert ctx.library.main_file(CK) is not None
    assert ctx.library.text_path(CK).is_file()
    assert not report.ingested and not report.duplicates


def test_same_doi_several_papers_is_not_auto_attached(ctx: ServiceContext) -> None:
    _drop_main(ctx)
    lib = ctx.library
    twin = "2023-JACS-Nickel-Catalyst-Selective-2"
    note = read_note(lib.note_path(CK), lib.config.note.sections)
    lib.atomic_write(
        lib.note_path(twin),
        dump_note(
            note.model_copy(update={"paper": note.paper.model_copy(update={"citekey": twin})})
        ),
    )
    ctx.index.sync()
    assert len(ctx.index.find_by_doi(DOI)) == 2

    # 本地预查：不直接丢，也不挂，交给完整流程
    resp = json.loads((FIXTURE_DIR / "llm" / "c01.json").read_text(encoding="utf-8"))
    resp["doi"] = DOI
    ctx.llm = FixtureLLM({"amb": resp})
    src = _inbox_pdf(ctx, "nickel.pdf", [PAGE1 + "\n[fx:amb]", PAGE2])
    report = _ingest(ctx, src.parent)

    assert not report.attached and not report.duplicates and len(report.review) == 1
    [rv] = _reviews(ctx, "duplicate")
    assert rv.payload["layer"] == "doi"
    assert lib.main_file(CK) is None and lib.main_file(twin) is None


def test_attach_marks_related_wanted_ingested(ctx: ServiceContext) -> None:
    _drop_main(ctx)
    res = aw.wanted_for_paper(ctx, CK)
    wid = res.added[0].id
    src = _inbox_pdf(ctx, "nickel.pdf", [PAGE1, PAGE2])
    _ingest(ctx, src.parent)
    w = ctx.state.wanted_get(wid)
    assert w is not None and w.status == "ingested" and w.citekey == CK


# ---- 6.2 手动附上 ----


def test_manual_attach_copies_and_records(ctx: ServiceContext, tmp_path: Path) -> None:
    _drop_main(ctx)
    (tmp_path / "elsewhere").mkdir()
    src = write_pdf(tmp_path / "elsewhere" / "n.pdf", [PAGE1, PAGE2])
    before = _note_bytes(ctx)
    plan = attach.plan_attach_pdf(ctx, CK, src)
    assert plan.warnings == [] and plan.pdf_doi == DOI and plan.pages == 2 and not plan.scanned
    assert ctx.library.main_file(CK) is None  # 预览不写库
    res = attach.apply_attach_pdf(ctx, plan)

    assert src.is_file()  # 本机文件复制不移动
    assert ctx.library.main_file(CK) is not None and res.text_written
    assert res.review_id is None and _note_bytes(ctx) == before
    entry = ctx.state.ledger_get(plan.sha256)
    assert entry is not None and entry.outcome == "attached" and entry.citekey == CK


def test_manual_attach_abstract_note_returns_review_id(ctx: ServiceContext, tmp_path: Path) -> None:
    _drop_main(ctx)
    _edit_note(ctx, note_basis="metadata")
    src = write_pdf(tmp_path / "n.pdf", [PAGE1, PAGE2])
    res = attach.apply_attach_pdf(ctx, attach.plan_attach_pdf(ctx, CK, src))
    assert res.review_id is not None
    rv = ctx.state.review_get(res.review_id)
    assert rv is not None and rv.kind == "fulltext_rewrite"
    assert rv.payload["note_basis"] == "metadata" and rv.payload["pdf_name"] == "n.pdf"


def test_manual_attach_warnings_doi_differs_and_scanned(
    ctx: ServiceContext, tmp_path: Path
) -> None:
    _drop_main(ctx)
    other = write_pdf(tmp_path / "o.pdf", [PAGE1.replace(DOI, "10.9999/other.1"), PAGE2])
    plan = attach.plan_attach_pdf(ctx, CK, other)
    assert [w.code for w in plan.warnings] == ["doi_differs"]
    scanned = write_pdf(tmp_path / "s.pdf", ["", ""])
    plan = attach.plan_attach_pdf(ctx, CK, scanned)
    assert plan.scanned and [w.code for w in plan.warnings] == ["scanned"]
    res = attach.apply_attach_pdf(ctx, plan)
    assert not res.text_written and not ctx.library.text_path(CK).exists()
    assert ctx.library.main_file(CK) is not None  # 扫描件照挂


def test_manual_attach_rejections(ctx: ServiceContext, tmp_path: Path) -> None:
    good = write_pdf(tmp_path / "g.pdf", [PAGE1, PAGE2])
    with pytest.raises(PaperNestError) as ei:  # 已有主文件
        attach.plan_attach_pdf(ctx, CK, good)
    assert ei.value.code == ErrorCode.FILE_EXISTS
    _drop_main(ctx)
    fake = tmp_path / "f.pdf"
    fake.write_bytes(b"not a pdf at all")
    with pytest.raises(PaperNestError) as ei:
        attach.plan_attach_pdf(ctx, CK, fake)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError) as ei:
        attach.plan_attach_pdf(ctx, "2099-No-Such", good)
    assert ei.value.code == ErrorCode.CITEKEY_NOT_FOUND
    _edit_note(ctx, entry_type="webpage")
    with pytest.raises(PaperNestError) as ei:  # 网页条目
        attach.plan_attach_pdf(ctx, CK, good)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    # 预览之后被别处补上主文件：执行时仍以 FILE_EXISTS 拒绝
    _edit_note(ctx, entry_type="article")
    plan = attach.plan_attach_pdf(ctx, CK, good)
    attach.apply_attach_pdf(ctx, plan)
    with pytest.raises(PaperNestError) as ei:
        attach.apply_attach_pdf(ctx, plan)
    assert ei.value.code == ErrorCode.FILE_EXISTS


def test_manual_attach_rejects_changed_file(ctx: ServiceContext, tmp_path: Path) -> None:
    _drop_main(ctx)
    src = write_pdf(tmp_path / "n.pdf", [PAGE1, PAGE2])
    plan = attach.plan_attach_pdf(ctx, CK, src)
    src.write_bytes(make_pdf(["changed after preview"]))
    with pytest.raises(PaperNestError) as ei:
        attach.apply_attach_pdf(ctx, plan)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


# ---- 6.3 找 PDF ----


def _hit(doi: str, title: str) -> DiscoveryHit:
    return DiscoveryHit(run_id="", key=f"doi:{doi}", doi=doi, title=title, year=2023)


def test_wanted_for_paper_prefills_citekey(ctx: ServiceContext) -> None:
    _drop_main(ctx)
    res = aw.wanted_for_paper(ctx, CK)
    [w] = res.added
    assert w.citekey == CK and w.doi == DOI and w.title == TITLE and w.year == 2023
    assert w.authors == ["Wei Zhang", "Xiaoming Li", "Anna van der Berg"]
    again = aw.wanted_for_paper(ctx, CK)  # 再点一次：已在清单
    assert not again.added and again.skipped[0].reason == "wanted"


def test_wanted_for_paper_rejections(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as ei:  # 有主文件
        aw.wanted_for_paper(ctx, CK)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    ck = "unknown-unknown-Sparse-Record"  # 没有 DOI 也没有主文件
    assert ctx.library.main_file(ck) is None
    with pytest.raises(PaperNestError) as ei:
        aw.wanted_for_paper(ctx, ck)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT and "附上 PDF" in ei.value.message
    with pytest.raises(PaperNestError) as ei:
        aw.wanted_for_paper(ctx, "2099-No-Such")
    assert ei.value.code == ErrorCode.CITEKEY_NOT_FOUND


def test_wanted_from_dois_and_hits_do_not_skip_mainless_entry(ctx: ServiceContext) -> None:
    # 有主文件：照旧判已在库
    res = aw.wanted_from_dois(ctx, [DOI])
    assert not res.added and res.skipped[0].reason == "in_library"
    _drop_main(ctx)
    res = aw.wanted_from_dois(ctx, [DOI])
    [w] = res.added
    assert w.citekey == CK and not res.skipped

    ctx.state.wanted_update(w.id, status="dismissed")
    run = ctx.state.discovery_run_create("虚构", "backfill", "2022-01-01", None, {})
    ctx.state.discovery_hits_put(run.id, [_hit(DOI, TITLE).model_copy(update={"run_id": run.id})])
    res = aw.wanted_from_hits(ctx, run.id, [f"doi:{DOI}"])
    [w2] = res.added
    assert w2.id == w.id and w2.status == "wanted" and w2.citekey == CK  # 复原并预填
    assert ctx.state.discovery_hits_list(run.id)[0].status == "wanted"
    # 已在清单：跳过，不重复加
    res = aw.wanted_from_hits(ctx, run.id, [f"doi:{DOI}"])
    assert not res.added and res.skipped[0].reason == "wanted"


def test_hit_by_title_only_on_mainless_entry_still_in_library(ctx: ServiceContext) -> None:
    """只是标题相似（DOI 不同）的命中不算"找 PDF"，保持已在库。"""
    _drop_main(ctx)
    run = ctx.state.discovery_run_create("虚构", "backfill", "2022-01-01", None, {})
    ctx.state.discovery_hits_put(
        run.id, [_hit("10.7777/different", TITLE).model_copy(update={"run_id": run.id})]
    )
    res = aw.wanted_from_hits(ctx, run.id, ["doi:10.7777/different"])
    assert not res.added and res.skipped[0].reason == "in_library"


def test_reconcile_does_not_treat_mainless_doi_as_ingested(ctx: ServiceContext) -> None:
    _drop_main(ctx)
    w = ctx.state.wanted_add(doi=DOI, title=TITLE, status="downloaded")
    ctx.state.wanted_update(w.id, inbox_path="inbox/gone.pdf")
    res = aw.reconcile_wanted(ctx)
    assert w.id not in res.ingested
    assert ctx.state.wanted_get(w.id).status != "ingested"  # type: ignore[union-attr]


def test_reconcile_ledger_attached_equals_ingested(ctx: ServiceContext) -> None:
    _drop_main(ctx)
    w = ctx.state.wanted_add(doi=DOI, title=TITLE, status="downloaded")
    ctx.state.wanted_update(w.id, sha256="b" * 64)
    ctx.state.ledger_put("b" * 64, "x.pdf", "attached", CK)
    res = aw.reconcile_wanted(ctx)
    assert res.ingested == [w.id]
    got = ctx.state.wanted_get(w.id)
    assert got is not None and got.status == "ingested" and got.citekey == CK


def test_reconcile_doi_fallback_needs_main_file(ctx: ServiceContext) -> None:
    other = ctx.state.wanted_add(doi=DOI, title=TITLE, status="failed")
    res = aw.reconcile_wanted(ctx)  # 条目有主文件
    assert res.ingested == [other.id]


# ---- 7.2 体检 ----


def test_doctor_metadata_only_codes(ctx: ServiceContext, tmp_path: Path) -> None:
    base = {i.code: i for i in doctor.check(ctx).issues}
    assert base["missing_main_file"].citekeys == [
        "2021-Science-Layered-Oxide-Transport",
        "unknown-unknown-Sparse-Record",
    ]
    assert "metadata_only" not in base and "abstract_note_with_pdf" not in base

    _edit_note(ctx, "unknown-unknown-Sparse-Record", note_basis="metadata")  # 没有主文件
    _edit_note(ctx, CK, note_basis="abstract")  # 有主文件
    codes = {i.code: i for i in doctor.check(ctx).issues}
    assert codes["missing_main_file"].citekeys == ["2021-Science-Layered-Oxide-Transport"]
    assert codes["metadata_only"].severity == "info"
    assert codes["metadata_only"].citekeys == ["unknown-unknown-Sparse-Record"]
    assert codes["abstract_note_with_pdf"].severity == "info"
    assert codes["abstract_note_with_pdf"].citekeys == [CK]


def test_overview_counts_metadata_only(ctx: ServiceContext) -> None:
    assert overview.overview(ctx).metadata_only == 0
    _edit_note(ctx, "unknown-unknown-Sparse-Record", note_basis="metadata")
    _edit_note(ctx, CK, note_basis="abstract")  # 有 PDF，不算
    assert overview.overview(ctx).metadata_only == 1


# ---- 7.3 导出、性能数据、去标记 ----


def test_readable_banner_and_folder_export_counts(ctx: ServiceContext, tmp_path: Path) -> None:
    ck = "unknown-unknown-Sparse-Record"
    _edit_note(ctx, ck, note_basis="metadata")
    _edit_note(ctx, CK, note_basis="abstract")
    [p1] = exports.export_readable(ctx, PaperSelection(citekeys=[CK]))
    text = p1.read_text(encoding="utf-8")
    head, _, body = text.partition("\n---\n\n")
    assert body.startswith("> 仅据摘要，未读全文\n")
    [p2] = exports.export_readable(ctx, PaperSelection(citekeys=[ck]))
    assert "\n> 只有题录，还没有笔记\n" in p2.read_text(encoding="utf-8")
    _edit_note(ctx, CK, note_basis=None)
    [p3] = exports.export_readable(ctx, PaperSelection(citekeys=[CK]))
    assert "> 仅据摘要" not in p3.read_text(encoding="utf-8")

    plan = exports.plan_export_folder(
        ctx,
        PaperSelection(citekeys=[CK, ck, "2021-Science-Layered-Oxide-Transport"]),
        tmp_path / "out",
    )
    assert plan.no_pdf == 2
    # 题录条目不报"缺少主文件"，没标记的缺文件仍报；汇总一条"N 篇没有 PDF"
    assert any("2021-Science-Layered-Oxide-Transport：缺少主文件" in w for w in plan.warnings)
    assert not any(f"{ck}：缺少主文件" in w for w in plan.warnings)
    assert "2 篇没有 PDF" in plan.warnings
    readable = [i for i in plan.items if i.kind == "readable"]
    assert len(readable) == 3  # 笔记照常出


def test_performance_skips_metadata_only_without_text(ctx: ServiceContext) -> None:
    ck = "unknown-unknown-Sparse-Record"
    _edit_note(ctx, ck, note_basis="metadata")
    plan = performance.plan_performance(
        ctx, performance.PerfParams(selection=PaperSelection(citekeys=[ck]))
    )
    [skip] = plan.skipped
    assert skip.citekey == ck and skip.reason == "no_text" and skip.detail == "只有题录"
    assert not plan.targets


def test_clear_note_basis(ctx: ServiceContext) -> None:
    plan = paper_edit.plan_clear_note_basis(ctx, CK)
    assert not plan.changed and plan.note_basis_before is None
    before = _note_bytes(ctx)
    assert not paper_edit.clear_note_basis(ctx, CK).changed
    assert _note_bytes(ctx) == before  # 本来就没有：不写盘

    _edit_note(ctx, note_basis="abstract")
    assert b"note_basis" in _note_bytes(ctx)
    plan = paper_edit.plan_clear_note_basis(ctx, CK)
    assert plan.changed and plan.note_basis_before == "abstract"
    assert b"note_basis" in _note_bytes(ctx)  # 预览不写盘
    assert paper_edit.apply_clear_note_basis(ctx, CK).changed
    assert b"note_basis" not in _note_bytes(ctx)
    assert ctx.index.get(CK).note_basis is None  # type: ignore[union-attr]
    with pytest.raises(PaperNestError) as ei:
        paper_edit.plan_clear_note_basis(ctx, "2099-No-Such")
    assert ei.value.code == ErrorCode.CITEKEY_NOT_FOUND
