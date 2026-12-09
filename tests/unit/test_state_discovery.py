"""state.db v4：wanted 扩展、discovery_runs/hits、acquire_log（规格 08 第 2.3 节）。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import Library
from papernest.core.state import SCHEMA_VERSION, DiscoveryHit, State

_V3_SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE jobs(
    id TEXT PRIMARY KEY, kind TEXT, params_json TEXT, status TEXT,
    progress_done INTEGER, progress_total INTEGER, message TEXT,
    result_json TEXT, error_json TEXT, created_at TEXT, started_at TEXT, finished_at TEXT,
    heartbeat_at TEXT);
CREATE TABLE scan_watermarks(field TEXT PRIMARY KEY, last_scanned TEXT, history_json TEXT);
CREATE TABLE wanted(
    id TEXT PRIMARY KEY, doi TEXT, title TEXT, journal TEXT, year INTEGER, category TEXT,
    source_field TEXT, status TEXT, detail TEXT, created_at TEXT, updated_at TEXT);
"""


@pytest.fixture
def lib(tmp_path: Path) -> Library:
    return Library.create(tmp_path / "lib", "t")


@pytest.fixture
def state(lib: Library) -> Iterator[State]:
    s = State(lib)
    yield s
    s.close()


def _cols(db: Path, table: str) -> set[str]:
    with sqlite3.connect(db) as c:
        return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}


# ---- 建表与升级 ----


def test_schema_version_is_6_and_fresh_db_has_everything(state: State) -> None:
    assert SCHEMA_VERSION == 6
    assert state.schema_version() == 6
    with sqlite3.connect(state.db_path) as c:
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"discovery_runs", "discovery_hits", "acquire_log", "wanted"} <= names
    assert {"openalex_id", "authors_json", "attempts", "citekey", "sha256"} <= _cols(
        state.db_path, "wanted"
    )


def _build_v3(lib: Library) -> Path:
    db = lib.state_dir / "state.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db) as c:
        c.executescript(_V3_SCHEMA)
        c.execute("INSERT INTO meta VALUES('schema_version','3')")
        c.execute(
            "INSERT INTO wanted VALUES('w-old','10.1/x','旧标题','J',2020,'cat','f','wanted',"
            "NULL,'2026-01-01T00:00:00','2026-01-01T00:00:00')"
        )
        old_hist = [{"date": "2026-01-01", "journals": ["J"], "note": "n"}]
        c.execute("INSERT INTO scan_watermarks VALUES('f','2026-01-01',?)", (json.dumps(old_hist),))
    return db


def test_upgrade_from_v3_is_lossless_and_idempotent(lib: Library) -> None:
    db = _build_v3(lib)
    s = State(lib)
    try:
        assert s.schema_version() == SCHEMA_VERSION
        item = s.wanted_get("w-old")
        assert item is not None
        assert item.title == "旧标题" and item.doi == "10.1/x"
        assert item.attempts == 0 and item.authors == [] and item.citekey is None
        wm = s.watermark_get("f")
        assert wm is not None and wm.history == [
            {"date": "2026-01-01", "journals": ["J"], "note": "n"}
        ]
        s.wanted_update("w-old", attempts=2, citekey="ck")
    finally:
        s.close()
    s2 = State(lib)  # 再次打开：不重复加列、不丢数据
    try:
        assert s2.schema_version() == SCHEMA_VERSION
        got = s2.wanted_get("w-old")
        assert got is not None and got.attempts == 2 and got.citekey == "ck"
    finally:
        s2.close()
    assert "failure_reason" in _cols(db, "wanted")


def test_upgrade_when_columns_already_present_is_safe(lib: Library) -> None:
    State(lib).schema_version()
    with sqlite3.connect(lib.state_dir / "state.db") as c:
        c.execute("UPDATE meta SET value='3' WHERE key='schema_version'")
    s = State(lib)
    try:
        assert s.schema_version() == SCHEMA_VERSION
    finally:
        s.close()


