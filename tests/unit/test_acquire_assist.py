"""协助下载（规格 08 第 13.2 节）：开网址、监视下载目录、按 DOI/标题接住。

替身 open_url 记录打开顺序与时刻；在注入的 sleep 钩子里往临时目录写 minipdf 生成的 PDF。
不开浏览器、不触网。
"""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import WantedItem
from papernest.services import acquire as acquire_svc
from papernest.services.acquire_assist import (
    AssistParams,
    AssistResult,
    plan_assist,
    run_assist,
)
from papernest.services.acquire_support import AcquireRuntime
from papernest.services.job_kinds import JOB_KIND_NAMES
from papernest.services.jobs import NullJob, get_kind
from tests.helpers.acquire_env import FakeClock, add_wanted, make_ctx, pdf_for, set_acquire
from tests.helpers.minipdf import make_pdf

TITLE = "Distinctive Iridium Oxide Catalyst For Acidic Water Splitting"
DOI = "10.5555/as.1"
# 标题彼此要差得够远，否则一份 PDF 会同时命中多篇（按规格记为 unmatched）
TITLES = [
    "Iridium Oxide Nanosheets For Proton Exchange Membrane Electrolysis",
    "Perovskite Solar Cells Operational Stability Under Humidity",
    "Graph Neural Networks Predicting Molecular Dipole Moments",
    "Zeolite Frameworks Selective Methanol Conversion Pathways",
]


class Rig:
    """服务上下文 + 下载目录 + 假时钟 + 替身 open_url；`script(n)` 在第 n 次 sleep 后被调用。"""

    def __init__(self, lib: Path, tmp_path: Path) -> None:
        self.ctx = make_ctx(lib)
        self.dl = tmp_path / "downloads"
        self.dl.mkdir()
        self.clock = FakeClock(start=datetime.now())
        self.opened: list[tuple[str, datetime]] = []
        self.script: Callable[[int], None] = lambda n: None
        self.sleeps = 0

    def runtime(self) -> AcquireRuntime:
        def sleep(s: float) -> None:
            self.clock.sleep(s)
            self.sleeps += 1
            self.script(self.sleeps)

        def open_url(url: str) -> None:
            self.opened.append((url, self.clock.now()))

        return AcquireRuntime(
            now=self.clock.now, sleep=sleep, random=lambda: 0.0, open_url=open_url
        )

    def want(self, doi: str | None, title: str = TITLE, **kw: Any) -> WantedItem:
        return add_wanted(self.ctx, doi, title, **kw)

    def put(self, name: str, data: bytes) -> Path:
        p = self.dl / name
        p.write_bytes(data)
        return p

    def run(self, ids: list[str] | None = None, job: Any = None, **kw: Any) -> AssistResult:
        params = AssistParams(wanted_ids=ids or [], watch_dir=str(self.dl), **kw)
        return run_assist(self.ctx, params, job or NullJob(), runtime=self.runtime())

    def urls(self) -> list[str]:
        return [u for u, _ in self.opened]

    def log_rows(self) -> list[dict[str, Any]]:
        c = self.ctx.state._connect()  # noqa: SLF001
        return [dict(r) for r in c.execute("SELECT * FROM acquire_log ORDER BY id")]


@pytest.fixture
def rig(small_lib_path: Path, tmp_path: Path) -> Rig:
    return Rig(small_lib_path, tmp_path)


def test_job_kind_registered_not_resumable() -> None:
    assert "acquire_assist" in JOB_KIND_NAMES
    assert get_kind("acquire_assist").resumable is False


