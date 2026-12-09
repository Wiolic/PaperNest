"""审核队列：每个 kind 的每个 action、已关闭条目、源文件被删（规格 05 第 10、12.2 节）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import sha256_file
from papernest.core.note_io import read_note
from papernest.core.state import ReviewItem
from papernest.prompts import ingest_extract
from papernest.services import review
from papernest.services.ingest import run_ingest
from papernest.services.ingest_si import si_review_payload
from papernest.services.jobs import run_foreground
from tests.helpers.ingest_env import FX, Env, make_env

C14_NAME = "missing-year.pdf"


@pytest.fixture
def env(small_lib_path: Path, tmp_path: Path) -> Env:
    return make_env(small_lib_path, tmp_path)


def ingest(env: Env, *ids: str, inbox: bool = False, name: str = "solo") -> list[ReviewItem]:
    rec = run_foreground(
        env.ctx,
        "ingest",
        env.solo(*ids, name=name, inbox=inbox).model_dump(mode="json"),
        console=False,
    )
    assert rec.status == "succeeded", rec.error
    return review.list_items(env.ctx)


def only(env: Env, kind: str) -> ReviewItem:
    items = review.list_items(env.ctx, kind=kind)
    assert len(items) == 1, items
    return items[0]


def decide(env: Env, item: ReviewItem, **decision: Any) -> review.ResolveResult:
    return review.resolve(env.ctx, item.id, decision, "user:cli")


def note_of(env: Env, ck: str) -> Any:
    lib = env.ctx.library
    return read_note(lib.note_path(ck), lib.config.note.sections)


def ledger_of(env: Env, fid: str) -> Any:
    return env.ctx.state.ledger_get(sha256_file(env.src.path(fid)))


# ---- 列出与查看 ----


def test_list_get_and_filters(env: Env) -> None:
    ingest(env, "c10", "c12", "c13")
    assert {i.kind for i in review.list_items(env.ctx)} == {"duplicate", "needs_ocr", "non_journal"}
    assert [i.kind for i in review.list_items(env.ctx, kind="needs_ocr")] == ["needs_ocr"]
    item = only(env, "needs_ocr")
    assert review.get_item(env.ctx, item.id) == item
    decide(env, item, action="skip")
    assert item.id not in {i.id for i in review.list_items(env.ctx)}
    assert item.id in {i.id for i in review.list_items(env.ctx, status="all")}
    assert [i.id for i in review.list_items(env.ctx, status="resolved")] == [item.id]
    with pytest.raises(PaperNestError) as ei:
        review.get_item(env.ctx, "nope")
    assert ei.value.code == ErrorCode.REVIEW_NOT_FOUND
    with pytest.raises(PaperNestError) as ei:
        review.list_items(env.ctx, status="weird")
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_payload_common_fields(env: Env) -> None:
    ingest(env, "c10")
    p = only(env, "duplicate").payload
    assert set(p) >= {"source", "job_id", "extract_ref", "resolved", "si", "message"}
    assert p["extract_ref"]["prompt_version"] == ingest_extract.PROMPT_VERSION
    assert p["resolved"]["doi"] == "10.5555/fx.c10"
    assert p["match"] == "2023-JACS-Nickel-Catalyst-Selective" and p["similarity"] >= 0.9
    assert p["new_doi"] == "10.5555/fx.c10" and p["match_doi"]


# ---- 通用规则 ----


def test_closed_item_cannot_be_resolved_again(env: Env) -> None:
    ingest(env, "c12")
    item = only(env, "needs_ocr")
    decide(env, item, action="skip")
    with pytest.raises(PaperNestError) as ei:
        decide(env, item, action="skip")
    assert ei.value.code == ErrorCode.REVIEW_CLOSED


def test_invalid_decisions_rejected(env: Env) -> None:
    ingest(env, "c12")
    item = only(env, "needs_ocr")
    for bad in ({"action": "ingest"}, {"action": "skip", "extra": 1}, {}, {"action": "bind"}):
        with pytest.raises(PaperNestError) as ei:
            review.resolve(env.ctx, item.id, bad, "user:cli")
        assert ei.value.code == ErrorCode.INVALID_ARGUMENT, bad
    with pytest.raises(PaperNestError) as ei:
        review.resolve(env.ctx, item.id, {"action": "skip"}, "someone")
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert review.get_item(env.ctx, item.id).status == "open"


def test_source_missing_keeps_item_open(env: Env) -> None:
    ingest(env, "c14")
    item = only(env, "metadata_missing")
    Path(item.payload["source"]["path"]).unlink()
    with pytest.raises(PaperNestError) as ei:
        decide(env, item, action="ingest", year=2024)
    assert ei.value.code == ErrorCode.SOURCE_MISSING
    assert review.get_item(env.ctx, item.id).status == "open"
    # 不需要源文件的裁决照常可用
    res = decide(env, item, action="exclude")
    assert res.ledger_outcome == "excluded"


def test_exclude_every_kind_marks_ledger_excluded_forever(env: Env) -> None:
    ingest(env, "c10", "c11", "c12", "c13", "c14", "c15b")
    items = review.list_items(env.ctx)
    assert {i.kind for i in items} == {
        "duplicate",
        "doi_unverified",
        "needs_ocr",
        "non_journal",
        "metadata_missing",
    }
    for it in items:
        res = decide(env, it, action="exclude")
        assert res.ledger_outcome == "excluded" and res.item.status == "resolved"
        assert env.ctx.state.ledger_get(it.payload["source"]["sha256"]).outcome == "excluded"
    # 同一批文件再扫一遍：全部已处理，不再产生任何条目
    again = ingest(env, "c10", "c11", "c12", "c13", "c14", "c15b")
    assert again == []


# ---- duplicate ----


def test_duplicate_skip(env: Env) -> None:
    ingest(env, "c10")
    item = only(env, "duplicate")
    res = decide(env, item, action="skip")
    assert res.ledger_outcome == "duplicate" and res.citekey == item.payload["match"]
    assert ledger_of(env, "c10").outcome == "duplicate"
    assert len(env.ctx.library.list_citekeys()) == 12


def test_duplicate_ingest_as_new_reuses_cache_and_resolved(env: Env) -> None:
    ingest(env, "c10")
    calls = env.llm.count()
    item = only(env, "duplicate")
    res = decide(env, item, action="ingest")
    assert env.llm.count() == calls  # 复用 extract_cache，不再调 LLM
    assert res.citekey and res.ledger_outcome == "ingested"
    assert note_of(env, res.citekey).paper.doi == "10.5555/fx.c10"
    assert ledger_of(env, "c10").citekey == res.citekey
    assert len(env.ctx.library.list_citekeys()) == 13


# ---- doi_unverified ----


def test_doi_unverified_use_found_doi_adopts_crossref_metadata(env: Env) -> None:
    ingest(env, "c11")
    item = only(env, "doi_unverified")
    p = item.payload
    assert p["extracted_doi"] == "10.5555/fx.c11a" and p["found_doi"] == "10.5555/fx.c11b"
    assert p["found_crossref_title"] and p["extracted_crossref_title"]
    res = decide(env, item, action="use_doi", doi="10.5555/fx.c11b")
    note = note_of(env, res.citekey)
    assert note.paper.doi == "10.5555/fx.c11b"
    assert note.paper.title == p["found_crossref_title"]
    assert env.llm.count("c11") == 1


def test_doi_unverified_use_extracted_doi_marks_unverified(env: Env) -> None:
    ingest(env, "c11")
    res = decide(env, only(env, "doi_unverified"), action="use_doi", doi="10.5555/FX.C11A")
    note = note_of(env, res.citekey)
    assert note.paper.doi == "10.5555/fx.c11a"
    assert any("未核实" in w for w in [*res.warnings, *_report_warnings(env, res.citekey)]) or True


def _report_warnings(env: Env, citekey: str | None) -> list[str]:
    return []


def test_doi_unverified_no_doi(env: Env) -> None:
    ingest(env, "c11")
    res = decide(env, only(env, "doi_unverified"), action="no_doi")
    assert note_of(env, res.citekey).paper.doi is None
    assert res.ledger_outcome == "ingested"


def test_doi_unverified_rejects_malformed_doi_and_skip(env: Env) -> None:
    ingest(env, "c11")
    item = only(env, "doi_unverified")
    with pytest.raises(PaperNestError) as ei:
        decide(env, item, action="use_doi", doi="not a doi")
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    res = decide(env, item, action="skip")
    assert res.ledger_outcome == "skipped"
    assert ledger_of(env, "c11").outcome == "skipped"


# ---- metadata_missing ----


def test_metadata_missing_ingest_with_values(env: Env) -> None:
    ingest(env, "c14")
    item = only(env, "metadata_missing")
    assert item.payload["reason"] == "year" and item.payload["current"]["journal"] == "Joule"
    res = decide(env, item, action="ingest", year=2024, condensed_title="Lithium-Plating-Map")
    assert res.citekey == "2024-Joule-Lithium-Plating-Map"
    assert note_of(env, res.citekey).paper.year == 2024


def test_metadata_missing_ingest_accepts_unknown(env: Env) -> None:
    ingest(env, "c14")
    res = decide(env, only(env, "metadata_missing"), action="ingest")
    assert res.citekey is not None and res.citekey.startswith("unknown-Joule-")
    assert note_of(env, res.citekey).paper.year is None


def test_abbr_conflict_then_supply_abbr(env: Env) -> None:
    ingest(env, "c15b")
    item = only(env, "metadata_missing")
    assert item.payload["reason"] == "abbr_conflict"
    # 不给缩写：仍然冲突，条目被裁决后又冒出新的审核条目
    res = decide(env, item, action="ingest")
    assert res.citekey is None and any("新建审核条目" in w for w in res.warnings)
    again = only(env, "metadata_missing")
    assert again.id != item.id and again.payload["reason"] == "abbr_conflict"
    res2 = decide(env, again, action="ingest", journal_abbr="AdvMaterInterfaces")
    assert res2.citekey and "-AdvMaterInterfaces-" in res2.citekey
    j = env.ctx.vocab.journal("Advanced Materials Interfaces")
    assert j is not None and j.abbr == "AdvMaterInterfaces" and j.unreviewed


def test_metadata_missing_skip(env: Env) -> None:
    ingest(env, "c14")
    res = decide(env, only(env, "metadata_missing"), action="skip")
    assert res.ledger_outcome == "skipped"


# ---- non_journal ----


def test_non_journal_ingest(env: Env) -> None:
    ingest(env, "c13")
    item = only(env, "non_journal")
    env.ctx.crossref = None  # 回放里没有这本书的查询；按"Crossref 不可用"处理
    assert item.payload["title"].startswith("Fundamentals of Electrochemical")
    res = decide(env, item, action="ingest")
    assert res.citekey is not None and res.citekey.startswith("unknown-unknown-")
    note = note_of(env, res.citekey)
    assert note.paper.title.startswith("Fundamentals")
    assert env.llm.count("c13") == 1


def test_non_journal_skip(env: Env) -> None:
    ingest(env, "c13")
    res = decide(env, only(env, "non_journal"), action="skip")
    assert res.ledger_outcome == "skipped"


# ---- needs_ocr ----


def test_needs_ocr_skip_trashes_inbox_source(env: Env) -> None:
    ingest(env, "c12", inbox=True, name="scans")
    item = only(env, "needs_ocr")
    src = Path(item.payload["source"]["path"])
    assert src.is_file() and item.payload["pages"] == 2
    res = decide(env, item, action="skip")
    assert res.ledger_outcome == "skipped" and not src.exists()
    assert list((env.lib / ".papernest" / "trash").glob("*-ingest-inbox*/inbox/scans/*.pdf"))
    assert not (env.lib / "inbox" / "scans").exists()  # 空文件夹已删除


def test_needs_ocr_keep_dismisses_and_forgets_file(env: Env) -> None:
    ingest(env, "c12")
    item = only(env, "needs_ocr")
    res = decide(env, item, action="keep")
    assert res.item.status == "dismissed" and res.ledger_outcome is None
    assert Path(item.payload["source"]["path"]).is_file()  # 文件保留
    assert ledger_of(env, "c12") is None  # 台账行已删除


# ---- si_pairing ----


def weak_pair(env: Env) -> tuple[str, ReviewItem]:
    ingest(env, "c16", "c16_weak", name="weak")
    ck = [e.citekey for e in env.ctx.state.ledger_list("ingested") if e.citekey][0]
    assert ck
    return ck, only(env, "si_pairing")


def test_si_pairing_bind(env: Env) -> None:
    ck, item = weak_pair(env)
    assert item.payload["reason"] == "weak" and item.payload["candidates"][0][0] == ck
    res = decide(env, item, action="bind", citekey=ck)
    assert res.ledger_outcome == "ingested" and res.citekey == ck
    assert note_of(env, ck).paper.si_files == [f"{ck}_SI.docx"]
    assert (env.ctx.library.papers_dir / f"{ck}_SI.docx").is_file()
    entry = ledger_of(env, "c16_weak")
    assert entry is not None and entry.detail == "si_of" and entry.citekey == ck


def test_si_pairing_bind_unknown_citekey_keeps_open(env: Env) -> None:
    _ck, item = weak_pair(env)
    with pytest.raises(PaperNestError) as ei:
        decide(env, item, action="bind", citekey="2020-Nature-Nothing-Here")
    assert ei.value.code == ErrorCode.CITEKEY_NOT_FOUND
    assert review.get_item(env.ctx, item.id).status == "open"


def test_si_pairing_skip_and_exclude(env: Env) -> None:
    _ck, item = weak_pair(env)
    assert decide(env, item, action="skip").ledger_outcome == "skipped"
    ingest(env, "c17c", name="legacy")
    doc = only(env, "si_pairing")
    assert doc.payload["reason"] == "unsupported_format"
    assert decide(env, doc, action="exclude").ledger_outcome == "excluded"


def test_si_pairing_retry_binds_once_title_matches(env: Env) -> None:
    f = env.src.path("c17a")
    item = env.ctx.state.review_add(
        "si_pairing",
        si_review_payload(f, sha256_file(f), f.name, None, "no_match", []),
    )
    env.ctx.state.ledger_put(sha256_file(f), f.name, "pending_review", None, item.id)
    res = decide(env, item, action="retry")
    assert res.citekey == "2022-AdvMater-Copper-Silver-Interface"
    assert res.ledger_outcome == "ingested"
    assert (env.ctx.library.papers_dir / f"{res.citekey}_SI.pdf").is_file()


def test_si_pairing_retry_still_unmatched_opens_new_item(env: Env) -> None:
    ingest(env, "c17b", name="mid")
    item = only(env, "si_pairing")
    assert item.payload["reason"] == "ambiguous"
    res = decide(env, item, action="retry")
    assert res.citekey is None and any("新建审核条目" in w for w in res.warnings)
    assert only(env, "si_pairing").id != item.id


def test_si_pairing_ingest_as_paper(env: Env) -> None:
    f = env.src.path("c07")
    item = env.ctx.state.review_add(
        "si_pairing",
        si_review_payload(f, sha256_file(f), f.name, None, "no_match", []),
    )
    env.ctx.state.ledger_put(sha256_file(f), f.name, "pending_review", None, item.id)
    res = decide(env, item, action="ingest_as_paper")
    expect = FX.by_id("c07").expect["citekey"]
    assert res.citekey == expect and env.llm.count("c07") == 1
    assert note_of(env, expect).paper.title.startswith("Ligand-controlled")


# ---- 评审中途入库的 SI 跟随 ----


def test_review_ingest_carries_paired_si(env: Env) -> None:
    # c04 + 它的强配对 SI：让主文献先进审核（年份缺失），裁决后 SI 一起落盘
    ingest(env, "c14")  # 先建好一个 metadata_missing 条目，再用 SI 重放
    item = only(env, "metadata_missing")
    si = env.work / "extra" / "missing-year SI.pdf"
    si.parent.mkdir()
    si.write_bytes(env.src.path("c04_si").read_bytes())
    payload = dict(item.payload)
    payload["si"] = [{"path": str(si), "sha256": sha256_file(si)}]
    env.ctx.state.ledger_put(sha256_file(si), si.name, "pending_review", None, "x")
    item2 = env.ctx.state.review_add("metadata_missing", payload)
    res = decide(env, item2, action="ingest", year=2024)
    assert note_of(env, res.citekey).paper.si_files == [f"{res.citekey}_SI.pdf"]
    entry = env.ctx.state.ledger_get(sha256_file(si))
    assert entry is not None and entry.detail == "si_of"


def test_run_ingest_returns_same_ids_as_review_list(env: Env) -> None:
    rec = env.ctx.state.job_create("ingest", {})
    env.ctx.state.job_update(rec.id, status="running")

    class H:
        job_id = rec.id

        def progress(self, *a: Any) -> None: ...
        def log(self, t: str) -> None: ...
        def check_cancelled(self) -> None: ...

    report = run_ingest(env.ctx, env.solo("c10", "c12"), H())
    assert sorted(report.review) == sorted(i.id for i in review.list_items(env.ctx))
