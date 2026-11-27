"""state 的 job_*、台账占用、抽取缓存（规格 05 第 2.1、3.4、0.1 节）。"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import Library
from papernest.core.state import State

SHA = "a" * 64


@pytest.fixture
def state(tmp_path: Path) -> State:
    lib = Library.create(tmp_path / "lib", "t")
    s = State(lib)
    yield s
    s.close()


def _age(state: State, job_id: str, seconds: int) -> None:
    old = (datetime.now() - timedelta(seconds=seconds)).replace(microsecond=0).isoformat()
    # 终态之前直接改心跳列（伪造"进程已死"）
    state.job_update(job_id, heartbeat_at=old)


def _running_job(state: State) -> str:
    job = state.job_create("ingest", {})
    state.job_update(job.id, status="running")
    return job.id


# ---- jobs ----


def test_job_lifecycle_and_roundtrip(state: State) -> None:
    job = state.job_create("demo", {"a": 1, "p": "x"})
    assert job.status == "queued" and job.params == {"a": 1, "p": "x"}
    assert len(job.id) == 32 and job.heartbeat_at is not None
    state.job_update(job.id, status="running")
    running = state.job_get(job.id)
    assert running is not None and running.started_at is not None
    state.job_update(job.id, progress_done=3, progress_total=9, message="第三篇")
    state.job_update(job.id, status="succeeded", result={"ok": True})
    done = state.job_get(job.id)
    assert done is not None
    assert (done.progress_done, done.progress_total, done.message) == (3, 9, "第三篇")
    assert done.result == {"ok": True} and done.finished_at is not None
    assert state.job_get("nope") is None


def test_job_failed_error_roundtrip(state: State) -> None:
    job = state.job_create("demo", {})
    state.job_update(job.id, status="running")
    err = {"code": "external_service", "message": "挂了", "details": {"n": 1}}
    state.job_update(job.id, status="failed", error=err)
    got = state.job_get(job.id)
    assert got is not None and got.error == err and got.result is None


@pytest.mark.parametrize(
    ("path", "bad"),
    [
        (["queued"], "succeeded"),
        (["queued"], "failed"),
        (["queued"], "interrupted"),
        (["queued", "running"], "interrupted"),
        (["queued", "running"], "queued"),
    ],
)
def test_job_illegal_transitions(state: State, path: list[str], bad: str) -> None:
    job = state.job_create("demo", {})
    for st in path[1:]:
        state.job_update(job.id, status=st)
    with pytest.raises(PaperNestError) as ei:
        state.job_update(job.id, status=bad)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_job_queued_can_be_cancelled(state: State) -> None:
    job = state.job_create("demo", {})
    state.job_update(job.id, status="cancelled")
    got = state.job_get(job.id)
    assert got is not None and got.status == "cancelled" and got.finished_at is not None


@pytest.mark.parametrize("final", ["succeeded", "failed", "cancelled"])
def test_job_terminal_is_final(state: State, final: str) -> None:
    job = state.job_create("demo", {})
    state.job_update(job.id, status="running")
    state.job_update(job.id, status=final)
    for fields in ({"status": "running"}, {"message": "x"}, {"status": final}):
        with pytest.raises(PaperNestError) as ei:
            state.job_update(job.id, **fields)
        assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_job_update_rejects_unknown_columns_and_missing_job(state: State) -> None:
    job = state.job_create("demo", {})
    for col in ("id", "kind", "params", "params_json", "created_at", "nope"):
        with pytest.raises(PaperNestError) as ei:
            state.job_update(job.id, **{col: "x"})
        assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError) as ei2:
        state.job_update("missing", message="x")
    assert ei2.value.code == ErrorCode.JOB_NOT_FOUND


def test_job_list_filters_and_order(state: State) -> None:
    a = state.job_create("ingest", {})
    b = state.job_create("enrich", {})
    c = state.job_create("ingest", {})
    state.job_update(a.id, status="running")
    assert [j.id for j in state.job_list()] == [c.id, b.id, a.id]
    assert [j.id for j in state.job_list(kind="ingest")] == [c.id, a.id]
    assert [j.id for j in state.job_list(status="running")] == [a.id]
    assert len(state.job_list(limit=2)) == 2


def test_job_logs_seq_and_after(state: State) -> None:
    job = state.job_create("demo", {})
    other = state.job_create("demo", {})
    for t in ("一", "二", "三"):
        state.job_log(job.id, t)
    state.job_log(other.id, "别的")
    logs = state.job_logs(job.id)
    assert [(line.seq, line.text) for line in logs] == [(1, "一"), (2, "二"), (3, "三")]
    assert [line.text for line in state.job_logs(job.id, after_seq=2)] == ["三"]
    assert [line.seq for line in state.job_logs(other.id)] == [1]


def test_heartbeat_refreshes_and_ignores_finished(state: State) -> None:
    job = state.job_create("demo", {})
    state.job_update(job.id, status="running")
    _age(state, job.id, 500)
    state.job_heartbeat(job.id)
    got = state.job_get(job.id)
    assert got is not None and got.heartbeat_at is not None
    assert (datetime.now() - datetime.fromisoformat(got.heartbeat_at)).total_seconds() < 5
    state.job_update(job.id, status="succeeded")
    state.job_heartbeat(job.id)  # 终态后静默忽略


def test_mark_stale_jobs_interrupted(state: State) -> None:
    fresh = _running_job(state)
    stale = _running_job(state)
    _age(state, stale, 120)
    stale_queued = state.job_create("demo", {}).id
    _age(state, stale_queued, 120)
    done = _running_job(state)
    _age(state, done, 500)
    state.job_update(done, status="succeeded")

    marked = state.mark_stale_jobs_interrupted()
    assert sorted(marked) == sorted([stale, stale_queued])
    for jid, st in (
        (fresh, "running"),
        (stale, "interrupted"),
        (stale_queued, "interrupted"),
        (done, "succeeded"),
    ):
        got = state.job_get(jid)
        assert got is not None and got.status == st
    again = state.job_get(stale)
    assert again is not None and again.finished_at is not None
    assert state.mark_stale_jobs_interrupted() == []
    assert state.mark_stale_jobs_interrupted(stale_after=timedelta(seconds=-5)) == [fresh]


# ---- ledger 占用 ----


def test_ledger_claim_fresh_and_blocked_by_live_claim(state: State) -> None:
    j1, j2 = _running_job(state), _running_job(state)
    assert state.ledger_claim(SHA, "a.pdf", j1) is True
    row = state.ledger_get(SHA)
    assert row is not None and row.outcome == "in_progress" and row.detail == j1
    assert state.ledger_claim(SHA, "a.pdf", j2) is False
    assert state.ledger_claim(SHA, "a.pdf", j1) is False
    assert state.ledger_is_claimed(SHA) is True


@pytest.mark.parametrize("outcome", ["error", "skipped"])
def test_ledger_claim_takes_over_error_and_skipped(state: State, outcome: str) -> None:
    state.ledger_put(SHA, "a.pdf", outcome)  # type: ignore[arg-type]
    assert state.ledger_claim(SHA, "b.pdf", _running_job(state)) is True


@pytest.mark.parametrize("outcome", ["ingested", "duplicate", "excluded", "pending_review"])
def test_ledger_claim_refuses_final_outcomes(state: State, outcome: str) -> None:
    state.ledger_put(SHA, "a.pdf", outcome, citekey="ck")  # type: ignore[arg-type]
    assert state.ledger_claim(SHA, "a.pdf", _running_job(state)) is False
    row = state.ledger_get(SHA)
    assert row is not None and row.outcome == outcome and row.citekey == "ck"


def test_ledger_claim_takes_over_stale_claims(state: State) -> None:
    old = _running_job(state)
    assert state.ledger_claim(SHA, "a.pdf", old)
    new = _running_job(state)
    _age(state, old, 120)  # 心跳过期
    assert state.ledger_is_claimed(SHA) is False
    assert state.ledger_claim(SHA, "a.pdf", new) is True
    # 占用它的任务已结束
    sha2 = "b" * 64
    done = _running_job(state)
    assert state.ledger_claim(sha2, "b.pdf", done)
    state.job_update(done, status="failed")
    assert state.ledger_claim(sha2, "b.pdf", new) is True
    # 占用它的任务不存在
    sha3 = "c" * 64
    state.ledger_put(sha3, "c.pdf", "in_progress", detail="ghost")
    assert state.ledger_claim(sha3, "c.pdf", new) is True


def test_ledger_release_only_deletes_own_in_progress_row(state: State) -> None:
    j1, j2 = _running_job(state), _running_job(state)
    assert state.ledger_claim(SHA, "a.pdf", j1)
    state.ledger_release(SHA, j2)  # 不是它占用的
    assert state.ledger_get(SHA) is not None
    state.ledger_release(SHA, j1)
    assert state.ledger_get(SHA) is None
    # 已变成终态的行不删
    state.ledger_put(SHA, "a.pdf", "ingested", citekey="ck")
    state.ledger_release(SHA, j1)
    assert state.ledger_get(SHA) is not None
    state.ledger_release("f" * 64, j1)  # 无行也不报错


def test_ledger_release_does_not_restore_old_row(state: State) -> None:
    state.ledger_put(SHA, "a.pdf", "error", detail="llm_output_invalid")
    j = _running_job(state)
    assert state.ledger_claim(SHA, "a.pdf", j)
    state.ledger_release(SHA, j)
    assert state.ledger_get(SHA) is None


def test_ledger_claim_concurrent_connections_only_one_wins(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    states = [State(lib) for _ in range(6)]
    try:
        job_ids = [_running_job(s) for s in states]
        barrier = threading.Barrier(len(states))
        wins: list[bool] = []

        def go(s: State, jid: str) -> None:
            barrier.wait()
            wins.append(s.ledger_claim(SHA, "same.pdf", jid))

        threads = [
            threading.Thread(target=go, args=(s, j)) for s, j in zip(states, job_ids, strict=True)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert wins.count(True) == 1 and len(wins) == len(states)
        row = states[0].ledger_get(SHA)
        assert row is not None and row.detail in job_ids
    finally:
        for s in states:
            s.close()


def test_ledger_claim_different_files_both_succeed_concurrently(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    a, b = State(lib), State(lib)
    try:
        ja, jb = _running_job(a), _running_job(b)
        out: dict[str, bool] = {}
        ts = [
            threading.Thread(
                target=lambda: out.__setitem__("a", a.ledger_claim("1" * 64, "a", ja))
            ),
            threading.Thread(
                target=lambda: out.__setitem__("b", b.ledger_claim("2" * 64, "b", jb))
            ),
        ]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        assert out == {"a": True, "b": True}
    finally:
        a.close()
        b.close()


# ---- extract_cache ----


def test_extract_cache_roundtrip_overwrite_and_keying(state: State) -> None:
    assert state.extract_cache_get(SHA, "v1", "m") is None
    state.extract_cache_put(SHA, "v1", "m", {"title": "中文标题", "n": [1, 2]})
    assert state.extract_cache_get(SHA, "v1", "m") == {"title": "中文标题", "n": [1, 2]}
    assert state.extract_cache_get(SHA, "v2", "m") is None
    assert state.extract_cache_get(SHA, "v1", "other") is None
    assert state.extract_cache_get("b" * 64, "v1", "m") is None
    state.extract_cache_put(SHA, "v1", "m", {"title": "新"})
    assert state.extract_cache_get(SHA, "v1", "m") == {"title": "新"}


def test_ledger_delete_removes_any_row_and_tolerates_missing(state: State) -> None:
    state.ledger_put("a" * 64, "x.pdf", "pending_review")
    state.ledger_delete("a" * 64)
    assert state.ledger_get("a" * 64) is None
    state.ledger_delete("a" * 64)  # 没有该行也不报错


@pytest.mark.parametrize("final", ["succeeded", "failed", "cancelled"])
def test_terminal_state_clears_cancel_marker(state: State, final: str) -> None:
    job_id = _running_job(state)
    other = _running_job(state)
    state.job_request_cancel(job_id)
    state.job_request_cancel(other)
    assert state.job_cancel_requested(job_id)
    state.job_update(job_id, status=final)
    assert not state.job_cancel_requested(job_id)
    assert state.job_cancel_requested(other)  # 别的任务的标记不受影响


def test_stale_interrupt_clears_cancel_marker(state: State) -> None:
    job_id = _running_job(state)
    state.job_request_cancel(job_id)
    _age(state, job_id, 120)
    assert state.mark_stale_jobs_interrupted() == [job_id]
    assert not state.job_cancel_requested(job_id)