def test_newer_version_still_errors(lib: Library) -> None:
    State(lib).schema_version()
    with sqlite3.connect(lib.state_dir / "state.db") as c:
        c.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
    with pytest.raises(PaperNestError) as ei:
        State(lib).schema_version()
    assert ei.value.code == ErrorCode.LIBRARY_FORMAT_TOO_NEW


# ---- wanted ----


def test_wanted_add_get_list_roundtrip(state: State) -> None:
    w = state.wanted_add(
        doi="https://doi.org/10.1234/ABC",
        title="T",
        authors=["张三", "Li Si"],
        year=2025,
        oa_url="https://x/y.pdf",
        source_run="r-1",
    )
    assert w.id.startswith("w-") and len(w.id) == 14
    assert w.doi == "10.1234/abc"
    assert w.status == "wanted" and w.attempts == 0
    got = state.wanted_get(w.id)
    assert got is not None and got == w and got.authors == ["张三", "Li Si"]
    assert state.wanted_get("nope") is None
    assert [i.id for i in state.wanted_find(doi="10.1234/ABC")] == [w.id]
    assert state.wanted_find(doi=None) == []
    with pytest.raises(PaperNestError):
        state.wanted_add(id=w.id)
    with pytest.raises(PaperNestError):
        state.wanted_add(status="bogus")  # type: ignore[arg-type]


def test_wanted_list_filter_and_order(state: State) -> None:
    a = state.wanted_add(id="w-a", title="a")
    b = state.wanted_add(id="w-b", title="b")
    state.wanted_update(b.id, status="failed", failure_reason="no_route")
    assert [i.id for i in state.wanted_list()] == ["w-a", "w-b"]
    assert [i.id for i in state.wanted_list(["failed"])] == ["w-b"]
    assert [i.id for i in state.wanted_list(["wanted", "failed"])] == [a.id, b.id]
    with pytest.raises(PaperNestError):
        state.wanted_list(["bogus"])  # type: ignore[list-item]


def test_wanted_update_whitelist_and_errors(state: State) -> None:
    w = state.wanted_add(id="w-a", doi="10.1/a")
    u = state.wanted_update(
        "w-a", status="downloaded", inbox_path="inbox/a.pdf", sha256="ab", authors=["X"]
    )
    assert u.status == "downloaded" and u.inbox_path == "inbox/a.pdf" and u.authors == ["X"]
    assert u.updated_at >= w.updated_at
    with pytest.raises(PaperNestError) as ei:
        state.wanted_update("w-a", id="other")
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError):
        state.wanted_update("w-a", status="bogus")
    with pytest.raises(PaperNestError) as ei:
        state.wanted_update("missing", title="x")
    assert ei.value.code == ErrorCode.NOT_FOUND


def test_wanted_claim_release_and_dead_job_reclaim(state: State) -> None:
    for i in "abcd":
        state.wanted_add(id=f"w-{i}")
    state.wanted_update("w-c", status="failed")
    state.wanted_update("w-d", status="dismissed")
    job1 = state.job_create("acquire", {})
    claimed = state.wanted_claim(["w-a", "w-b", "w-c", "w-d", "w-zz"], job1.id)
    assert claimed == ["w-a", "w-b"]  # failed / dismissed / 未知 id 都不占
    a = state.wanted_get("w-a")
    assert a is not None and a.status == "downloading" and a.detail == job1.id
    # 另一个任务抢不到仍在运行的占用
    job2 = state.job_create("acquire", {})
    assert state.wanted_claim(["w-a"], job2.id) == []
    # job1 结束后：读出来视为 wanted，且可被重新占用
    state.job_update(job1.id, status="cancelled")
    a = state.wanted_get("w-a")
    assert a is not None and a.status == "wanted" and a.detail is None
    assert [i.id for i in state.wanted_list(["wanted"])] == ["w-a", "w-b"]
    assert state.wanted_list(["downloading"]) == []
    assert state.wanted_claim(["w-a"], job2.id) == ["w-a"]
    # release 只放回自己占用的：job1 仍占着 w-b（w-a 已被 job2 占）
    assert state.wanted_release(job1.id) == 1
    assert state.wanted_get("w-a").status == "downloading"  # type: ignore[union-attr]
    assert state.wanted_release(job2.id) == 1
    a = state.wanted_get("w-a")
    assert a is not None and a.status == "wanted" and a.detail is None


