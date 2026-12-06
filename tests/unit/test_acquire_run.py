"""下载（规格 08 第 6 节；第 10.2 节"下载""闸门""审计"）：路线选择、OA、校验、闸门、暂停、审计。"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import WantedItem
from papernest.services import acquire as svc
from papernest.services.acquire import AcquireParams, AcquireResult
from papernest.services.context import ServiceContext
from papernest.services.job_kinds import JOB_KIND_NAMES
from papernest.services.jobs import NullJob, get_kind, run_foreground
from tests.helpers.acquire_env import (
    START,
    FakeClock,
    FakeUnpaywall,
    add_wanted,
    loc,
    make_ctx,
    mock_http,
    oa,
    pdf_for,
    set_acquire,
)
from tests.helpers.fake_browser import FakeBrowserSession, fetch
from tests.helpers.minipdf import make_pdf

SUBDIR = "acquired-20261205"
TITLE = "A Fictional Title"


def pdf_handler(table: dict[str, Any]):  # type: ignore[no-untyped-def]
    """table: URL 路径 → bytes | (status, bytes) | Exception。"""

    def handler(req: httpx.Request) -> httpx.Response:
        v = table[req.url.path]
        if isinstance(v, Exception):
            raise v
        if isinstance(v, tuple):
            return httpx.Response(v[0], content=v[1])
        return httpx.Response(200, content=v)

    return handler


def env(
    lib: Path,
    *,
    unpaywall: dict[str, Any] | None = None,
    http: dict[str, Any] | None = None,
    browser: FakeBrowserSession | None = None,
    inst: bool = False,
    **acq: Any,
) -> ServiceContext:
    ctx = make_ctx(
        lib,
        unpaywall=FakeUnpaywall(unpaywall or {}),
        http=mock_http(pdf_handler(http or {})),
        browser=browser,
    )
    set_acquire(ctx, institutional=inst, **acq)
    return ctx


def run(
    ctx: ServiceContext, ids: list[str], clock: FakeClock | None = None, **kw: Any
) -> AcquireResult:
    clock = clock or FakeClock()
    params = AcquireParams(wanted_ids=ids, **kw)
    return svc.run_acquire(ctx, params, NullJob(), runtime=clock.runtime())


def want(ctx: ServiceContext, doi: str | None, title: str = TITLE, **kw: Any) -> WantedItem:
    return add_wanted(ctx, doi, title, **kw)


def log_rows(ctx: ServiceContext) -> list[Any]:
    c = ctx.state._connect()  # noqa: SLF001
    return [dict(r) for r in c.execute("SELECT * FROM acquire_log ORDER BY id")]


def stored_status(ctx: ServiceContext, wid: str) -> str:
    return str(
        ctx.state._connect().execute("SELECT status FROM wanted WHERE id=?", (wid,)).fetchone()[0]
    )  # noqa: SLF001


def test_job_kind_registered() -> None:
    assert "acquire" in JOB_KIND_NAMES and get_kind("acquire").resumable


# ---- 路线选择 ----


def test_plan_routes_all_branches(small_lib_path: Path) -> None:
    browser = FakeBrowserSession()
    ctx = env(
        small_lib_path,
        unpaywall={"10.5555/a.1": oa("10.5555/a.1"), "10.5555/a.3": None},
        inst=True,
        browser=browser,
    )
    nodoi = want(ctx, None, "No doi paper", landing_url="https://example.org/l")
    a1 = want(ctx, "10.5555/a.1")
    a2 = want(ctx, "10.5555/a.2")  # 无 OA
    a3 = want(ctx, "10.5555/a.3", oa_url="https://oa.example.org/openalex.pdf")  # OpenAlex 兜底
    done = want(ctx, "10.5555/a.4")
    ctx.state.wanted_update(done.id, status="dismissed")
    plan = svc.plan_acquire(
        ctx,
        AcquireParams(wanted_ids=[nodoi.id, a1.id, a2.id, a3.id, done.id]),
        runtime=FakeClock().runtime(),
    )
    routes = {i.wanted_id: i for i in plan.items}
    assert (
        routes[nodoi.id].route == "manual"
        and routes[nodoi.id].landing_url == "https://example.org/l"
    )
    assert routes[a1.id].route == "oa" and routes[a1.id].oa_url == "https://oa.example.org/p.pdf"
    assert routes[a2.id].route == "institutional"
    assert routes[a3.id].route == "oa" and "OpenAlex" in routes[a3.id].reason
    assert routes[done.id].route == "skip"
    assert plan.daily_limit == 50 and plan.institutional_today == 0 and plan.estimated_minutes > 0


def test_plan_no_email_institutional_off_and_browser_missing(small_lib_path: Path) -> None:
    err = PaperNestError(ErrorCode.CREDENTIALS_MISSING, "no email")
    ctx = env(small_lib_path, unpaywall={"10.5555/b.1": err, "10.5555/b.2": err}, inst=False)
    w1, w2 = want(ctx, "10.5555/b.1"), want(ctx, "10.5555/b.2")
    plan = svc.plan_acquire(ctx, AcquireParams(wanted_ids=[w1.id, w2.id]))
    assert [i.route for i in plan.items] == ["manual", "manual"]
    assert plan.items[0].reason == svc.MANUAL_REASON  # 13.2：指向 acquire assist
    assert "acquire assist" in plan.items[0].reason
    assert plan.items[0].landing_url == "https://doi.org/10.5555/b.1"
    assert plan.warnings.count("填写联系邮箱后才能查开放获取") == 1  # 只提示一次
    # 开关开了、浏览器缺失或不可用
    set_acquire(ctx, institutional=True)
    plan = svc.plan_acquire(ctx, AcquireParams(wanted_ids=[w1.id]))
    assert plan.items[0].route == "manual" and "acquire assist" in plan.items[0].reason
    ctx.browser = FakeBrowserSession(available=False)
    assert svc.plan_acquire(ctx, AcquireParams(wanted_ids=[w1.id])).items[0].route == "manual"
    ctx.browser = FakeBrowserSession()
    assert (
        svc.plan_acquire(ctx, AcquireParams(wanted_ids=[w1.id])).items[0].route == "institutional"
    )
    only_oa = svc.plan_acquire(ctx, AcquireParams(wanted_ids=[w1.id], routes=["oa"]))
    assert only_oa.items[0].route == "manual" and "acquire assist" in only_oa.items[0].reason


def test_require_browser_not_supported(small_lib_path: Path) -> None:
    ctx = make_ctx(small_lib_path)
    with pytest.raises(PaperNestError) as ei:
        ctx.require_browser()
    assert ei.value.code == ErrorCode.NOT_SUPPORTED and "acquire" in ei.value.message


# ---- OA 下载与校验 ----


def test_oa_success_into_subdir_with_audit(small_lib_path: Path) -> None:
    doi = "10.5555/ok.1"
    ctx = env(small_lib_path, unpaywall={doi: oa(doi)}, http={"/p.pdf": pdf_for(doi, TITLE)})
    w = want(ctx, doi, TITLE, year=2025, authors=["Ann Author"])
    res = run(ctx, [w.id])
    assert res.downloaded == 1 and res.subdir == SUBDIR
    got = ctx.state.wanted_get(w.id)
    assert got and got.status == "downloaded" and got.sha256 and got.attempts == 1
    assert got.inbox_path == f"inbox/{SUBDIR}/2025-Author-A-Fictional-Title.pdf"
    assert (ctx.library.root / got.inbox_path).is_file()
    (row,) = log_rows(ctx)
    assert row["route"] == "oa" and row["outcome"] == "ok" and row["method"] == "direct"
    assert row["host"] == "oa.example.org" and row["bytes"] and row["wanted_id"] == w.id
    assert stored_status(ctx, w.id) == "downloaded"


def test_ingest_after_sources_only_the_subdir_and_llm_missing_hint(small_lib_path: Path) -> None:
    doi = "10.5555/ig.1"
    ctx = env(small_lib_path, unpaywall={doi: oa(doi)}, http={"/p.pdf": pdf_for(doi)})
    w = want(ctx, doi)
    res = run(ctx, [w.id])
    assert (
        not res.ingest_ready and res.ingest_sources == [] and "设置密钥" in (res.ingest_hint or "")
    )
    (ctx.library.root / "inbox" / "user-own.pdf").write_bytes(b"x")
    doi2 = "10.5555/ig.2"
    ctx.llm = object()  # type: ignore[assignment]
    ctx.unpaywall = FakeUnpaywall({doi2: oa(doi2)})
    ctx.http = mock_http(pdf_handler({"/p.pdf": pdf_for(doi2)}))
    w2 = want(ctx, doi2)
    res = run(ctx, [w2.id])
    assert res.ingest_ready and res.ingest_sources == [str(ctx.library.root / "inbox" / SUBDIR)]
    w3 = want(ctx, "10.5555/ig.3")
    ctx.unpaywall = FakeUnpaywall({"10.5555/ig.3": oa("10.5555/ig.3")})
    ctx.http = mock_http(pdf_handler({"/p.pdf": pdf_for("10.5555/ig.3")}))
    res = run(ctx, [w3.id], ingest_after=False)
    assert res.downloaded == 1 and not res.ingest_ready and res.ingest_hint is None


@pytest.mark.parametrize(
    ("body", "outcome"),
    [
        (b"<html>please log in</html>", "not_pdf"),
        (pdf_for("10.5555/other.9", "Completely Different Subject Matter"), "mismatch"),
        ((404, b""), "not_found"),
        ((403, b"no"), "no_access"),
        ((500, b"boom"), "network"),
    ],
)
def test_oa_failures_not_into_inbox(small_lib_path: Path, body: Any, outcome: str) -> None:
    doi = "10.5555/f.1"
    ctx = env(small_lib_path, unpaywall={doi: oa(doi)}, http={"/p.pdf": body})
    w = want(ctx, doi)
    res = run(ctx, [w.id])
    assert res.failed == 1 and res.items[0].outcome == outcome
    got = ctx.state.wanted_get(w.id)
    assert got and got.status == "failed" and got.failure_reason == outcome
    assert not (ctx.library.root / "inbox" / SUBDIR).exists()
    assert log_rows(ctx)[0]["outcome"] == outcome


def test_oa_too_large(small_lib_path: Path) -> None:
    doi = "10.5555/big.1"
    ctx = env(
        small_lib_path, unpaywall={doi: oa(doi)}, http={"/p.pdf": b"%PDF-" + b"0" * (1024 * 1024 + 5)},  # noqa: E501
        max_pdf_mb=1,
    )  # fmt: skip
    w = want(ctx, doi)
    assert run(ctx, [w.id]).items[0].outcome == "too_large"


def test_scanned_pdf_passes_with_note(small_lib_path: Path) -> None:
    doi = "10.5555/sc.1"
    ctx = env(small_lib_path, unpaywall={doi: oa(doi)}, http={"/p.pdf": make_pdf([""])})
    w = want(ctx, doi)
    res = run(ctx, [w.id])
    got = ctx.state.wanted_get(w.id)
    assert res.downloaded == 1 and got and "扫描件" in (got.detail or "")


def test_title_match_without_doi_text_passes(small_lib_path: Path) -> None:
    doi = "10.5555/tt.1"
    pdf = make_pdf([f"{TITLE} and more words\nNo identifier here"])
    ctx = env(small_lib_path, unpaywall={doi: oa(doi)}, http={"/p.pdf": pdf})
    w = want(ctx, doi)
    assert run(ctx, [w.id]).downloaded == 1


def test_same_content_not_written_twice(small_lib_path: Path) -> None:
    doi1, doi2 = "10.5555/d.1", "10.5555/d.1"
    pdf = pdf_for(doi1)
    ctx = env(small_lib_path, unpaywall={doi1: oa(doi1)}, http={"/p.pdf": pdf})
    (ctx.library.root / "inbox").mkdir(exist_ok=True)
    (ctx.library.root / "inbox" / "mine.pdf").write_bytes(pdf)
    w = want(ctx, doi2)
    run(ctx, [w.id])
    got = ctx.state.wanted_get(w.id)
    assert got and got.inbox_path == "inbox/mine.pdf"
    assert not (ctx.library.root / "inbox" / SUBDIR).exists()


def test_manual_failed_no_route_and_skip_and_failed_retry(small_lib_path: Path) -> None:
    ctx = env(small_lib_path)
    w = want(ctx, "10.5555/m.1")
    nodoi = want(ctx, None, "No doi", landing_url="https://example.org/x")
    res = run(ctx, [w.id, nodoi.id])
    assert res.manual == 2 and res.items[0].link == "https://doi.org/10.5555/m.1"
    got = ctx.state.wanted_get(w.id)
    assert got and got.status == "failed" and got.failure_reason == "no_route"
    ing = want(ctx, "10.5555/m.2")
    ctx.state.wanted_update(ing.id, status="ingested")
    assert run(ctx, [ing.id]).items[0].status == "skipped"
    # 只用 oa 路线：没有 OA 的篇目保持 wanted，不记 no_route
    w3 = want(ctx, "10.5555/m.3")
    res = run(ctx, [w3.id], routes=["oa"])
    assert res.items[0].status == "manual" and ctx.state.wanted_get(w3.id).status == "wanted"  # type: ignore[union-attr]


def test_failed_item_is_retried_when_given_explicitly(small_lib_path: Path) -> None:
    doi = "10.5555/rt.1"
    ctx = env(small_lib_path, unpaywall={doi: oa(doi)}, http={"/p.pdf": pdf_for(doi)})
    w = want(ctx, doi)
    ctx.state.wanted_update(w.id, status="failed", failure_reason="network")
    assert run(ctx, [w.id]).downloaded == 1


def test_unknown_id_raises_not_found(small_lib_path: Path) -> None:
    ctx = env(small_lib_path)
    with pytest.raises(PaperNestError) as ei:
        run(ctx, ["w-nope"])
    assert ei.value.code == ErrorCode.NOT_FOUND


def test_empty_ids_takes_wanted_up_to_batch_limit(small_lib_path: Path) -> None:
    ctx = env(small_lib_path, batch_limit=2)
    for i in range(3):
        want(ctx, f"10.5555/bl.{i}")
    plan = svc.plan_acquire(ctx, AcquireParams())
    assert len(plan.items) == 2


def test_claim_released_on_exception_and_busy_items_skipped(small_lib_path: Path) -> None:
    doi = "10.5555/ex.1"
    ctx = env(small_lib_path, unpaywall={doi: oa(doi)}, http={"/p.pdf": RuntimeError("坏了")})

    class Boom:
        def get_bytes(self, url: str, *, max_bytes: int) -> Any:
            raise RuntimeError("坏了")

    ctx.http = Boom()  # type: ignore[assignment]
    w = want(ctx, doi)
    with pytest.raises(RuntimeError):
        run(ctx, [w.id])
    assert stored_status(ctx, w.id) == "wanted"
    # 被另一个有效任务占用的条目：跳过
    job = ctx.state.job_create("acquire", {})
    ctx.state.job_update(job.id, status="running")
    ctx.state.wanted_claim([w.id], job.id)
    res = run(ctx, [w.id])
    assert res.items[0].status == "skipped" and "占用" in res.items[0].detail


def test_oa_not_pdf_switches_to_institutional(small_lib_path: Path) -> None:
    doi = "10.5555/sw.1"
    clock = FakeClock()
    browser = FakeBrowserSession([lambda d: fetch("ok", pdf_for(d))], clock=clock.now)
    ctx = env(
        small_lib_path, unpaywall={doi: oa(doi, landing="https://pubs.example.org/article/1")},
        http={"/p.pdf": b"<html>login</html>"}, inst=True, browser=browser,
    )  # fmt: skip
    w = want(ctx, doi)
    res = run(ctx, [w.id], clock)
    assert res.downloaded == 1 and len(browser.calls) == 1
    assert [r["route"] for r in log_rows(ctx)] == ["oa", "institutional"]
    # 没有 landing_url 或机构不可用：直接失败
    ctx2 = env(small_lib_path, unpaywall={doi: oa(doi)}, http={"/p.pdf": b"<html/>"}, inst=True,
               browser=FakeBrowserSession())  # fmt: skip
    ctx2.state.wanted_update(w.id, status="failed")
    assert run(ctx2, [w.id]).items[0].outcome == "not_pdf"


# ---- 闸门 ----


def inst_env(
    lib: Path, n: int, script: list[Any] | None = None, clock: FakeClock | None = None, **acq: Any
):  # type: ignore[no-untyped-def]
    clock = clock or FakeClock(rand=0.5)
    browser = FakeBrowserSession(
        script if script is not None else [], clock=clock.now,
        default=None,
    )  # fmt: skip
    if script is None:
        browser.script = [lambda d: fetch("ok", pdf_for(d)) for _ in range(n)]
    ctx = env(lib, inst=True, browser=browser, **acq)
    ids = [
        want(ctx, f"10.5555/i.{i}", landing_url=f"https://pubs.host{i % 2}.org/a{i}").id
        for i in range(n)
    ]
    return ctx, browser, clock, ids


def test_interval_and_jitter_between_institutional_calls(small_lib_path: Path) -> None:
    ctx, browser, clock, ids = inst_env(small_lib_path, 3)
    res = run(ctx, ids, clock, routes=["institutional"])
    assert res.downloaded == 3
    times = [t for _, t in browser.calls]
    gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:], strict=False)]
    assert all(g >= 25 for g in gaps) and len(gaps) == 2  # 20 秒 + 0.5 × 10 秒抖动
    assert all(s <= 1.0 for s in clock.sleeps)  # 1 秒一段的可中断等待


def test_interval_counts_previous_job_requests(small_lib_path: Path) -> None:
    ctx, browser, clock, ids = inst_env(small_lib_path, 1)
    ctx.state.acquire_log_add(route="institutional", method="meta", outcome="ok", at=START)
    run(ctx, ids, clock)
    assert (browser.calls[0][1] - START).total_seconds() >= 25


def test_daily_limit_local_day_failures_count_and_yesterday_does_not(small_lib_path: Path) -> None:
    ctx, browser, clock, ids = inst_env(small_lib_path, 3, daily_limit=5)
    for i in range(4):  # 今天已用 4 次，其中失败的也算
        ctx.state.acquire_log_add(
            route="institutional", method="meta", outcome="no_access" if i else "ok",
            at=START.replace(hour=1) + timedelta(minutes=i),
        )  # fmt: skip
    for i in range(10):  # 昨天的不算
        ctx.state.acquire_log_add(
            route="institutional",
            method="meta",
            outcome="ok",
            at=START - timedelta(days=1, hours=-i),
        )
    ctx.state.acquire_log_add(  # 昨晚 23:59（本地日界之前）
        route="institutional",
        method="meta",
        outcome="ok",
        at=START.replace(hour=0, minute=0) - timedelta(minutes=1),
    )
    res = run(ctx, ids, clock)
    assert len(browser.calls) == 1 and res.downloaded == 1 and res.remaining == 2
    assert any("今日额度已用完" in n for n in res.notes) and res.paused is None
    assert all(stored_status(ctx, i) == "wanted" for i in ids[1:])


def test_per_host_hourly_limit_defers_to_queue_end(small_lib_path: Path) -> None:
    clock = FakeClock()
    browser = FakeBrowserSession(clock=clock.now, default=None)
    ctx = env(small_lib_path, inst=True, browser=browser, per_host_hourly_limit=1)
    browser.script = [
        lambda d: fetch("ok", pdf_for(d), host=("x.org" if d.endswith("x1") else "y.org"))
        for _ in range(5)
    ]
    x1 = want(ctx, "10.5555/x1", landing_url="https://x.org/1")
    x2 = want(ctx, "10.5555/x2", landing_url="https://x.org/2")
    y1 = want(ctx, "10.5555/y1", landing_url="https://y.org/1")
    res = run(ctx, [x1.id, x2.id, y1.id], clock)
    assert [d for d, _ in browser.calls] == ["10.5555/x1", "10.5555/y1"]
    by = {i.wanted_id: i for i in res.items}
    assert by[x2.id].status == "remaining" and by[y1.id].status == "downloaded"
    assert any("每小时上限" in n for n in res.notes)
    assert stored_status(ctx, x2.id) == "wanted"


def test_batch_limit(small_lib_path: Path) -> None:
    ctx, browser, clock, ids = inst_env(small_lib_path, 3, batch_limit=2)
    res = run(ctx, ids, clock)
    assert len(browser.calls) == 2 and res.remaining == 1 and any("本批" in n for n in res.notes)


def test_three_consecutive_failures_pause_but_oa_goes_on(small_lib_path: Path) -> None:
    clock = FakeClock()
    browser = FakeBrowserSession(
        [fetch("no_access"), fetch("no_pdf_link"), fetch("timeout")], clock=clock.now
    )
    ctx = env(small_lib_path, inst=True, browser=browser, unpaywall={"10.5555/oa.9": oa("10.5555/oa.9")},  # noqa: E501
              http={"/p.pdf": pdf_for("10.5555/oa.9")})  # fmt: skip
    ws = [want(ctx, f"10.5555/c.{i}") for i in range(4)]
    oa_w = want(ctx, "10.5555/oa.9")
    res = run(ctx, [*(w.id for w in ws), oa_w.id], clock)
    assert len(browser.calls) == 3 and res.failed == 3 and res.downloaded == 1
    assert res.paused is not None and res.paused.reason == "consecutive_failures"
    assert res.paused.at_wanted_id == ws[2].id and res.paused.hint
    assert stored_status(ctx, ws[3].id) == "wanted" and res.items[3].status == "remaining"
    assert ctx.state.wanted_get(oa_w.id).status == "downloaded"  # type: ignore[union-attr]


def test_success_resets_consecutive_counter(small_lib_path: Path) -> None:
    clock = FakeClock()
    ok = lambda d: fetch("ok", pdf_for(d))  # noqa: E731
    script: list[Any] = [
        fetch("no_access"),
        fetch("no_access"),
        ok,
        fetch("no_access"),
        fetch("no_access"),
    ]
    browser = FakeBrowserSession(script, clock=clock.now)
    ctx = env(small_lib_path, inst=True, browser=browser)
    ids = [want(ctx, f"10.5555/r.{i}").id for i in range(5)]
    res = run(ctx, ids, clock)
    assert len(browser.calls) == 5 and res.paused is None


@pytest.mark.parametrize("outcome", ["challenge", "login_required"])
def test_challenge_and_login_pause_immediately_oa_continues(
    small_lib_path: Path, outcome: str
) -> None:
    clock = FakeClock()
    browser = FakeBrowserSession([fetch(outcome)], clock=clock.now)  # type: ignore[arg-type]
    ctx = env(small_lib_path, inst=True, browser=browser, unpaywall={"10.5555/oa.8": oa("10.5555/oa.8")},  # noqa: E501
              http={"/p.pdf": pdf_for("10.5555/oa.8")})  # fmt: skip
    a, b, o = want(ctx, "10.5555/p.1"), want(ctx, "10.5555/p.2"), want(ctx, "10.5555/oa.8")
    res = run(ctx, [a.id, b.id, o.id], clock)
    assert len(browser.calls) == 1
    assert (
        res.paused is not None and res.paused.reason == outcome and res.paused.at_wanted_id == a.id
    )
    assert res.downloaded == 1 and res.remaining == 2
    # 触发暂停的与剩余的都回到 wanted
    for w in (a, b):
        assert ctx.state.wanted_get(w.id).status == "wanted"  # type: ignore[union-attr]
        assert stored_status(ctx, w.id) == "wanted"


def test_rate_limited_only_for_explicit_all_institutional_when_already_exhausted(
    small_lib_path: Path,
) -> None:
    ctx, browser, clock, ids = inst_env(small_lib_path, 2, daily_limit=2)
    for i in range(2):
        ctx.state.acquire_log_add(
            route="institutional", method="meta", outcome="ok", at=START - timedelta(minutes=5 + i)
        )
    with pytest.raises(PaperNestError) as ei:
        run(ctx, ids, clock)
    assert ei.value.code == ErrorCode.RATE_LIMITED
    assert not browser.calls and all(stored_status(ctx, i) == "wanted" for i in ids)
    # 批量（不显式给 id）撞额度不抛
    res = svc.run_acquire(ctx, AcquireParams(), NullJob(), runtime=clock.runtime())
    assert res.remaining == 2 and any("今日额度" in n for n in res.notes)
    # 显式给了但其中有 OA 路线：不抛
    ctx.unpaywall = FakeUnpaywall({"10.5555/o.1": oa("10.5555/o.1")})
    ctx.http = mock_http(pdf_handler({"/p.pdf": pdf_for("10.5555/o.1")}))
    o = want(ctx, "10.5555/o.1")
    res = run(ctx, [ids[0], o.id], clock)
    assert res.downloaded == 1
    assert ErrorCode.RATE_LIMITED == "rate_limited"


def test_cancel_during_wait_releases_remaining(small_lib_path: Path) -> None:
    ctx, browser, clock, ids = inst_env(small_lib_path, 2)

    class CancelJob(NullJob):
        cancelled = False

        def check_cancelled(self) -> None:
            if self.cancelled:
                raise PaperNestError(ErrorCode.CANCELLED, "已取消")

    job = CancelJob()
    rt = clock.runtime()
    orig = rt.sleep

    def sleep(s: float) -> None:
        job.cancelled = True
        orig(s)

    rt.sleep = sleep
    with pytest.raises(PaperNestError) as ei:
        svc.run_acquire(ctx, AcquireParams(wanted_ids=ids), job, runtime=rt)
    assert ei.value.code == ErrorCode.CANCELLED
    assert ctx.state.wanted_get(ids[0]).status == "downloaded"  # type: ignore[union-attr]
    assert stored_status(ctx, ids[1]) == "wanted"


# ---- 审计 ----


def test_audit_one_row_per_call_and_no_query_string_leak(small_lib_path: Path) -> None:
    secret_url = "https://oa.example.org/p.pdf?token=SECRET"
    d_oa, d_inst = "10.5555/au.1", "10.5555/au.2"
    browser = FakeBrowserSession(
        [
            fetch(
                "ok", pdf_for(d_inst), host="pubs.example.org",
                url="https://pubs.example.org/doi/pdf/x?token=SECRET&sid=SECRET",
                steps=["导航 https://doi.org/10.5555/au.2?token=SECRET", "找到 PDF 地址"],
            )
        ]
    )  # fmt: skip
    ctx = env(
        small_lib_path, unpaywall={d_oa: oa(d_oa, pdf=secret_url)},
        http={"/p.pdf": pdf_for(d_oa)}, inst=True, browser=browser,
    )  # fmt: skip
    a, b = want(ctx, d_oa), want(ctx, d_inst)
    params = AcquireParams(wanted_ids=[a.id, b.id], ingest_after=False)
    rec = run_foreground(ctx, "acquire", params.model_dump(mode="json"), console=False)
    assert rec.status == "succeeded", rec.error
    rows = log_rows(ctx)
    assert [r["route"] for r in rows] == ["oa", "institutional"] and len(browser.calls) == 1
    assert "SECRET" not in repr(rows)
    assert rows[0]["detail"].startswith("oa.example.org/p.pdf")
    logs = " ".join(x.text for x in ctx.state.job_logs(rec.id))
    assert logs and "SECRET" not in logs and "SECRET" not in repr(rec.result)
    assert ctx.state.acquire_count("institutional", START - timedelta(days=1)) in (0, 1)


def test_status(small_lib_path: Path) -> None:
    ctx = env(small_lib_path, inst=True, browser=FakeBrowserSession())
    want(ctx, "10.5555/st.1")
    st = svc.acquire_status(ctx, runtime=FakeClock().runtime())
    assert st.institutional_enabled and st.browser_available and st.today_institutional == 0
    assert st.wanted_counts == {"wanted": 1} and st.daily_limit == 50
    ctx2 = env(small_lib_path, inst=True)
    assert not svc.acquire_status(ctx2).browser_available


# ---- 13.1 OA 多来源 ----


def test_plan_oa_candidates_order_dedupe_and_cap(small_lib_path: Path) -> None:
    doi = "10.5555/m.1"
    locs = [loc(f"https://r.example.org/{n}.pdf") for n in "abcd"]
    res = oa(doi, pdf="https://r.example.org/a.pdf", locations=locs)  # best 与第一个 location 重复
    ctx = env(small_lib_path, unpaywall={doi: res})
    w = want(ctx, doi, oa_url="https://oa.example.org/openalex.pdf")
    item = svc.plan_acquire(ctx, AcquireParams(wanted_ids=[w.id])).items[0]
    # 去重后 a b c d，再加 OpenAlex 的就超出 4 个，被截掉
    assert item.route == "oa" and item.oa_candidates == 4
    assert item.oa_url == "https://r.example.org/a.pdf"
    # 只有 3 个 location 时 OpenAlex 的排在最后
    res3 = oa(doi, pdf=None, locations=locs[:3])
    ctx.unpaywall = FakeUnpaywall({doi: res3})
    item = svc.plan_acquire(ctx, AcquireParams(wanted_ids=[w.id])).items[0]
    assert item.oa_candidates == 4


def test_plan_without_pdf_urls_in_locations_falls_to_openalex(small_lib_path: Path) -> None:
    doi = "10.5555/m.2"
    ctx = env(small_lib_path, unpaywall={doi: oa(doi, pdf=None)})
    w = want(ctx, doi, oa_url="https://oa.example.org/openalex.pdf")
    item = svc.plan_acquire(ctx, AcquireParams(wanted_ids=[w.id])).items[0]
    assert item.route == "oa" and item.oa_candidates == 1 and "OpenAlex" in item.reason


def test_oa_first_403_then_second_succeeds_one_log_each(small_lib_path: Path) -> None:
    doi = "10.5555/m.3"
    res = oa(
        doi,
        pdf="https://pub.example.org/pdfdirect",
        locations=[
            loc("https://pmc.example.org/repo.pdf"),
            loc("https://pub.example.org/pdfdirect", "publisher"),
        ],
    )
    ctx = env(
        small_lib_path,
        unpaywall={doi: res},
        http={"/repo.pdf": (403, b"no"), "/pdfdirect": pdf_for(doi)},
    )
    w = want(ctx, doi)
    out = run(ctx, [w.id])
    assert out.downloaded == 1 and out.items[0].status == "downloaded"
    rows = log_rows(ctx)
    assert [(r["route"], r["outcome"], r["host"]) for r in rows] == [
        ("oa", "no_access", "pmc.example.org"),
        ("oa", "ok", "pub.example.org"),
    ]
    got = ctx.state.wanted_get(w.id)
    assert got and got.status == "downloaded" and got.attempts == 1


def test_oa_not_pdf_and_mismatch_try_next(small_lib_path: Path) -> None:
    doi = "10.5555/m.4"
    other = pdf_for("10.5555/other.9", "Completely Different Subject Matter")
    res = oa(doi, pdf=None, locations=[loc("https://a.example.org/1.pdf"), loc("https://a.example.org/2.pdf"), loc("https://a.example.org/3.pdf")])  # noqa: E501  # fmt: skip
    ctx = env(
        small_lib_path,
        unpaywall={doi: res},
        http={"/1.pdf": b"<html>login</html>", "/2.pdf": other, "/3.pdf": pdf_for(doi)},
    )
    w = want(ctx, doi)
    assert run(ctx, [w.id]).downloaded == 1
    assert [r["outcome"] for r in log_rows(ctx)] == ["not_pdf", "mismatch", "ok"]
    inbox = ctx.library.root / "inbox" / SUBDIR
    assert len(list(inbox.iterdir())) == 1  # 校验没过的不进 inbox


def test_oa_all_four_fail_reports_last_outcome(small_lib_path: Path) -> None:
    doi = "10.5555/m.5"
    urls = [f"https://a.example.org/{n}.pdf" for n in range(5)]
    res = oa(doi, pdf=None, locations=[loc(u) for u in urls])
    ctx = env(
        small_lib_path,
        unpaywall={doi: res},
        http={
            "/0.pdf": (403, b"x"),
            "/1.pdf": b"<html></html>",
            "/2.pdf": (500, b"x"),
            "/3.pdf": (403, b"x"),
            "/4.pdf": pdf_for(doi),  # 第 5 个不会被试
        },
    )
    w = want(ctx, doi)
    out = run(ctx, [w.id])
    assert out.failed == 1 and out.items[0].outcome == "no_access"
    assert len(log_rows(ctx)) == 4  # 最多 4 个，每次一条
    got = ctx.state.wanted_get(w.id)
    assert got and got.status == "failed" and got.failure_reason == "no_access"
    assert got.attempts == 1
