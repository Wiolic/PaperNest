"""待下载清单（规格 08 第 5 节；第 10.2 节"清单"）与 add_to_inbox 子目录、入库尾部回写挂钩。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import DiscoveryHit
from papernest.prompts import ingest_extract
from papernest.services import acquire as svc
from papernest.services import ingest as ingest_mod
from papernest.services.context import ServiceContext
from papernest.services.ingest import add_to_inbox
from papernest.services.jobs import NullJob
from tests.helpers.acquire_env import FakeCrossref, add_wanted, crossref_work, make_ctx


@pytest.fixture
def ctx(small_lib_path: Path) -> ServiceContext:
    return make_ctx(small_lib_path)


def mk_run(ctx: ServiceContext, *hits: DiscoveryHit) -> str:
    run = ctx.state.discovery_run_create("虚构催化剂", "backfill", "2022-01-01", None, {})
    ctx.state.discovery_hits_put(run.id, [h.model_copy(update={"run_id": run.id}) for h in hits])
    return run.id


def hit(doi: str | None, title: str, key: str | None = None, **kw) -> DiscoveryHit:  # type: ignore[no-untyped-def]
    return DiscoveryHit(
        run_id="", key=key or f"doi:{doi}", doi=doi, title=title, journal="Nature", year=2025,
        category="Ir", authors=["Ann Author"], oa_url="https://oa.example.org/x.pdf", **kw
    )  # fmt: skip


def _cache(ctx: ServiceContext, sha: str, doi: str | None, title: str) -> None:
    ctx.state.extract_cache_put(
        sha,
        ingest_extract.PROMPT_VERSION,
        ctx.library.config.llm.model_summarize,
        {"doi": doi, "title": title},
    )


# ---- 勾选 ----


def test_hits_new_added_and_linked(ctx: ServiceContext) -> None:
    rid = mk_run(ctx, hit("10.5555/n.1", "Brand new iridium paper"))
    res = svc.wanted_from_hits(ctx, rid, ["doi:10.5555/n.1"])
    assert len(res.added) == 1 and not res.skipped
    w = res.added[0]
    assert w.id.startswith("w-") and w.status == "wanted" and w.source_run == rid
    assert w.source_field == "虚构催化剂" and w.category == "Ir" and w.oa_url
    h = ctx.state.discovery_hits_list(rid)[0]
    assert h.status == "wanted" and h.wanted_id == w.id
    # 再勾一次：已在清单，跳过而不报错
    again = svc.wanted_from_hits(ctx, rid, ["doi:10.5555/n.1"])
    assert not again.added and again.skipped[0].reason == "wanted"


def test_hits_skip_library_inbox_and_unknown_key_raises(ctx: ServiceContext) -> None:
    add_wanted(ctx, "10.5555/dl.1", "Downloaded paper", status="downloaded")
    rid = mk_run(
        ctx, hit("10.1000/fix.0009", "In library paper"), hit("10.5555/dl.1", "Downloaded paper")
    )
    res = svc.wanted_from_hits(ctx, rid, ["doi:10.1000/fix.0009", "doi:10.5555/dl.1"])
    assert [s.reason for s in res.skipped] == ["in_library", "in_inbox"] and not res.added
    with pytest.raises(PaperNestError) as ei:
        svc.wanted_from_hits(ctx, rid, ["doi:nope"])
    assert ei.value.code == ErrorCode.NOT_FOUND
    with pytest.raises(PaperNestError) as ei:
        svc.wanted_from_hits(ctx, "r-missing", ["x"])
    assert ei.value.code == ErrorCode.NOT_FOUND


def test_hits_excluded_warns_and_dismissed_is_reset(ctx: ServiceContext) -> None:
    ctx.state.ledger_put("a" * 64, "e.pdf", "excluded")
    _cache(ctx, "a" * 64, "10.5555/ex.1", "Excluded before")
    d = add_wanted(ctx, "10.5555/dm.1", "Dismissed before", status="dismissed")
    rid = mk_run(
        ctx, hit("10.5555/ex.1", "Excluded before"), hit("10.5555/dm.1", "Dismissed before")
    )
    res = svc.wanted_from_hits(ctx, rid, ["doi:10.5555/ex.1", "doi:10.5555/dm.1"])
    assert len(res.added) == 2 and len(res.warnings) == 1
    assert ctx.state.wanted_get(d.id).status == "wanted"  # type: ignore[union-attr]
    assert res.added[1].id == d.id


# ---- 贴 DOI ----


def test_dois_normalized_invalid_and_deduped(ctx: ServiceContext) -> None:
    ctx.crossref = FakeCrossref({"10.5555/p.1": crossref_work("10.5555/p.1", "Pasted paper one")})
    res = svc.wanted_from_dois(
        ctx,
        [
            "https://doi.org/10.5555/P.1.  doi:10.5555/p.1",
            "10.5555%2Fp.2),",
            "not-a-doi",
        ],
        field="F",
    )
    assert [w.doi for w in res.added] == ["10.5555/p.1", "10.5555/p.2"]
    assert res.invalid == ["not-a-doi"]
    first, second = res.added
    assert first.title == "Pasted paper one" and first.journal == "Nature" and first.year == 2025
    assert first.source_field == "F" and first.detail is None
    # Crossref 查不到：仍加入，标题留 DOI 本身，detail 记未核实
    assert second.title == "10.5555/p.2" and "未核实" in (second.detail or "")


def test_dois_crossref_failure_still_added_and_offline(ctx: ServiceContext) -> None:
    ctx.crossref = FakeCrossref(fail=True)
    res = svc.wanted_from_dois(ctx, ["10.5555/f.1"])
    assert res.added[0].title == "10.5555/f.1" and "未核实" in (res.added[0].detail or "")
    ctx.crossref = None
    res = svc.wanted_from_dois(ctx, ["10.5555/f.2"])
    assert "未核实" in (res.added[0].detail or "")


def test_dois_dedupe_against_library_wanted_and_dismissed(ctx: ServiceContext) -> None:
    add_wanted(ctx, "10.5555/w.1", "Already wanted")
    d = add_wanted(ctx, "10.5555/w.2", "Was dismissed", status="dismissed")
    res = svc.wanted_from_dois(ctx, ["10.1000/fix.0009", "10.5555/w.1", "10.5555/w.2"])
    assert [s.reason for s in res.skipped] == ["in_library", "wanted"]
    assert [w.id for w in res.added] == [d.id] and res.added[0].status == "wanted"


# ---- dismiss / reset ----


def test_dismiss_reset_and_hit_sync(ctx: ServiceContext) -> None:
    rid = mk_run(ctx, hit("10.5555/s.1", "Sync paper"))
    w = svc.wanted_from_hits(ctx, rid, ["doi:10.5555/s.1"]).added[0]
    out = svc.dismiss(ctx, [w.id], "没兴趣")
    assert out[0].status == "dismissed" and out[0].detail == "没兴趣"
    assert ctx.state.discovery_hits_list(rid)[0].status == "dismissed"
    assert svc.reset(ctx, [w.id])[0].status == "wanted"
    assert ctx.state.discovery_hits_list(rid)[0].status == "wanted"
    ctx.state.wanted_update(w.id, status="failed", failure_reason="no_access")
    back = svc.reset(ctx, [w.id])[0]
    assert back.status == "wanted" and back.failure_reason is None


def test_dismiss_and_reset_errors(ctx: ServiceContext) -> None:
    w = add_wanted(ctx, "10.5555/e.1")
    ctx.state.wanted_update(w.id, status="ingested")
    for fn in (svc.dismiss, svc.reset):
        with pytest.raises(PaperNestError) as ei:
            fn(ctx, [w.id])
        assert ei.value.code == ErrorCode.INVALID_ARGUMENT
        with pytest.raises(PaperNestError) as ei:
            fn(ctx, ["w-none"])
        assert ei.value.code == ErrorCode.NOT_FOUND


def test_dismiss_hits_directly_and_future_runs_see_it(ctx: ServiceContext) -> None:
    rid = mk_run(ctx, hit("10.5555/dh.1", "Directly dismissed"), hit("10.1000/fix.0009", "Lib"))
    out = svc.dismiss_hits(ctx, rid, ["doi:10.5555/dh.1", "doi:10.1000/fix.0009"], "不要")
    assert len(out) == 1 and out[0].status == "dismissed"
    hs = {h.key: h for h in ctx.state.discovery_hits_list(rid)}
    assert (
        hs["doi:10.5555/dh.1"].status == "dismissed"
        and hs["doi:10.5555/dh.1"].wanted_id == out[0].id
    )
    # 已 dismissed 的再勾选 = reset
    res = svc.wanted_from_hits(ctx, rid, ["doi:10.5555/dh.1"])
    assert res.added[0].id == out[0].id and res.added[0].status == "wanted"


# ---- reconcile ----


def _downloaded(ctx: ServiceContext, doi: str | None, name: str, data: bytes = b"x"):  # type: ignore[no-untyped-def]
    p = ctx.library.root / "inbox" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    w = add_wanted(ctx, doi)
    return ctx.state.wanted_update(
        w.id,
        status="downloaded",
        inbox_path=f"inbox/{name}",
        sha256=hashlib.sha256(data).hexdigest(),
    )


def test_reconcile_ledger_ingested_duplicate_excluded(ctx: ServiceContext) -> None:
    a = _downloaded(ctx, "10.5555/r.1", "a.pdf", b"a")
    b = _downloaded(ctx, "10.5555/r.2", "b.pdf", b"b")
    c = _downloaded(ctx, "10.5555/r.3", "c.pdf", b"c")
    ctx.state.ledger_put(a.sha256 or "", "a.pdf", "ingested", "2025-X-A")
    ctx.state.ledger_put(b.sha256 or "", "b.pdf", "duplicate", "2024-Y-B")
    ctx.state.ledger_put(c.sha256 or "", "c.pdf", "excluded")
    res = svc.reconcile_wanted(ctx)
    assert set(res.ingested) == {a.id, b.id} and res.dismissed == [c.id]
    ga, gb, gc = (ctx.state.wanted_get(x.id) for x in (a, b, c))
    assert ga and ga.status == "ingested" and ga.citekey == "2025-X-A"
    assert (
        gb and gb.status == "ingested" and gb.citekey == "2024-Y-B" and "重复" in (gb.detail or "")
    )
    assert gc and gc.status == "dismissed"


def test_reconcile_by_doi_in_index_covers_manual_download(ctx: ServiceContext) -> None:
    w = add_wanted(ctx, "10.1000/fix.0009")
    ctx.state.wanted_update(w.id, status="failed", failure_reason="no_route")
    res = svc.reconcile_wanted(ctx)
    got = ctx.state.wanted_get(w.id)
    assert res.ingested == [w.id] and got and got.status == "ingested" and got.citekey
    assert got.failure_reason is None


def test_reconcile_missing_file(ctx: ServiceContext) -> None:
    w = _downloaded(ctx, "10.5555/m.1", "gone.pdf")
    (ctx.library.root / "inbox" / "gone.pdf").unlink()
    assert svc.reconcile_wanted(ctx).failed == [w.id]
    got = ctx.state.wanted_get(w.id)
    assert got and got.status == "failed" and got.failure_reason == "missing_file"
    # 文件还在、台账没记录：不动
    ok = _downloaded(ctx, "10.5555/m.2", "here.pdf")
    svc.reconcile_wanted(ctx)
    assert ctx.state.wanted_get(ok.id).status == "downloaded"  # type: ignore[union-attr]


def test_list_wanted_reconciles_first(ctx: ServiceContext) -> None:
    w = _downloaded(ctx, "10.5555/l.1", "l.pdf")
    ctx.state.ledger_put(w.sha256 or "", "l.pdf", "ingested", "2025-X-L")
    rows = svc.list_wanted(ctx, ["ingested"])
    assert [r.id for r in rows] == [w.id]


def test_ingest_tail_reconcile_failure_is_only_logged(
    ctx: ServiceContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def boom(c: ServiceContext) -> None:
        calls.append(1)
        raise RuntimeError("坏了")

    monkeypatch.setattr(svc, "reconcile_wanted", boom)
    ingest_mod._reconcile_wanted_quietly(ctx, NullJob())  # 不抛
    assert calls


# ---- add_to_inbox subdir ----


def test_add_to_inbox_subdir_and_dedupe_scans_whole_inbox(ctx: ServiceContext) -> None:
    p1 = add_to_inbox(ctx, "a.pdf", b"one", subdir="acquired-20261205")
    assert (
        p1.parent == ctx.library.root / "inbox" / "acquired-20261205" and p1.read_bytes() == b"one"
    )
    # 相同内容（不论放在哪）不重复写
    assert add_to_inbox(ctx, "other.pdf", b"one") == p1
    root = add_to_inbox(ctx, "r.pdf", b"two")
    assert add_to_inbox(ctx, "r2.pdf", b"two", subdir="sub") == root
    # 同名不同内容加 (2)
    p3 = add_to_inbox(ctx, "a.pdf", b"three", subdir="acquired-20261205")
    assert p3.name == "a (2).pdf"


@pytest.mark.parametrize("bad", ["..", "../x", "a/../b", "/abs", "C:\\x", "\\\\srv\\x", "", "a:b"])
def test_add_to_inbox_rejects_bad_subdir(ctx: ServiceContext, bad: str) -> None:
    with pytest.raises(PaperNestError) as ei:
        add_to_inbox(ctx, "a.pdf", b"x", subdir=bad)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