# ---- discovery_runs / hits ----


def test_discovery_run_lifecycle(state: State) -> None:
    r = state.discovery_run_create(
        "ecology", "backfill", "2026-01-01", None, {"journals": {"J": "S1"}}, "job-1"
    )
    assert r.id.startswith("r-") and r.status == "running" and r.to_date is None
    assert r.params == {"journals": {"J": "S1"}} and r.progress == [] and r.counts == {}
    u = state.discovery_run_update(
        r.id,
        status="succeeded",
        progress=[["q1", 0]],
        counts={"total": 3, "by_category": {"a": 1}},
        warnings=["未解析期刊：X"],
        finished_at="2026-01-02T00:00:00",
        params={"k": 1},
    )
    assert u.status == "succeeded" and u.progress == [["q1", 0]]
    assert u.counts["by_category"] == {"a": 1} and u.warnings == ["未解析期刊：X"]
    assert u.params == {"k": 1} and u.finished_at == "2026-01-02T00:00:00"
    assert state.discovery_run_get(r.id) == u
    assert state.discovery_run_get("none") is None
    with pytest.raises(PaperNestError):
        state.discovery_run_update(r.id, status="bogus")
    with pytest.raises(PaperNestError):
        state.discovery_run_update(r.id, field="x")
    with pytest.raises(PaperNestError) as ei:
        state.discovery_run_update("none", status="failed")
    assert ei.value.code == ErrorCode.NOT_FOUND
    with pytest.raises(PaperNestError):
        state.discovery_run_create("f", "bogus", None, None, {})  # type: ignore[arg-type]


def test_discovery_run_list_newest_first_and_filter(state: State) -> None:
    ids = [state.discovery_run_create("f1", "incremental", None, None, {}).id for _ in range(3)]
    other = state.discovery_run_create("f2", "incremental", None, None, {}).id
    assert [r.id for r in state.discovery_run_list("f1")] == ids[::-1]
    assert [r.id for r in state.discovery_run_list()][0] == other
    assert len(state.discovery_run_list(limit=2)) == 2


def _hit(run: str, key: str, **kw: object) -> DiscoveryHit:
    return DiscoveryHit(run_id=run, key=key, **kw)  # type: ignore[arg-type]


def test_hits_put_list_update_roundtrip(state: State) -> None:
    r = state.discovery_run_create("f", "backfill", None, None, {})
    state.discovery_hits_put(
        r.id,
        [
            _hit(
                r.id,
                "doi:10.1/a",
                doi="10.1/a",
                title="A",
                authors=["甲", "乙"],
                year=2026,
                category="c1",
                queries=["q1", "q2"],
                is_oa=True,
                similarity=0.5,
            ),
            _hit(r.id, "openalex:W1", category="c2", status="in_library", is_oa=False),
            _hit(r.id, "doi:10.1/n"),
        ],
    )
    allh = state.discovery_hits_list(r.id)
    assert [h.key for h in allh] == ["doi:10.1/a", "openalex:W1", "doi:10.1/n"]
    a = allh[0]
    assert a.authors == ["甲", "乙"] and a.queries == ["q1", "q2"] and a.is_oa is True
    assert allh[1].is_oa is False and allh[2].is_oa is None
    assert [h.key for h in state.discovery_hits_list(r.id, status="in_library")] == ["openalex:W1"]
    assert [h.key for h in state.discovery_hits_list(r.id, category="c1")] == ["doi:10.1/a"]
    # upsert：同 key 覆盖，不新增
    state.discovery_hits_put(r.id, [_hit(r.id, "doi:10.1/n", title="新", status="excluded")])
    assert len(state.discovery_hits_list(r.id)) == 3
    n = [h for h in state.discovery_hits_list(r.id) if h.key == "doi:10.1/n"][0]
    assert n.title == "新" and n.status == "excluded"
    u = state.discovery_hit_update(r.id, "doi:10.1/a", status="wanted", wanted_id="w-1")
    assert u.status == "wanted" and u.wanted_id == "w-1"
    with pytest.raises(PaperNestError):
        state.discovery_hit_update(r.id, "doi:10.1/a", title="x")
    with pytest.raises(PaperNestError):
        state.discovery_hit_update(r.id, "doi:10.1/a", status="bogus")
    with pytest.raises(PaperNestError) as ei:
        state.discovery_hit_update(r.id, "nokey", status="new")
    assert ei.value.code == ErrorCode.NOT_FOUND


