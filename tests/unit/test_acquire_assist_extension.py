"""协助下载的扩展一侧（规格 8b 第 4 节、第 9.2 节）：处理器、闸门、审计行、与监视目录的配合。

用 `FakeReceiver` 直接调用处理器，不开端口、不触网。扩展的"请求"写成脚本步骤：每次 sleep 取
下一步执行（处理器内部等间隔时的 sleep 不再触发脚本）。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from papernest.adapters import secrets
from papernest.adapters.base import ClaimDecision
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import WantedItem
from papernest.services import acquire as acquire_svc
from papernest.services.acquire_assist import (
    WARN_NO_TOKEN,
    WARN_PORT_BUSY,
    AssistParams,
    AssistResult,
    plan_assist,
    run_assist,
)
from papernest.services.acquire_support import AcquireRuntime
from papernest.services.ingest import add_to_inbox
from papernest.services.jobs import JobHandle, NullJob
from tests.helpers.acquire_env import FakeClock, add_wanted, make_ctx, pdf_for, set_acquire
from tests.helpers.fake_receiver import FakeReceiver, Rejected

TOKEN = "tok-secret-123"
DOIS = ["10.5555/ext.1", "10.5555/ext.2", "10.5555/ext.3", "10.5555/ext.4"]
TITLES = [
    "Iridium Oxide Nanosheets For Proton Exchange Membrane Electrolysis",
    "Perovskite Solar Cells Operational Stability Under Humidity",
    "Graph Neural Networks Predicting Molecular Dipole Moments",
    "Zeolite Frameworks Selective Methanol Conversion Pathways",
]
HOST = "pubs.example.test"


class Rig:
    def __init__(self, lib: Path, tmp_path: Path, *, rand: float = 0.0) -> None:
        self.ctx = make_ctx(lib)
        self.dl = tmp_path / "downloads"
        self.dl.mkdir()
        self.clock = FakeClock(start=datetime.now(), rand=rand)
        self.rcv = FakeReceiver()
        self.steps: list[Callable[[], None]] = []
        self._in_step = False
        self.items: list[WantedItem] = []

    def want(self, n: int) -> WantedItem:
        w = add_wanted(self.ctx, DOIS[n], TITLES[n])
        self.items.append(w)
        return w

    def runtime(self) -> AcquireRuntime:
        def sleep(s: float) -> None:
            self.clock.sleep(s)
            if self._in_step or not self.steps:
                return
            step = self.steps.pop(0)
            self._in_step = True
            try:
                step()
            finally:
                self._in_step = False

        return AcquireRuntime(
            now=self.clock.now, sleep=sleep, random=lambda: self.clock.rand, open_url=lambda u: None
        )

    def run(
        self,
        ids: list[str] | None = None,
        *,
        token: str | None = TOKEN,
        receiver: FakeReceiver | None = None,
        job: JobHandle | None = None,
        **kw: Any,
    ) -> AssistResult:
        kw.setdefault("timeout_minutes", 1)
        params = AssistParams(
            wanted_ids=ids or [w.id for w in self.items], watch_dir=str(self.dl), **kw
        )
        return run_assist(
            self.ctx,
            params,
            job or NullJob(),
            runtime=self.runtime(),
            receiver=receiver or self.rcv,
            token=token,
        )

    def log_rows(self, route: str | None = None) -> list[dict[str, Any]]:
        c = self.ctx.state._connect()  # noqa: SLF001
        rows = [dict(r) for r in c.execute("SELECT * FROM acquire_log ORDER BY id")]
        return [r for r in rows if route is None or r["route"] == route]

    def inbox_pdfs(self) -> list[Path]:
        return sorted((self.ctx.library.root / "inbox").rglob("*.pdf"))


@pytest.fixture
def rig(small_lib_path: Path, tmp_path: Path) -> Rig:
    return Rig(small_lib_path, tmp_path)


def _pdf(n: int) -> bytes:
    return pdf_for(DOIS[n], TITLES[n])


# ---- 启动、未配对、端口占用 ----


def test_receiver_started_with_token_port_and_limit(rig: Rig) -> None:
    rig.want(0)
    seen: dict[str, Any] = {}

    def step() -> None:
        seen["session"] = rig.rcv.session()
        assert rig.rcv.running

    rig.steps = [step]
    res = rig.run(timeout_minutes=1)
    assert res.extension_used is True and res.left == 1
    assert rig.rcv.starts == 1 and rig.rcv.stops == 1 and not rig.rcv.running
    assert rig.rcv.token == TOKEN and rig.rcv.port == 47615
    assert rig.rcv.max_bytes == 100 * 1024 * 1024
    info = seen["session"]
    assert [(i.doi, i.state) for i in info.items] == [(DOIS[0], "pending")]
    assert info.challenge_wait_s == 300 and info.paused is None
    assert info.max_bytes == rig.rcv.max_bytes
    assert info.rules and set(info.rules[0]) == {
        "name",
        "hosts",
        "pdf_url_template",
        "prefer_template",
        "denied_markers",
        "login_markers",
    }


def test_unpaired_degrades_to_manual_only(rig: Rig) -> None:
    rig.want(0)
    res = rig.run(token=None)
    assert WARN_NO_TOKEN in res.warnings
    assert rig.rcv.starts == 0 and res.extension_used is False


def test_token_read_from_credential_store_by_default(rig: Rig) -> None:
    secrets.set_secret(secrets.EXTENSION_TOKEN_NAME, "from-keyring")
    rig.want(0)
    res = rig.run(token=None)
    assert rig.rcv.token == "from-keyring" and res.extension_used


def test_no_extension_param_skips_receiver_without_warning(rig: Rig) -> None:
    rig.want(0)
    res = rig.run(extension=False)
    assert rig.rcv.starts == 0 and res.warnings == [] and not res.extension_used


def test_port_busy_warns_and_watch_still_works(rig: Rig) -> None:
    w = rig.want(0)
    busy = FakeReceiver(port_busy=True)
    rig.steps = [lambda: (rig.dl / "a.pdf").write_bytes(_pdf(0))]
    res = rig.run(receiver=busy)
    assert WARN_PORT_BUSY in res.warnings and res.extension_used is False
    assert res.items[0].status == "caught" and res.items[0].via == "watch"
    assert rig.ctx.state.wanted_get(w.id).status == "downloaded"  # type: ignore[union-attr]
    assert busy.stops == 1


def test_plan_reports_extension_state(rig: Rig) -> None:
    rig.want(0)
    params = AssistParams(watch_dir=str(rig.dl))
    assert plan_assist(rig.ctx, params).extension == "unpaired"
    secrets.set_secret(secrets.EXTENSION_TOKEN_NAME, "x")
    assert plan_assist(rig.ctx, params).extension == "ready"
    off = AssistParams(watch_dir=str(rig.dl), extension=False)
    assert plan_assist(rig.ctx, off).extension == "disabled"
    assert AssistParams().extension is True


# ---- claim 闸门 ----


def test_claim_interval_plus_jitter_waits_and_spaces_rows(
    small_lib_path: Path, tmp_path: Path
) -> None:
    rig = Rig(small_lib_path, tmp_path, rand=0.5)  # 抖动 = 10 * 0.5 = 5 秒
    rig.want(0)
    rig.want(1)
    marks: dict[str, Any] = {}

    def first() -> None:
        marks["d1"] = rig.rcv.claim(DOIS[0])
        marks["t1"] = rig.clock.now()
        rig.rcv.deliver(DOIS[0], _pdf(0))

    def second() -> None:
        marks["d2"] = rig.rcv.claim(DOIS[1])
        marks["t2"] = rig.clock.now()

    rig.steps = [first, second]
    rig.run()
    assert marks["d1"].go and marks["d2"].go
    assert (marks["t2"] - marks["t1"]).total_seconds() >= 25
    a, b = rig.log_rows("extension")
    gap = datetime.fromisoformat(b["at"]) - datetime.fromisoformat(a["at"])
    assert gap >= timedelta(seconds=25)


def test_claim_interval_longer_than_wait_returns_retry_after(rig: Rig) -> None:
    set_acquire(rig.ctx, min_interval_seconds=300, jitter_seconds=0)
    rig.want(0)
    rig.want(1)
    got: list[ClaimDecision] = []
    rig.steps = [
        lambda: got.append(rig.rcv.claim(DOIS[0])),
        lambda: got.append(rig.rcv.claim(DOIS[1])),
    ]
    rig.run()
    assert got[0].go
    assert not got[1].go and got[1].stop is None
    assert got[1].retry_after_s is not None and 60 < got[1].retry_after_s <= 301
    assert len(rig.log_rows("extension")) == 1  # 没放行就不写行


def test_claim_daily_limit_counts_institutional_rows(rig: Rig) -> None:
    set_acquire(rig.ctx, daily_limit=2)
    for _ in range(2):
        rig.ctx.state.acquire_log_add(
            route="institutional", method="meta", outcome="ok", host="x.test", at=rig.clock.now()
        )
    rig.want(0)
    got: list[ClaimDecision] = []
    rig.steps = [lambda: got.append(rig.rcv.claim(DOIS[0]))]
    res = rig.run()
    assert got[0].stop == "quota" and not got[0].go
    assert rig.log_rows("extension") == []
    assert res.left == 1 and any("额度" in w for w in res.warnings)


def test_claim_batch_limit(rig: Rig) -> None:
    set_acquire(rig.ctx, batch_limit=1, min_interval_seconds=1, jitter_seconds=0)
    rig.want(0)
    rig.want(1)
    got: list[ClaimDecision] = []

    def first() -> None:
        got.append(rig.rcv.claim(DOIS[0]))
        rig.rcv.deliver(DOIS[0], _pdf(0))

    rig.steps = [first, lambda: got.append(rig.rcv.claim(DOIS[1]))]
    res = rig.run()
    assert got[0].go and got[1].stop == "quota"
    assert res.caught == 1 and res.left == 1 and any("上限" in w for w in res.warnings)


def test_claim_per_host_hourly_limit_returns_retry_after(rig: Rig) -> None:
    set_acquire(rig.ctx, per_host_hourly_limit=1, min_interval_seconds=1, jitter_seconds=0)
    rig.ctx.state.acquire_log_add(
        route="institutional", method="meta", outcome="ok", host=HOST, at=rig.clock.now()
    )
    rig.want(0)
    rig.want(1)
    got: list[ClaimDecision] = []
    rig.steps = [
        lambda: got.append(rig.rcv.claim(DOIS[0], HOST)),
        lambda: got.append(rig.rcv.claim(DOIS[1], "other.example.test")),
    ]
    rig.run()
    assert not got[0].go and got[0].retry_after_s is not None and got[0].retry_after_s >= 60
    assert got[1].go  # 别的主机不受影响


def test_claim_twice_and_deliver_without_claim_refused(rig: Rig) -> None:
    rig.want(0)
    out: dict[str, Any] = {}

    def step() -> None:
        assert rig.rcv.claim(DOIS[0]).go
        with pytest.raises(Rejected) as e:
            rig.rcv.claim(DOIS[0])
        out["status"] = e.value.status
        h = rig.rcv.handler
        assert h is not None
        assert h.claim(DOIS[0], HOST).stop == "not_in_session"  # 处理器自己也不放行第二次
        assert h.claim("10.5555/unknown", HOST).stop == "not_in_session"

    rig.steps = [step]
    rig.run()
    assert out["status"] == 409
    assert len(rig.log_rows("extension")) == 1  # 每次 claim 恰好一行


def test_deliver_requires_claimed_state(rig: Rig) -> None:
    rig.want(0)
    errors: list[Exception] = []

    def step() -> None:
        h = rig.rcv.handler
        assert h is not None
        from papernest.adapters.base import ExtDelivery

        for doi in (DOIS[0], "10.5555/unknown"):
            with pytest.raises(PaperNestError) as e:
                h.deliver(doi, ExtDelivery(method="meta", host=HOST), _pdf(0))
            errors.append(e.value)

    rig.steps = [step]
    rig.run()
    assert len(errors) == 2


def test_claim_after_session_closed(rig: Rig) -> None:
    rig.want(0)
    rig.run()
    h = rig.rcv.handler
    assert h is not None
    assert h.claim(DOIS[0], HOST).stop == "session_closed"


# ---- 审计行：每次 claim 恰好一行 ----


def test_one_row_per_claim_updated_in_place(rig: Rig) -> None:
    set_acquire(rig.ctx, min_interval_seconds=1, jitter_seconds=0)
    w0, w1 = rig.want(0), rig.want(1)

    def first() -> None:
        assert rig.rcv.claim(DOIS[0], HOST).go
        mid = rig.log_rows("extension")
        assert len(mid) == 1 and mid[0]["outcome"] == "network"  # 先写一行，崩溃也计入限额
        rig.rcv.report(DOIS[0], "not_pdf", method="meta", http_status=200, detail="不是 PDF")

    def second() -> None:
        assert rig.rcv.claim(DOIS[1], HOST).go
        assert rig.rcv.deliver(DOIS[1], _pdf(1), method="template").result == "caught"

    rig.steps = [first, second]
    rig.run()
    a, b = rig.log_rows("extension")
    assert (a["wanted_id"], a["outcome"], a["method"], a["http_status"]) == (
        w0.id,
        "not_pdf",
        "meta",
        200,
    )
    assert (b["wanted_id"], b["outcome"], b["method"], b["host"]) == (
        w1.id,
        "ok",
        "template",
        HOST,
    )
    assert b["bytes"] == len(_pdf(1)) and b["route"] == "extension"
    assert rig.log_rows("assist") == []  # 扩展路径不另写 assist 行


# ---- report ----


@pytest.mark.parametrize("outcome", ["challenge", "login_required"])
def test_challenge_or_login_pauses_whole_batch(rig: Rig, outcome: str) -> None:
    set_acquire(rig.ctx, min_interval_seconds=1, jitter_seconds=0)
    w0 = rig.want(0)
    rig.want(1)
    after: list[ClaimDecision] = []
    infos: list[Any] = []

    def first() -> None:
        assert rig.rcv.claim(DOIS[0], HOST).go
        rig.rcv.report(DOIS[0], outcome, host=HOST)  # type: ignore[arg-type]
        infos.append(rig.rcv.session())
        after.append(rig.rcv.claim(DOIS[1], HOST))

    rig.steps = [first]
    res = rig.run()
    assert after[0].go is False and after[0].stop == outcome
    assert infos[0].paused.reason == outcome and infos[0].paused.hint
    assert res.paused is not None and res.paused.reason == outcome
    assert res.paused.at_wanted_id == w0.id and "Edge" in res.paused.hint
    got = rig.ctx.state.wanted_get(w0.id)
    assert got and got.attempts == 1 and got.failure_reason == outcome
    assert len(rig.log_rows("extension")) == 1
    assert rig.log_rows("extension")[0]["outcome"] == outcome


def test_three_consecutive_failures_pause(rig: Rig) -> None:
    set_acquire(rig.ctx, min_interval_seconds=1, jitter_seconds=0)
    for n in range(4):
        rig.want(n)
    last: list[ClaimDecision] = []

    def fail(n: int) -> Callable[[], None]:
        def step() -> None:
            assert rig.rcv.claim(DOIS[n], HOST).go
            rig.rcv.report(DOIS[n], "not_pdf", method="meta", host=HOST)

        return step

    rig.steps = [fail(0), fail(1), fail(2), lambda: last.append(rig.rcv.claim(DOIS[3], HOST))]
    res = rig.run()
    assert last[0].stop == "consecutive_failures"
    assert res.paused is not None and res.paused.reason == "consecutive_failures"
    assert res.paused.at_wanted_id == rig.items[2].id


def test_success_resets_failure_streak(rig: Rig) -> None:
    set_acquire(rig.ctx, min_interval_seconds=1, jitter_seconds=0)
    for n in range(4):
        rig.want(n)

    def fail(n: int) -> Callable[[], None]:
        def step() -> None:
            assert rig.rcv.claim(DOIS[n], HOST).go
            rig.rcv.report(DOIS[n], "not_pdf", host=HOST)

        return step

    def ok() -> None:
        assert rig.rcv.claim(DOIS[2], HOST).go
        rig.rcv.deliver(DOIS[2], _pdf(2))

    last: list[ClaimDecision] = []
    rig.steps = [fail(0), fail(1), ok, lambda: last.append(rig.rcv.claim(DOIS[3], HOST))]
    res = rig.run()
    assert last[0].go and res.paused is None


def test_report_before_claim_writes_no_log_and_counts_no_quota(rig: Rig) -> None:
    w = rig.want(0)
    states: list[str] = []

    def step() -> None:
        rig.rcv.report(DOIS[0], "no_pdf_link", host=HOST, detail="页面没有 PDF 地址")
        states.append(rig.rcv.session().items[0].state)

    rig.steps = [step]
    res = rig.run()
    assert rig.log_rows() == []  # 没发出 PDF 请求：不写行、不计额度
    assert states == ["pending"]
    got = rig.ctx.state.wanted_get(w.id)
    assert got and got.attempts == 1 and got.failure_reason == "no_pdf_link"
    assert res.paused is None and res.left == 1
    day = rig.clock.now().replace(hour=0, minute=0, second=0)
    assert rig.ctx.state.acquire_count(("institutional", "extension"), day) == 0


def test_report_before_claim_login_required_pauses_without_log(rig: Rig) -> None:
    set_acquire(rig.ctx, min_interval_seconds=1, jitter_seconds=0)
    rig.want(0)
    rig.want(1)
    after: list[ClaimDecision] = []

    def step() -> None:
        rig.rcv.report(DOIS[0], "login_required", host=HOST)
        after.append(rig.rcv.claim(DOIS[1], HOST))

    rig.steps = [step]
    res = rig.run()
    assert after[0].stop == "login_required"
    assert res.paused is not None and res.paused.reason == "login_required"
    assert rig.log_rows() == []


def test_pre_claim_failures_count_toward_consecutive_pause(rig: Rig) -> None:
    for n in range(4):
        rig.want(n)
    last: list[ClaimDecision] = []

    def reports() -> None:
        for n in range(3):
            rig.rcv.report(DOIS[n], "no_access", host=HOST)
        last.append(rig.rcv.claim(DOIS[3], HOST))

    rig.steps = [reports]
    res = rig.run()
    assert last[0].stop == "consecutive_failures" and res.paused is not None
    assert rig.log_rows() == []


def test_detail_has_no_token_or_query_string(rig: Rig) -> None:
    rig.want(0)

    def step() -> None:
        assert rig.rcv.claim(DOIS[0], HOST).go
        rig.rcv.report(
            DOIS[0],
            "network",
            detail=f"失败 https://{HOST}/doi/pdf/x?sid=abc123&k=1 令牌 {TOKEN}" + "。" * 300,
        )

    rig.steps = [step]
    rig.run()
    (row,) = rig.log_rows("extension")
    detail = row["detail"]
    assert "sid=abc123" not in detail and TOKEN not in detail and "?" not in detail
    assert f"{HOST}/doi/pdf/x" in detail and len(detail) <= 200
    assert all(TOKEN not in str(v) for r in rig.log_rows() for v in r.values())


# ---- deliver ----


def test_deliver_ok_goes_to_inbox_subdir(rig: Rig) -> None:
    w = rig.want(0)
    outs: list[str] = []

    def step() -> None:
        assert rig.rcv.claim(DOIS[0], HOST).go
        outs.append(rig.rcv.deliver(DOIS[0], _pdf(0), method="template").result)

    rig.steps = [step]
    res = rig.run()
    assert outs == ["caught"] and res.caught == 1 and res.left == 0
    item = res.items[0]
    assert item.status == "caught" and item.via == "extension" and item.file is None
    assert item.inbox_path and item.inbox_path.startswith("inbox/acquired-")
    got = rig.ctx.state.wanted_get(w.id)
    assert got and got.status == "downloaded" and got.sha256 and got.attempts == 1
    assert got.inbox_path == item.inbox_path
    assert (rig.ctx.library.root / item.inbox_path).read_bytes() == _pdf(0)
    (row,) = rig.log_rows()
    assert (row["route"], row["outcome"], row["method"]) == ("extension", "ok", "template")
    assert res.ingest_hint  # 没有 LLM：提示设置密钥


def test_deliver_mismatch_not_written_and_counts_failure(rig: Rig) -> None:
    w = rig.want(0)
    outs: list[str] = []
    wrong = pdf_for("10.5555/other", "Completely Unrelated Study Of Migratory Birds In Spring")

    def step() -> None:
        assert rig.rcv.claim(DOIS[0], HOST).go
        outs.append(rig.rcv.deliver(DOIS[0], wrong).result)

    rig.steps = [step]
    res = rig.run()
    assert outs == ["mismatch"] and res.caught == 0
    assert rig.inbox_pdfs() == []  # 字节丢弃，不落盘
    (row,) = rig.log_rows()
    assert row["outcome"] == "mismatch" and row["bytes"] == len(wrong)
    got = rig.ctx.state.wanted_get(w.id)
    assert got and got.attempts == 1 and got.failure_reason == "mismatch"
    assert got.status == "wanted"


def test_deliver_duplicate_counts_as_caught(rig: Rig) -> None:
    w = rig.want(0)
    data = _pdf(0)
    existing = add_to_inbox(rig.ctx, "already.pdf", data, subdir="earlier")
    outs: list[str] = []

    def step() -> None:
        assert rig.rcv.claim(DOIS[0], HOST).go
        outs.append(rig.rcv.deliver(DOIS[0], data).result)

    rig.steps = [step]
    res = rig.run()
    assert outs == ["duplicate"] and res.caught == 1
    got = rig.ctx.state.wanted_get(w.id)
    assert got and got.status == "downloaded"
    assert got.inbox_path == existing.relative_to(rig.ctx.library.root).as_posix()
    assert len(rig.inbox_pdfs()) == 1


# ---- 与监视目录的配合 ----


def test_extension_and_watch_catch_same_paper_once(rig: Rig) -> None:
    set_acquire(rig.ctx, min_interval_seconds=1, jitter_seconds=0)
    rig.want(0)
    rig.want(1)

    def step() -> None:
        assert rig.rcv.claim(DOIS[0], HOST).go
        rig.rcv.deliver(DOIS[0], _pdf(0))
        (rig.dl / "same.pdf").write_bytes(_pdf(0))  # 用户又手动下了同一篇

    rig.steps = [step]
    res = rig.run()
    assert res.caught == 1 and res.left == 1
    assert [i.via for i in res.items if i.status == "caught"] == ["extension"]
    assert rig.log_rows("assist") == [] and len(rig.log_rows("extension")) == 1
    assert "same.pdf" in res.unmatched_files  # 清单里已没有它的位置：原样不动
    assert (rig.dl / "same.pdf").exists()


def test_watch_catches_paper_while_extension_idle(rig: Rig) -> None:
    rig.want(0)
    rig.steps = [lambda: (rig.dl / "m.pdf").write_bytes(_pdf(0))]
    res = rig.run()
    assert res.items[0].via == "watch" and res.items[0].file == "m.pdf"
    assert len(rig.log_rows("assist")) == 1 and rig.log_rows("extension") == []
    assert res.extension_used is True


def test_handoff_then_watch_catches_from_papernest_subfolder(rig: Rig) -> None:
    w = rig.want(0)
    sub = rig.dl / "PaperNest"

    def hand_off() -> None:
        assert rig.rcv.claim(DOIS[0], HOST).go
        rig.rcv.report(DOIS[0], "handoff", method="meta", host=HOST)
        assert rig.rcv.session().items[0].state == "done"
        sub.mkdir()
        (sub / "10.5555_ext.1.pdf").write_bytes(_pdf(0))

    rig.steps = [hand_off]
    res = rig.run()
    # 扩展交给浏览器下载、在 PaperNest/ 里接住：算扩展取到的，记在 claim 那一行（8b ★ 验收改）
    assert res.caught == 1 and res.items[0].via == "extension"
    assert res.items[0].file == "10.5555_ext.1.pdf"
    (row,) = rig.log_rows("extension")
    assert row["outcome"] == "ok" and row["method"] == "meta" and row["bytes"] == len(_pdf(0))
    assert rig.log_rows("assist") == []
    got = rig.ctx.state.wanted_get(w.id)
    assert got and got.status == "downloaded"
    assert got.failure_reason is None  # handoff 不算失败
    assert (sub / "10.5555_ext.1.pdf").exists()
    assert res.paused is None


def test_handoff_file_outside_papernest_subfolder_counts_as_user(rig: Rig) -> None:
    # 交给浏览器之后，用户自己另存到下载目录本身：照旧按监视目录（用户）记，扩展那行保持 handoff
    rig.want(0)

    def hand_off() -> None:
        assert rig.rcv.claim(DOIS[0], HOST).go
        rig.rcv.report(DOIS[0], "handoff", method="template", host=HOST)
        (rig.dl / "saved.pdf").write_bytes(_pdf(0))

    rig.steps = [hand_off]
    res = rig.run()
    assert res.caught == 1 and res.items[0].via == "watch"
    (row,) = rig.log_rows("extension")
    assert row["outcome"] == "handoff"
    assert len(rig.log_rows("assist")) == 1


def test_papernest_subfolder_is_not_recursive(rig: Rig) -> None:
    rig.want(0)
    deep = rig.dl / "PaperNest" / "deeper"

    def step() -> None:
        deep.mkdir(parents=True)
        (deep / "x.pdf").write_bytes(_pdf(0))

    rig.steps = [step]
    res = rig.run()
    assert res.caught == 0 and res.unmatched_files == []  # 不递归其他子目录


# ---- 结束 ----


def test_claimed_but_undelivered_is_released_and_row_kept(rig: Rig) -> None:
    w = rig.want(0)
    rig.steps = [lambda: rig.rcv.claim(DOIS[0], HOST)]
    res = rig.run()
    assert res.left == 1 and res.items[0].status == "left"
    assert rig.rcv.stops == 1
    got = rig.ctx.state.wanted_get(w.id)
    assert got and got.status == "wanted"  # 放回清单
    (row,) = rig.log_rows("extension")
    assert row["outcome"] == "network"  # 请求可能已经发出：行保留、计入额度


def test_receiver_stopped_on_exception(rig: Rig) -> None:
    rig.want(0)

    def boom() -> None:
        raise PaperNestError(ErrorCode.INTERNAL, "x")

    rig.steps = [boom]
    with pytest.raises(PaperNestError):
        rig.run()
    assert rig.rcv.stops == 1 and not rig.rcv.running


# ---- State 与闸门口径 ----


def test_state_counts_multiple_routes_and_updates(rig: Rig) -> None:
    st = rig.ctx.state
    now = rig.clock.now()
    st.acquire_log_add(route="institutional", method="meta", outcome="ok", host="a.test", at=now)
    row = st.acquire_log_add(
        route="extension", method="meta", outcome="network", host="a.test", at=now
    )
    st.acquire_log_add(route="oa", method="direct", outcome="ok", host="a.test", at=now)
    day = now.replace(hour=0, minute=0, second=0)
    assert st.acquire_count("institutional", day) == 1
    assert st.acquire_count(("institutional", "extension"), day) == 2
    assert st.acquire_count(("institutional", "extension"), day, "a.test") == 2
    assert st.acquire_count(("institutional", "extension"), day, "b.test") == 0
    assert st.acquire_last_at("extension") is not None
    assert st.acquire_last_at(("institutional", "extension")) is not None
    upd = st.acquire_log_update(row.id, outcome="handoff", method="template", bytes=3, detail="d")
    assert (upd.outcome, upd.method, upd.bytes, upd.detail) == ("handoff", "template", 3, "d")
    with pytest.raises(PaperNestError):
        st.acquire_log_update(99999, outcome="ok")
    with pytest.raises(PaperNestError):
        st.acquire_log_update(row.id, outcome="bogus")  # type: ignore[arg-type]
    with pytest.raises(PaperNestError):
        st.acquire_log_update(row.id, outcome="ok", method="bogus")  # type: ignore[arg-type]


def test_institutional_gate_counts_extension_rows(rig: Rig) -> None:
    rig.ctx.state.acquire_log_add(
        route="extension", method="meta", outcome="ok", host="a.test", at=rig.clock.now()
    )
    add_wanted(rig.ctx, "10.5555/gate.1", "Gate Title")
    plan = acquire_svc.plan_acquire(
        rig.ctx, acquire_svc.AcquireParams(routes=["oa"]), runtime=rig.clock.runtime()
    )
    assert plan.institutional_today == 1
    st = acquire_svc.acquire_status(rig.ctx, runtime=rig.clock.runtime())
    assert st.today_institutional == 1 and st.extension_paired is False
    assert st.extension_port == 47615
