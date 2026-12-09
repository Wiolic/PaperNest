from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import Library
from papernest.core.state import SCHEMA_VERSION, State, task_input_hash


@pytest.fixture
def state(tmp_path: Path) -> Iterator[State]:
    lib = Library.create(tmp_path / "lib", "t")
    s = State(lib)
    yield s
    s.close()


def test_tables_created_with_schema_version(state: State) -> None:
    assert state.schema_version() == SCHEMA_VERSION
    with sqlite3.connect(state.db_path) as c:
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {
        "meta",
        "jobs",
        "job_logs",
        "review_items",
        "ingest_ledger",
        "scan_watermarks",
        "wanted",
        "llm_usage",
    } <= names


def test_newer_schema_refused(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    s = State(lib)
    s.schema_version()
    s.close()
    with sqlite3.connect(s.db_path) as c:
        c.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
    with pytest.raises(PaperNestError) as ei:
        State(lib).schema_version()
    assert ei.value.code == ErrorCode.LIBRARY_FORMAT_TOO_NEW


def test_ingest_resume_keyed_by_sha256(state: State) -> None:
    sha = "a" * 64
    assert state.ledger_get(sha) is None
    state.ledger_put(sha, "D:/old/path/paper.pdf", "ingested", citekey="2024-JACS-Foo-Bar")
    # 同内容换了路径与文件名：仍命中同一条台账
    hit = state.ledger_get(sha)
    assert hit is not None
    assert hit.citekey == "2024-JACS-Foo-Bar"
    state.ledger_put(sha, "E:/moved/renamed.pdf", "duplicate")
    assert len(state.ledger_list()) == 1
    entry = state.ledger_get(sha)
    assert entry is not None and entry.outcome == "duplicate"
    assert entry.original_name == "E:/moved/renamed.pdf"
    assert [e.sha256 for e in state.ledger_list("duplicate")] == [sha]
    assert state.ledger_list("error") == []


def test_ledger_rejects_unknown_outcome(state: State) -> None:
    with pytest.raises(PaperNestError):
        state.ledger_put("b" * 64, "x.pdf", "bogus")  # type: ignore[arg-type]


def test_state_write_is_atomic(state: State) -> None:
    sha = "c" * 64
    state.ledger_put(sha, "old.pdf", "skipped")
    # 事务中途失败：回滚后仍是旧版
    with pytest.raises(RuntimeError), state._tx() as conn:
        conn.execute("UPDATE ingest_ledger SET outcome='error' WHERE sha256=?", (sha,))
        raise RuntimeError("boom")
    entry = state.ledger_get(sha)
    assert entry is not None and entry.outcome == "skipped"
    # 回滚后连接仍可继续使用
    state.ledger_put(sha, "new.pdf", "ingested")
    entry = state.ledger_get(sha)
    assert entry is not None and entry.outcome == "ingested"


def test_watermark_roundtrip_and_history(state: State) -> None:
    assert state.watermark_get("Nickel") is None
    state.watermark_put("Nickel", "2024-01-01")
    wm = state.watermark_get("Nickel")
    assert wm is not None and wm.last_scanned == "2024-01-01" and wm.history == []
    wm2 = state.watermark_put("Nickel", "2024-06-01", note="rescan")
    assert wm2.last_scanned == "2024-06-01"
    assert [h["last_scanned"] for h in wm2.history] == ["2024-01-01"]
    again = state.watermark_get("Nickel")
    assert again == wm2


def test_review_add_list_resolve(state: State) -> None:
    a = state.review_add("duplicate", {"a": "X", "b": "X-2", "标题": "中文"}, job_id="j1")
    b = state.review_add("non_journal", {"file": "book.pdf"})
    assert a.status == "open" and a.payload["标题"] == "中文"
    assert {i.id for i in state.review_list()} == {a.id, b.id}
    assert [i.id for i in state.review_list(kind="non_journal")] == [b.id]

    done = state.review_resolve(a.id, {"keep": "X"}, "user")
    assert done.status == "resolved" and done.decision == {"keep": "X"}
    assert done.decided_by == "user" and done.decided_at is not None
    assert [i.id for i in state.review_list()] == [b.id]
    assert [i.id for i in state.review_list(status="resolved")] == [a.id]
    assert len(state.review_list(status=None)) == 2

    dismissed = state.review_resolve(b.id, {}, "user", dismissed=True)
    assert dismissed.status == "dismissed"
    assert state.review_get(b.id) == dismissed
    assert state.review_get("nope") is None


def test_review_resolve_errors(state: State) -> None:
    with pytest.raises(PaperNestError):
        state.review_resolve("missing", {}, "user")
    item = state.review_add("si_pairing", {})
    state.review_resolve(item.id, {}, "user")
    with pytest.raises(PaperNestError):
        state.review_resolve(item.id, {}, "user")
    with pytest.raises(PaperNestError):
        state.review_add("bogus", {})  # type: ignore[arg-type]


def test_concurrent_writes_no_lost_update(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    # 两个独立连接（模拟面板与命令行两个进程）同时写
    states = [State(lib), State(lib)]
    errors: list[BaseException] = []

    def work(idx: int) -> None:
        try:
            for n in range(40):
                states[idx].ledger_put(f"{idx}{n:03d}".ljust(64, "0"), "f.pdf", "ingested")
                states[idx].watermark_put("shared", f"{idx}-{n}")
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(states[0].ledger_list()) == 80
    wm = states[0].watermark_get("shared")
    assert wm is not None
    # 80 次更新：1 个当前值 + 79 条历史，没有丢更新
    assert len(wm.history) == 79
    for s in states:
        s.close()


def test_usage_add_and_summary(state: State) -> None:
    from datetime import datetime

    t = datetime(2026, 1, 2, 3, 4, 5)
    state.usage_add(
        at=t, job_id=None, tier="extract", model="m1", prompt_tokens=10, completion_tokens=2
    )
    state.usage_add(
        at=t, job_id="j1", tier="extract", model="m1", prompt_tokens=5, completion_tokens=1
    )
    state.usage_add(
        at=datetime(2025, 1, 1),
        job_id=None,
        tier="summarize",
        model="m2",
        prompt_tokens=7,
        completion_tokens=3,
    )
    rows = {(r.tier, r.model): r for r in state.usage_summary()}
    assert rows[("extract", "m1")].calls == 2
    assert rows[("extract", "m1")].prompt_tokens == 15
    assert rows[("summarize", "m2")].completion_tokens == 3
    recent = state.usage_summary(since=datetime(2026, 1, 1))
    assert [(r.tier, r.model) for r in recent] == [("extract", "m1")]
    assert state.usage_summary(since=datetime(2030, 1, 1)) == []


def test_upgrade_from_v2_creates_task_marks(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    s = State(lib)
    s.schema_version()
    s.close()
    with sqlite3.connect(s.db_path) as c:
        c.execute("DROP TABLE task_marks")
        c.execute("UPDATE meta SET value='2' WHERE key='schema_version'")
    s2 = State(lib)
    try:
        assert s2.schema_version() == SCHEMA_VERSION
        s2.task_mark_put("performance", "ck", "h", "done")
        assert s2.task_mark_get("performance", "ck") is not None
    finally:
        s2.close()


def test_task_input_hash_depends_on_all_parts() -> None:
    base = task_input_hash("text", "p/1", "m")
    assert base == task_input_hash("text", "p/1", "m")
    assert (
        len(
            {
                base,
                task_input_hash("text2", "p/1", "m"),
                task_input_hash("text", "p/2", "m"),
                task_input_hash("text", "p/1", "m2"),
                task_input_hash("textp/1", "", "m"),
            }
        )
        == 5
    )


def test_task_mark_skip_logic_and_force(state: State) -> None:
    h = task_input_hash("x", "p/1", "m")
    assert not state.task_mark_should_skip("regenerate", "ck", h)
    state.task_mark_put("regenerate", "ck", h, "done")
    assert state.task_mark_should_skip("regenerate", "ck", h)
    assert not state.task_mark_should_skip("regenerate", "ck", h, force=True)
    assert not state.task_mark_should_skip("regenerate", "ck", "other")
    assert not state.task_mark_should_skip("performance", "ck", h)  # 任务名是键的一部分
    state.task_mark_put("regenerate", "ck", h, "empty")
    assert state.task_mark_should_skip("regenerate", "ck", h)
    state.task_mark_put("regenerate", "ck", h, "error", "超时")
    assert not state.task_mark_should_skip("regenerate", "ck", h)
    mark = state.task_mark_get("regenerate", "ck")
    assert mark is not None and mark.detail == "超时"


def test_task_mark_validates_names(state: State) -> None:
    with pytest.raises(PaperNestError):
        state.task_mark_put("bogus", "ck", "h", "done")
    with pytest.raises(PaperNestError):
        state.task_mark_put("performance", "ck", "h", "weird")


def test_watermark_list_sorted_by_field(state: State) -> None:
    assert state.watermark_list() == []
    state.watermark_put("b", "2026-01-01")
    state.watermark_import("a", "2025-06-01", [{"date": "2025-06-01", "note": "旧"}])
    got = state.watermark_list()
    assert [w.field for w in got] == ["a", "b"]
    assert got[0].history == [{"date": "2025-06-01", "note": "旧"}]


def test_word_cites_roundtrip(state: State) -> None:
    state.add_word_cite("c1", ["a2020", "b2021"])
    state.add_word_cite("c1", ["a2020", "b2021"])  # 同内容：忽略
    assert state.get_word_cite("c1") == ["a2020", "b2021"]
    assert state.get_word_cite("nope") is None
    with pytest.raises(PaperNestError) as ei:
        state.add_word_cite("c1", ["x"])
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    state.add_word_cite("c2", ["z"])
    assert state.get_word_cites(["c1", "c2", "c3"]) == {"c1": ["a2020", "b2021"], "c2": ["z"]}
    assert state.get_word_cites([]) == {}


def test_word_cites_replace_dedupes(state: State) -> None:
    state.add_word_cite("c1", ["old", "new", "keep"])
    state.add_word_cite("c2", ["keep"])
    state.add_word_cite("c3", ["old"])
    assert state.replace_citekey_in_word_cites({"old": "new"}) == 2
    assert state.get_word_cite("c1") == ["new", "keep"]
    assert state.get_word_cite("c2") == ["keep"]
    assert state.get_word_cite("c3") == ["new"]
    assert state.replace_citekey_in_word_cites({}) == 0


def test_word_cites_table_created_on_upgrade(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    s = State(lib)
    s.schema_version()
    s.close()
    with sqlite3.connect(s.db_path) as c:
        c.execute("DROP TABLE word_cites")
        c.execute("UPDATE meta SET value='5' WHERE key='schema_version'")
    s2 = State(lib)
    assert s2.schema_version() == SCHEMA_VERSION
    s2.add_word_cite("c1", ["a"])
    s2.close()