def test_hits_put_is_atomic_on_bad_status(state: State) -> None:
    r = state.discovery_run_create("f", "backfill", None, None, {})
    bad = _hit(r.id, "k2").model_copy(update={"status": "bogus"})
    with pytest.raises(PaperNestError):
        state.discovery_hits_put(r.id, [_hit(r.id, "k1"), bad])
    assert state.discovery_hits_list(r.id) == []


def test_first_seen_across_runs(state: State) -> None:
    r1 = state.discovery_run_create("f", "backfill", None, None, {})
    r2 = state.discovery_run_create("f", "incremental", None, None, {})
    r3 = state.discovery_run_create("g", "backfill", None, None, {})
    state.discovery_hits_put(r1.id, [_hit(r1.id, "k1")])
    state.discovery_hits_put(r2.id, [_hit(r2.id, "k1"), _hit(r2.id, "k2")])
    state.discovery_hits_put(r3.id, [_hit(r3.id, "k3")])
    assert state.discovery_first_seen("f", "k1") == r1.id
    assert state.discovery_first_seen("f", "k2") == r2.id
    assert state.discovery_first_seen("f", "k3") is None  # 别的领域不算
    assert state.discovery_first_seen("g", "k3") == r3.id
    assert state.discovery_first_seen("f", "zz") is None


# ---- acquire_log ----


def test_acquire_log_add_count_last_at(state: State) -> None:
    t0 = datetime(2026, 5, 1, 12, 0, 0)
    row = state.acquire_log_add(
        route="institutional",
        method="click",
        outcome="ok",
        host="a.com",
        http_status=200,
        bytes=10,
        job_id="j",
        wanted_id="w",
        at=t0,
    )
    assert row.id == 1 and row.at == t0.isoformat() and row.bytes == 10
    state.acquire_log_add(
        route="institutional",
        method="template",
        outcome="timeout",
        host="b.com",
        at=t0 + timedelta(hours=1),
    )
    state.acquire_log_add(
        route="oa", method="direct", outcome="ok", host="a.com", at=t0 + timedelta(hours=2)
    )
    assert state.acquire_count("institutional", t0) == 2
    assert state.acquire_count("institutional", t0 + timedelta(minutes=30)) == 1
    assert state.acquire_count("institutional", t0, host="a.com") == 1
    assert state.acquire_count("oa", t0, host="a.com") == 1
    assert state.acquire_count("oa", t0 + timedelta(days=1)) == 0
    assert state.acquire_last_at("institutional") == t0 + timedelta(hours=1)
    assert state.acquire_last_at("oa") == t0 + timedelta(hours=2)


def test_acquire_last_at_none_and_validation(state: State) -> None:
    assert state.acquire_last_at("oa") is None
    with pytest.raises(PaperNestError):
        state.acquire_log_add(route="bogus", method="direct", outcome="ok")  # type: ignore[arg-type]
    with pytest.raises(PaperNestError):
        state.acquire_log_add(route="oa", method="bogus", outcome="ok")  # type: ignore[arg-type]
    with pytest.raises(PaperNestError):
        state.acquire_log_add(route="oa", method="direct", outcome="bogus")  # type: ignore[arg-type]