def test_default_open_url_goes_through_desktop(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr("papernest.adapters.desktop.open_url", seen.append)
    AcquireRuntime().open_url("https://doi.org/10.5555/x")
    assert seen == ["https://doi.org/10.5555/x"]


# ---- 接住 ----


def test_catch_by_doi_copies_and_keeps_original(rig: Rig) -> None:
    w = rig.want(DOI)
    data = pdf_for(DOI, "Some Other Heading")
    rig.script = lambda n: rig.put("paper (1).pdf", data) if n == 1 else None
    res = rig.run([w.id])
    assert (res.caught, res.left) == (1, 0) and res.items[0].status == "caught"
    assert res.items[0].file == "paper (1).pdf"
    assert rig.urls() == [f"https://doi.org/{DOI}"]
    got = rig.ctx.state.wanted_get(w.id)
    assert got and got.status == "downloaded" and got.attempts == 1 and got.sha256
    assert got.inbox_path and got.inbox_path.startswith("inbox/acquired-")
    assert (rig.ctx.library.root / got.inbox_path).read_bytes() == data
    assert (rig.dl / "paper (1).pdf").read_bytes() == data  # 库外原文件不删不动
    (row,) = rig.log_rows()
    assert (row["route"], row["method"], row["host"], row["outcome"]) == (
        "assist",
        "user",
        "doi.org",
        "ok",
    )
    assert row["bytes"] == len(data) and row["wanted_id"] == w.id


def test_catch_by_title_when_pdf_has_no_doi(rig: Rig) -> None:
    w = rig.want(DOI)
    rig.script = lambda n: (
        rig.put("x.pdf", make_pdf([TITLE + "\nAuthors and body"])) if n == 1 else None
    )
    res = rig.run([w.id])
    assert res.caught == 1


def test_only_stable_file_is_processed_after_two_equal_scans(rig: Rig) -> None:
    w = rig.want(DOI)
    full = pdf_for(DOI)
    sizes: list[int] = []

    def script(n: int) -> None:
        if n == 1:
            rig.put("a.pdf", full[:80])  # 还没下完
        elif n == 2:
            rig.put("a.pdf", full)  # 大小变了：本轮只记大小
        sizes.append(len(list((rig.ctx.library.root / "inbox").rglob("*.pdf"))))

    rig.script = script
    res = rig.run([w.id])
    assert res.caught == 1
    # 第 3 次扫描大小才与上一次一致，之前 inbox 里都没有文件
    assert sizes[:2] == [0, 0]


def test_growing_file_never_processed(rig: Rig) -> None:
    w = rig.want(DOI)
    data = bytearray(pdf_for(DOI))

    def script(n: int) -> None:
        data.extend(b"\n%pad")
        rig.put("grow.pdf", bytes(data))

    rig.script = script
    res = rig.run([w.id], timeout_minutes=1)
    assert res.caught == 0 and res.left == 1 and res.unmatched_files == []


def test_unmatched_pdf_listed_and_left_untouched(rig: Rig) -> None:
    w = rig.want(DOI)
    other = pdf_for("10.5555/zzz.9", "Completely Unrelated Subject Matter Entirely")
    rig.script = lambda n: rig.put("stranger.pdf", other) if n == 1 else None
    res = rig.run([w.id], timeout_minutes=1)
    assert res.unmatched_files == ["stranger.pdf"] and res.caught == 0
    assert (rig.dl / "stranger.pdf").read_bytes() == other
    assert not (rig.ctx.library.root / "inbox").exists() or not list(
        (rig.ctx.library.root / "inbox").rglob("stranger*")
    )


def test_scanned_pdf_is_unmatched_with_hint(rig: Rig) -> None:
    w = rig.want(DOI)
    rig.script = lambda n: rig.put("scan.pdf", make_pdf([""])) if n == 1 else None
    res = rig.run([w.id], timeout_minutes=1)
    assert res.unmatched_files == ["scan.pdf"]
    assert any("inbox add" in x for x in res.warnings)


def test_pdf_matching_two_wanted_is_unmatched(rig: Rig) -> None:
    a, b = rig.want("10.5555/dup.1"), rig.want("10.5555/dup.2")
    rig.script = lambda n: rig.put("both.pdf", make_pdf([TITLE])) if n == 1 else None
    res = rig.run([a.id, b.id], timeout_minutes=1)
    assert res.unmatched_files == ["both.pdf"] and res.caught == 0


def test_doi_match_wins_over_similar_titles(rig: Rig) -> None:
    a, b = rig.want("10.5555/dup.1"), rig.want("10.5555/dup.2")  # 两篇标题相同
    rig.script = lambda n: rig.put("a.pdf", pdf_for("10.5555/dup.1", TITLE)) if n == 1 else None
    res = rig.run([a.id, b.id], timeout_minutes=1)
    assert res.caught == 1 and res.unmatched_files == []
    got = rig.ctx.state.wanted_get(a.id)
    assert got and got.status == "downloaded"


def test_partial_suffixes_and_old_files_ignored(rig: Rig) -> None:
    w = rig.want(DOI)
    data = pdf_for(DOI)

    def script(n: int) -> None:
        if n == 1:
            rig.put("a.crdownload", data)
            rig.put("b.pdf.part", data)
            rig.put("c.tmp", data)
            old = rig.put("old.pdf", data)  # 修改时间远早于任务开始
            os.utime(old, (946684800, 946684800))

    rig.script = script
    res = rig.run([w.id], timeout_minutes=1)
    assert res.caught == 0 and res.unmatched_files == []  # 都被忽略，连 unmatched 也不进
    assert (rig.dl / "old.pdf").exists()


def test_oversized_file_ignored_with_warning(rig: Rig) -> None:
    set_acquire(rig.ctx, max_pdf_mb=1)
    w = rig.want(DOI)
    big = pdf_for(DOI) + b"0" * (1024 * 1024 + 5)
    rig.script = lambda n: rig.put("big.pdf", big) if n == 1 else None
    res = rig.run([w.id], timeout_minutes=1)
    assert res.caught == 0 and res.unmatched_files == []
    assert any("big.pdf" in x for x in res.warnings)


# ---- 超时、状态还原 ----


def test_timeout_restores_wanted_and_keeps_attempts(rig: Rig) -> None:
    w = rig.want(DOI)
    res = rig.run([w.id], timeout_minutes=1)
    assert res.left == 1 and res.items[0].status == "left"
    got = rig.ctx.state.wanted_get(w.id)
    assert got and got.status == "wanted" and got.attempts == 0 and got.detail is None
    # 一分钟，每 2 秒一轮
    assert 29 <= rig.sleeps <= 31


def test_timeout_restores_failed_as_failed(rig: Rig) -> None:
    w = rig.want(DOI)
    rig.ctx.state.wanted_update(
        w.id, status="failed", failure_reason="no_access", detail="403", attempts=2
    )
    res = rig.run([w.id], timeout_minutes=1)
    assert res.left == 1
    got = rig.ctx.state.wanted_get(w.id)
    assert got and (got.status, got.failure_reason, got.detail, got.attempts) == (
        "failed",
        "no_access",
        "403",
        2,
    )


def test_cancel_is_normal_end_and_keeps_caught(rig: Rig) -> None:
    a, b = (
        rig.want("10.5555/c.1", "Alpha Title For Cancel Test"),
        rig.want("10.5555/c.2", "Beta Title For Cancel Test"),
    )
    rig.script = lambda n: rig.put("a.pdf", pdf_for("10.5555/c.1", "Alpha")) if n == 1 else None

    class CancelAfterCatch(NullJob):
        def check_cancelled(self) -> None:
            if rig.ctx.state.wanted_get(a.id).status == "downloaded":  # type: ignore[union-attr]
                raise PaperNestError(ErrorCode.CANCELLED, "已取消")

    res = rig.run([a.id, b.id], job=CancelAfterCatch())
    assert (res.caught, res.left) == (1, 1)
    got_b = rig.ctx.state.wanted_get(b.id)
    assert got_b and got_b.status == "wanted"


# ---- 打开网址：滑动窗口与节奏 ----


def test_tabs_sliding_window_and_open_gap(rig: Rig) -> None:
    ws = [rig.want(f"10.5555/t.{i}", TITLES[i]) for i in range(4)]
    wrote_at: list[datetime] = []

    def script(n: int) -> None:
        if len(rig.opened) >= 2 and not wrote_at:
            rig.put("one.pdf", pdf_for("10.5555/t.0", TITLES[0]))
            wrote_at.append(rig.clock.now())

    rig.script = script
    res = rig.run([w.id for w in ws], tabs=2, timeout_minutes=1)
    assert res.caught == 1
    # 窗口 2：先开前两篇；接住第 0 篇后补开第 2 篇；第 3 篇要等再接住一篇才开
    assert rig.urls() == [f"https://doi.org/10.5555/t.{i}" for i in (0, 1, 2)]
    times = [t for _, t in rig.opened]
    assert (times[1] - times[0]).total_seconds() >= 3
    assert times[2] > wrote_at[0]
    # 没接住的三篇都放回 wanted
    assert sum(1 for w in ws if rig.ctx.state.wanted_get(w.id).status == "wanted") == 3  # type: ignore[union-attr]


def test_open_in_order_when_tabs_cover_all(rig: Rig) -> None:
    ws = [rig.want(f"10.5555/o.{i}", f"Title Number {i} For Open Order") for i in range(3)]
    res = rig.run([w.id for w in ws], tabs=5, timeout_minutes=1)
    assert rig.urls() == [f"https://doi.org/10.5555/o.{i}" for i in range(3)]
    assert res.caught == 0


# ---- 日限额不受影响、入库 ----


def test_assist_log_does_not_count_toward_institutional(rig: Rig) -> None:
    w = rig.want(DOI)
    rig.script = lambda n: rig.put("p.pdf", pdf_for(DOI)) if n == 1 else None
    rig.run([w.id])
    day = rig.clock.now().replace(hour=0, minute=0, second=0, microsecond=0)
    assert rig.ctx.state.acquire_count("assist", day) == 1
    assert rig.ctx.state.acquire_count("institutional", day) == 0
    assert rig.ctx.state.acquire_last_at("institutional") is None
    st = acquire_svc.acquire_status(rig.ctx, runtime=rig.runtime())
    assert st.today_institutional == 0


def test_ingest_ready_with_llm_only_the_subdir(rig: Rig) -> None:
    rig.ctx.llm = object()  # type: ignore[assignment]
    w = rig.want(DOI)
    rig.script = lambda n: rig.put("p.pdf", pdf_for(DOI)) if n == 1 else None
    res = rig.run([w.id])
    sub = rig.ctx.library.root / "inbox" / f"acquired-{rig.clock.now():%Y%m%d}"
    assert res.ingest_ready and res.ingest_sources == [str(sub)] and res.ingest_job_id is None


def test_ingest_hint_without_llm_and_no_ingest_flag(rig: Rig) -> None:
    w = rig.want(DOI)
    rig.script = lambda n: rig.put("p.pdf", pdf_for(DOI)) if n == 1 else None
    res = rig.run([w.id])
    assert not res.ingest_ready and "设置密钥" in (res.ingest_hint or "")
    rig.ctx.llm = object()  # type: ignore[assignment]
    w2 = rig.want("10.5555/as.2", "Second Distinct Title About Perovskite Stability Limits")
    rig.sleeps = 0
    rig.script = lambda n: rig.put("q.pdf", pdf_for("10.5555/as.2")) if n == 1 else None
    res2 = rig.run([w2.id], ingest_after=False)
    assert res2.caught == 1 and not res2.ingest_ready and res2.ingest_hint is None


# ---- 选篇、参数、目录 ----


def test_plan_skips_no_doi_and_non_actionable(rig: Rig) -> None:
    a = rig.want(DOI)
    nodoi = rig.want(None, "A Paper Without Any Identifier")
    done = rig.want("10.5555/as.9", "Already Dismissed One")
    rig.ctx.state.wanted_update(done.id, status="dismissed")
    plan = plan_assist(
        rig.ctx, AssistParams(wanted_ids=[a.id, nodoi.id, done.id], watch_dir=str(rig.dl))
    )
    assert [i.wanted_id for i in plan.items] == [a.id]
    assert plan.items[0].landing_url == f"https://doi.org/{DOI}"
    assert plan.watch_dir == str(rig.dl) and plan.warnings == []
    assert len(plan.skipped) == 2 and any(nodoi.id in s for s in plan.skipped)


def test_empty_ids_takes_wanted_with_doi_up_to_batch_limit(rig: Rig) -> None:
    set_acquire(rig.ctx, batch_limit=2)
    rig.want(None, "No Doi First")
    for i in range(3):
        rig.want(f"10.5555/b.{i}", f"Batch Paper {i} Unique Words {i}")
    expected = [w.id for w in rig.ctx.state.wanted_list(["wanted"]) if w.doi][:2]  # created_at 序
    plan = plan_assist(rig.ctx, AssistParams(watch_dir=str(rig.dl)))
    assert [i.wanted_id for i in plan.items] == expected and len(plan.skipped) == 1


def test_plan_and_status_carry_pacing_params(rig: Rig) -> None:
    set_acquire(rig.ctx, batch_limit=7, min_interval_seconds=33, daily_limit=50)
    plan = plan_assist(rig.ctx, AssistParams(watch_dir=str(rig.dl)))
    assert (plan.batch_limit, plan.min_interval_seconds, plan.today_remaining) == (7, 33, 50)
    st = acquire_svc.acquire_status(rig.ctx)
    assert (st.batch_limit, st.min_interval_seconds) == (7, 33)


def test_unknown_id_not_found(rig: Rig) -> None:
    with pytest.raises(PaperNestError) as ei:
        plan_assist(rig.ctx, AssistParams(wanted_ids=["w-nope"], watch_dir=str(rig.dl)))
    assert ei.value.code == ErrorCode.NOT_FOUND


def test_missing_watch_dir_invalid_argument(rig: Rig, tmp_path: Path) -> None:
    w = rig.want(DOI)
    params = AssistParams(wanted_ids=[w.id], watch_dir=str(tmp_path / "nope"))
    with pytest.raises(PaperNestError) as ei:
        run_assist(rig.ctx, params, NullJob(), runtime=rig.runtime())
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    got = rig.ctx.state.wanted_get(w.id)
    assert got and got.status == "wanted"  # 没动清单
    plan = plan_assist(rig.ctx, params)  # 预览只警告
    assert plan.warnings and "不存在" in plan.warnings[0]


@pytest.mark.parametrize(
    "kw", [{"tabs": 0}, {"tabs": 11}, {"timeout_minutes": 0}, {"timeout_minutes": 241}]
)
def test_param_ranges(kw: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        AssistParams(**kw)


def test_watch_dir_resolution_order(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from papernest.adapters import desktop
    from papernest.services.acquire_support import default_watch_dir

    monkeypatch.setattr(desktop, "downloads_dir", lambda: tmp_path / "home" / "Downloads")
    assert default_watch_dir(rig.ctx) == tmp_path / "home" / "Downloads"
    set_acquire(rig.ctx, watch_dir=str(tmp_path / "cfg"))
    assert default_watch_dir(rig.ctx) == tmp_path / "cfg"
    assert default_watch_dir(rig.ctx, str(tmp_path / "arg")) == tmp_path / "arg"


def test_acquire_status_reports_watch_dir(rig: Rig) -> None:
    set_acquire(rig.ctx, watch_dir=str(rig.dl))
    st = acquire_svc.acquire_status(rig.ctx)
    assert st.watch_dir == str(rig.dl) and st.watch_dir_exists is True
    set_acquire(rig.ctx, watch_dir=str(rig.dl / "gone"))
    assert acquire_svc.acquire_status(rig.ctx).watch_dir_exists is False


def test_nothing_to_do_returns_immediately(rig: Rig) -> None:
    res = rig.run([])
    assert res.items == [] and rig.sleeps == 0 and rig.opened == []
