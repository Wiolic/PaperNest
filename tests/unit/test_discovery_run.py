"""查新服务：时间窗、运行、水位（规格 08 第 4.2、4.3 节；第 10.2 节"时间窗""运行"）。"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import DiscoveryRun
from papernest.services import discovery as svc
from papernest.services.discovery import DiscoverParams, DiscoverResult
from papernest.services.jobs import NullJob, resume_params, run_foreground
from tests.helpers.discovery_env import (
    FIELD,
    Q1,
    Q2,
    TODAY,
    FakeOpenAlex,
    default_works,
    open_ctx,
    set_discovery_toml,
    work,
)


def go(ctx, **kw):  # type: ignore[no-untyped-def]
    """前台跑一次任务，返回 (任务记录, 结果或 None)。"""
    rec = run_foreground(
        ctx, "discover", DiscoverParams(field=FIELD, **kw).model_dump(mode="json"), console=False
    )
    return rec, (DiscoverResult.model_validate(rec.result) if rec.result else None)


@pytest.fixture
def lib(small_lib_path: Path) -> Path:
    return small_lib_path


# ---- 时间窗 ----


def test_backfill_start_without_watermark(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = open_ctx(lib, FakeOpenAlex(default_works()), monkeypatch=monkeypatch)
    plan = svc.plan_discover(ctx, DiscoverParams(field=FIELD))
    assert plan.mode == "backfill"
    assert plan.from_date == date(2022, 1, 1)  # 5 年含当年
    assert plan.to_date is None and plan.advances_watermark


def test_incremental_subtracts_overlap_days(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = open_ctx(lib, FakeOpenAlex(default_works()), monkeypatch=monkeypatch)
    ctx.state.watermark_put(FIELD, "2026-11-01", "x")
    plan = svc.plan_discover(ctx, DiscoverParams(field=FIELD))
    assert plan.mode == "incremental"
    assert plan.from_date == date(2026, 9, 2)  # 2026-11-01 减 60 天


def test_overlap_days_is_configurable(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    set_discovery_toml(lib, overlap_days=10)
    ctx = open_ctx(lib, FakeOpenAlex(default_works()), monkeypatch=monkeypatch)
    ctx.state.watermark_put(FIELD, "2026-11-01", "x")
    assert svc.plan_discover(ctx, DiscoverParams(field=FIELD)).from_date == date(2026, 10, 22)


def test_since_overrides_start_but_keeps_resolved_mode(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = open_ctx(lib, FakeOpenAlex(default_works()), monkeypatch=monkeypatch)
    plan = svc.plan_discover(ctx, DiscoverParams(field=FIELD, since=date(2021, 1, 1)))
    assert plan.mode == "backfill" and plan.from_date == date(2021, 1, 1)
    ctx.state.watermark_put(FIELD, "2026-11-01", "x")
    plan = svc.plan_discover(ctx, DiscoverParams(field=FIELD, since=date(2021, 1, 1)))
    assert plan.mode == "incremental" and plan.from_date == date(2021, 1, 1)


def test_explicit_incremental_without_watermark_falls_back(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = open_ctx(lib, FakeOpenAlex(default_works()), monkeypatch=monkeypatch)
    plan = svc.plan_discover(ctx, DiscoverParams(field=FIELD, mode="incremental"))
    assert plan.mode == "backfill" and any("没有水位" in w for w in plan.warnings)


def test_run_advances_watermark_and_appends_history(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = open_ctx(lib, FakeOpenAlex(default_works()), monkeypatch=monkeypatch)
    rec, res = go(ctx)
    assert rec.status == "succeeded" and res is not None and res.advanced_watermark
    wm = ctx.state.watermark_get(FIELD)
    assert wm is not None and wm.last_scanned == TODAY.isoformat()
    h = wm.history[-1]
    assert set(h) == {
        "date",
        "journals",
        "note",
        "run_id",
        "mode",
        "from_date",
        "to_date",
        "counts",
    }
    assert h["run_id"] == res.run_id and h["mode"] == "backfill"
    assert h["from_date"] == "2022-01-01" and h["to_date"] is None and h["date"] == "2026-12-05"
    assert h["counts"]["new"] == 5 and h["journals"]
    assert h["note"].startswith("回溯 2022-01-01 起；新 5 篇（")
    assert "已在库 0 篇" in h["note"]


def test_query_subset_does_not_advance_watermark(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeOpenAlex(default_works())
    ctx = open_ctx(lib, fake, monkeypatch=monkeypatch)
    rec, res = go(ctx, queries=[Q2])
    assert rec.status == "succeeded" and res is not None and not res.advanced_watermark
    assert ctx.state.watermark_get(FIELD) is None
    assert [c["search"] for c in fake.calls] == [Q2]
    with pytest.raises(PaperNestError) as e:
        svc.plan_discover(ctx, DiscoverParams(field=FIELD, queries=["not a defined query"]))
    assert e.value.code == ErrorCode.INVALID_ARGUMENT


def test_failed_and_cancelled_runs_do_not_advance(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    boom = PaperNestError(ErrorCode.EXTERNAL_SERVICE, "上游 503")
    ctx = open_ctx(
        lib, FakeOpenAlex(default_works(), fail={Q1: boom, Q2: boom}), monkeypatch=monkeypatch
    )
    rec, _ = go(ctx)
    assert rec.status == "failed" and ctx.state.watermark_get(FIELD) is None
    ctx2 = open_ctx(lib, FakeOpenAlex(default_works(), cancel_on=Q2), monkeypatch=monkeypatch)
    rec2, _ = go(ctx2)
    assert rec2.status == "cancelled" and ctx2.state.watermark_get(FIELD) is None


def test_watermark_never_decreases_on_run(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = open_ctx(lib, FakeOpenAlex(default_works()), monkeypatch=monkeypatch)
    ctx.state.watermark_import(FIELD, "2027-01-01", [])
    go(ctx)
    wm = ctx.state.watermark_get(FIELD)
    assert wm is not None and wm.last_scanned == "2027-01-01" and len(wm.history) == 1


def test_legacy_history_rows_stay_readable(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = open_ctx(lib, FakeOpenAlex(default_works()), monkeypatch=monkeypatch)
    old = {"date": "2025-01-01", "journals": ["Nature"], "note": "旧系统的一行"}
    ctx.state.watermark_import(FIELD, "2025-01-01", [old])
    marks = svc.watermarks(ctx)
    assert [(m.field, m.last_scanned, m.history) for m in marks] == [(FIELD, "2025-01-01", [old])]
    go(ctx)
    wm = ctx.state.watermark_get(FIELD)
    assert wm is not None and wm.history[0] == old and wm.history[1]["mode"] == "incremental"


def test_manual_watermark_set_preview_and_apply(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = open_ctx(lib, FakeOpenAlex(), monkeypatch=monkeypatch)
    plan = svc.plan_set_watermark(ctx, FIELD, date(2026, 1, 1), "校正")
    assert plan.old is None and plan.new == "2026-01-01" and plan.changed
    assert ctx.state.watermark_get(FIELD) is None  # 预览不写
    svc.apply_set_watermark(ctx, FIELD, date(2026, 6, 1), "校正")
    wm = svc.apply_set_watermark(ctx, FIELD, date(2026, 1, 1), "往回调")  # 手工可以减
    assert wm.last_scanned == "2026-01-01" and len(wm.history) == 1
    with pytest.raises(PaperNestError) as e:
        svc.plan_set_watermark(ctx, "没有这个领域", date(2026, 1, 1), "")
    assert e.value.code == ErrorCode.INVALID_ARGUMENT


def test_unknown_field_lists_available_names(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = open_ctx(lib, FakeOpenAlex(), monkeypatch=monkeypatch)
    with pytest.raises(PaperNestError) as e:
        svc.plan_discover(ctx, DiscoverParams(field="不存在"))
    assert e.value.code == ErrorCode.INVALID_ARGUMENT and FIELD in e.value.message


def test_get_run_not_found_uses_not_found_code(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = open_ctx(lib, FakeOpenAlex(), monkeypatch=monkeypatch)
    for call in (
        lambda: svc.get_run(ctx, "r-nope"),
        lambda: svc.list_hits(ctx, "r-nope"),
        lambda: svc.export_run(ctx, "r-nope"),
    ):
        with pytest.raises(PaperNestError) as e:
            call()
        assert e.value.code == ErrorCode.NOT_FOUND


# ---- 运行 ----


def test_journals_resolve_via_vocab_override_search_and_unresolved(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (lib / "vocab" / "discovery.yaml").write_text(
        "fields:\n"
        f"  - name: {FIELD}\n    queries: [{Q1}]\n"
        "    journals: [Nature, J. Am. Chem. Soc., Science, Obscure Letters, Nowhere Journal]\n"
        "source_overrides:\n  Science: S777\n",
        encoding="utf-8",
    )
    fake = FakeOpenAlex(
        default_works(),
        sources={
            "Nature": "S1",
            "Journal of the American Chemical Society": "S2",
            "Obscure Letters": "S3",
        },
    )
    ctx = open_ctx(lib, fake, monkeypatch=monkeypatch)
    plan = svc.plan_discover(ctx, DiscoverParams(field=FIELD))
    got = {j.name: (j.source_id, j.how) for j in plan.journals}
    assert got == {
        "Nature": ("S1", "vocab"),
        "Journal of the American Chemical Society": ("S2", "vocab"),  # 别名解析到全名
        "Science": ("S777", "override"),
        "Obscure Letters": ("S3", "search"),  # 词表外的期刊按原名搜
        "Nowhere Journal": (None, "unresolved"),
    }
    assert any("Nowhere Journal" in w for w in plan.warnings)
    assert "Science" not in fake.find_calls  # override 优先，不再查 OpenAlex
    run = svc.get_run(ctx, go(ctx)[1].run_id)  # type: ignore[union-attr]
    assert run.params["unresolved"] == ["Nowhere Journal"] and len(run.params["journals"]) == 5


def test_all_journals_unresolved_is_invalid_argument(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = open_ctx(lib, FakeOpenAlex(default_works(), sources={}), monkeypatch=monkeypatch)
    with pytest.raises(PaperNestError) as e:
        svc.plan_discover(ctx, DiscoverParams(field=FIELD))
    assert e.value.code == ErrorCode.INVALID_ARGUMENT


def test_source_ids_are_batched_by_50(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    names = [f"Fictional Journal {i}" for i in range(120)]
    (lib / "vocab" / "discovery.yaml").write_text(
        "fields:\n"
        f"  - name: {FIELD}\n    queries: [{Q1}, {Q2}]\n    journals: [{', '.join(names)}]\n",
        encoding="utf-8",
    )
    fake = FakeOpenAlex(default_works(), sources={n: f"S{i}" for i, n in enumerate(names)})
    ctx = open_ctx(lib, fake, monkeypatch=monkeypatch)
    plan = svc.plan_discover(ctx, DiscoverParams(field=FIELD))
    assert len(fake.count_calls) == 6 and plan.requests_estimate >= 6  # 2 条检索式 × 3 批
    rec, res = go(ctx)
    assert rec.status == "succeeded" and res is not None
    sizes = [len(c["source_ids"]) for c in fake.calls]
    assert sizes == [50, 50, 20, 50, 50, 20]
    run = svc.get_run(ctx, res.run_id)
    assert len(run.progress) == 6
    assert run.counts["total"] == 5  # 各批返回相同的作品，按 key 合并


def test_merge_by_key_filters_types_and_titles(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    works = {
        Q1: [
            work("10.5555/m.0001", "Merged paper on Ir catalysts", oa_id="W111"),
            work(
                "10.5555/m.0001", "Merged paper on Ir catalysts", oa_id="W222"
            ),  # 同 DOI 另一个 id
            work(None, "A paper without a DOI about Ru", oa_id="W333"),
            work("10.5555/m.0002", "Front matter", type_="paratext"),
            work("10.5555/m.0003", "Unknown", type_="article"),  # 标题占位
            work("n/a", "Placeholder doi paper on iridium", oa_id="W444"),
        ],
        Q2: [work("10.5555/m.0001", "Merged paper on Ir catalysts", oa_id="W555")],
    }
    ctx = open_ctx(lib, FakeOpenAlex(works), monkeypatch=monkeypatch)
    _, res = go(ctx)
    assert res is not None
    hits = {h.key: h for h in svc.list_hits(ctx, res.run_id)}
    assert set(hits) == {
        "doi:10.5555/m.0001",
        "openalex:W333",
        "openalex:W444",
    }
    merged = hits["doi:10.5555/m.0001"]
    assert merged.openalex_id == "W111"  # 同一 DOI 取第一个 id
    assert merged.queries == [Q1, Q2]
    assert hits["openalex:W333"].doi is None
    assert any("丢弃 2 条" in w for w in res.warnings)
    assert res.counts["total"] == 3


def test_work_types_whitelist_passed_to_client(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeOpenAlex(default_works())
    ctx = open_ctx(lib, fake, monkeypatch=monkeypatch)
    go(ctx)
    assert fake.calls[0]["work_types"] == ["article", "review"]
    assert fake.calls[0]["search_scope"] == "title_abstract" and fake.calls[0]["to_date"] is None


def test_max_results_per_query_truncates_with_warning(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_discovery_toml(lib, max_results_per_query=2)
    works = {
        Q1: [work(f"10.5555/t.{i:04d}", f"Truncation test paper {i} on Ir") for i in range(5)],
        Q2: [],
    }
    ctx = open_ctx(lib, FakeOpenAlex(works, counts={Q1: 5}), monkeypatch=monkeypatch)
    plan = svc.plan_discover(ctx, DiscoverParams(field=FIELD))
    est = {e.query: e for e in plan.estimated}
    assert est[Q1].too_wide and not est[Q2].too_wide and any("过宽" in w for w in plan.warnings)
    _, res = go(ctx)
    assert res is not None and res.counts["total"] == 2
    assert [w for w in res.warnings if "过宽" in w and Q1 in w]


def test_single_unit_network_error_is_skipped_with_warning(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    boom = PaperNestError(ErrorCode.EXTERNAL_SERVICE, "上游 503")
    ctx = open_ctx(lib, FakeOpenAlex(default_works(), fail={Q1: boom}), monkeypatch=monkeypatch)
    rec, res = go(ctx)
    assert rec.status == "succeeded" and res is not None
    assert any(w.startswith("检索批失败：") and Q1 in w for w in res.warnings)
    assert res.counts["total"] == 3  # 只有 Q2 的三篇
    assert ctx.state.watermark_get(FIELD) is not None  # 没过半，照常推进


def test_more_than_half_failed_fails_job(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    boom = PaperNestError(ErrorCode.EXTERNAL_SERVICE, "上游 503")
    ctx = open_ctx(
        lib, FakeOpenAlex(default_works(), fail={Q1: boom, Q2: boom}), monkeypatch=monkeypatch
    )
    rec, res = go(ctx)
    assert rec.status == "failed" and res is None
    assert rec.error is not None and rec.error["code"] == "external_service"
    run = svc.list_runs(ctx)[0]
    assert run.status == "failed" and run.finished_at
    assert (
        not list((lib / "exports" / "discovery").glob("*"))
        if (lib / "exports" / "discovery").exists()
        else True
    )


def test_cancel_then_resume_only_does_remaining_units(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeOpenAlex(default_works(), cancel_on=Q2)
    ctx = open_ctx(lib, fake, monkeypatch=monkeypatch)
    rec, _ = go(ctx)
    assert rec.status == "cancelled"
    run = svc.list_runs(ctx)[0]
    assert run.status == "cancelled" and [e["query"] for e in run.progress] == [Q1]
    assert len(svc.list_hits(ctx, run.id)) == 3  # 已完成的批已落盘

    fake2 = FakeOpenAlex(default_works())
    ctx2 = open_ctx(lib, fake2, monkeypatch=monkeypatch)
    kind, params = resume_params(ctx2.state, rec.id)
    rec2 = run_foreground(ctx2, kind, params, console=False)
    assert rec2.status == "succeeded"
    assert [c["search"] for c in fake2.calls] == [Q2]  # 只做剩下的
    runs = svc.list_runs(ctx2)
    assert len(runs) == 1 and runs[0].id == run.id and runs[0].status == "succeeded"
    res = DiscoverResult.model_validate(rec2.result)
    assert res.run_id == run.id and res.counts["total"] == 5
    wm = ctx2.state.watermark_get(FIELD)
    assert wm is not None and len(wm.history) == 1


def test_progress_messages_and_job_kind_registered(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Rec(NullJob):
        def __init__(self) -> None:
            self.msgs: list[tuple[int, int, str]] = []

        def progress(self, done: int, total: int, message: str = "") -> None:
            self.msgs.append((done, total, message))

    ctx = open_ctx(lib, FakeOpenAlex(default_works()), monkeypatch=monkeypatch)
    job = Rec()
    svc.run_discover(ctx, DiscoverParams(field=FIELD), job)
    assert job.msgs[0] == (1, 2, "检索式 1/2 · 期刊批 1/1 · 已取 3 条")
    assert job.msgs[-1][:2] == (2, 2)
    from papernest.services.job_kinds import JOB_KIND_NAMES
    from papernest.services.jobs import get_kind

    assert "discover" in JOB_KIND_NAMES and get_kind("discover").resumable


def test_run_status_follows_interrupted_job(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = open_ctx(lib, FakeOpenAlex(default_works()), monkeypatch=monkeypatch)
    job = ctx.state.job_create("discover", {})
    ctx.state.job_update(job.id, status="running")
    run = ctx.state.discovery_run_create(FIELD, "backfill", "2022-01-01", None, {}, job.id)
    assert ctx.state.mark_stale_jobs_interrupted(timedelta(seconds=-5)) == [job.id]
    got: DiscoveryRun = svc.get_run(ctx, run.id)
    assert got.status == "interrupted"


def test_list_fields_and_runs_json_roundtrip(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = open_ctx(lib, FakeOpenAlex(default_works()), monkeypatch=monkeypatch)
    fields = svc.list_fields(ctx)
    assert (
        [f.name for f in fields] == [FIELD]
        and fields[0].journals == "top"
        and fields[0].last_scanned is None
    )
    go(ctx)
    assert svc.list_fields(ctx)[0].last_scanned == TODAY.isoformat()
    json.dumps([r.model_dump(mode="json") for r in svc.list_runs(ctx, FIELD)])


def test_watermarks_include_fields_not_in_config(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = open_ctx(lib, FakeOpenAlex(), monkeypatch=monkeypatch)
    ctx.state.watermark_import("迁移来的领域", "2025-03-01", [{"date": "2025-03-01"}])
    got = {w.field: w.last_scanned for w in svc.watermarks(ctx)}
    assert got[FIELD] is None  # 配置里有、还没扫过
    assert got["迁移来的领域"] == "2025-03-01"
    assert list(got)[0] == FIELD  # 配置里的领域在前
