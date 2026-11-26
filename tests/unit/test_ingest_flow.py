"""入库全流程：对 cases.yaml 的全部情形逐项断言 `expect`（规格 05 第 12.2 节）。"""

from __future__ import annotations

import shutil
import threading
from pathlib import Path
from typing import Any

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.note_io import read_note
from papernest.core.vocab import Vocab
from papernest.services import doctor
from papernest.services.ingest import IngestParams, IngestReport, plan_ingest, run_ingest
from papernest.services.jobs import NullJob, run_foreground
from tests.helpers.ingest_env import FX, Env, make_env
from tests.helpers.ingest_fixture import FixtureLLM, make_crossref, make_ctx, tree_snapshot


@pytest.fixture
def env(small_lib_path: Path, tmp_path: Path) -> Env:
    return make_env(small_lib_path, tmp_path)


def run_all(env: Env) -> IngestReport:
    rec = run_foreground(env.ctx, "ingest", env.params.model_dump(mode="json"), console=False)
    assert rec.status == "succeeded", rec.error
    assert rec.result is not None
    return IngestReport.model_validate(rec.result)


def review_for(env: Env, name: str) -> Any:
    hits = [
        i
        for i in env.ctx.state.review_list(status=None)
        if i.payload["source"]["original_name"] == name
    ]
    assert len(hits) == 1, (name, hits)
    return hits[0]


# ---- 预览 ----


def _content(root: Path) -> dict[str, tuple[int, int]]:
    return {k: v for k, v in tree_snapshot(root).items() if not k.startswith(".papernest")}


def test_plan_lists_every_case_and_changes_nothing(env: Env) -> None:
    before = _content(env.lib)
    ext_before = tree_snapshot(env.src.external_root)
    plan = plan_ingest(env.ctx, env.params)
    by_name = {f.path: f for f in plan.files}
    assert len(plan.files) == FX.totals["plan_files"]
    for f in FX.files:
        p = env.src.path(f.id)
        assert (p in by_name) == f.expect["in_plan"], f.id
    c18b = by_name[env.src.path("c18b")]
    assert (c18b.status, c18b.reason) == ("skipped", "same_batch_duplicate")
    assert str(env.src.path("c18a")) in c18b.detail
    roles = {f.id: by_name[env.src.path(f.id)].role for f in FX.files if f.expect["in_plan"]}
    assert roles["c04_si"] == "si" and roles["c16_weak"] == "weak_si"
    assert roles["c17a"] == roles["c17c"] == "orphan_si" and roles["c01"] == "main"
    assert plan.llm_calls_estimate >= FX.totals["llm_calls"]
    assert all(f.status in ("pending", "skipped") for f in plan.files)
    assert _content(env.lib) == before  # 库内容无变化（.papernest 是内部状态）
    assert env.ctx.state.ledger_list() == []
    assert tree_snapshot(env.src.external_root) == ext_before
    assert env.llm.count() == 0


def test_plan_limit_only_counts_pending_mains(env: Env) -> None:
    params = env.params.model_copy(update={"limit": 2})
    plan = plan_ingest(env.ctx, params)
    pending_mains = plan.pending_mains
    assert len(pending_mains) == 2
    deferred = [f for f in plan.files if f.reason == "limit"]
    assert deferred and all(f.status == "skipped" for f in deferred)
    # 被推迟主文献的强配对 SI 跟着推迟
    assert all(f.role != "main" or f.status != "pending" or f in pending_mains for f in plan.files)


# ---- 全流程 ----


def test_full_run_matches_every_expectation(env: Env) -> None:
    ext_before = tree_snapshot(env.src.external_root)
    report = run_all(env)
    ctx = env.ctx
    lib = ctx.library
    ledger = {e.sha256: e for e in ctx.state.ledger_list()}

    # 总数
    assert env.llm.count() == FX.totals["llm_calls"] == report.llm_calls
    assert len(report.ingested) == FX.totals["ingested_papers"]
    assert not report.errors
    assert len(ctx.index.all_titles()) == 12 + FX.totals["ingested_papers"]

    from papernest.core.library import sha256_file

    for f in FX.files:
        e = f.expect
        path = env.src.path(f.id)
        # 库内来源清理后文件已不在原处，用生成时的字节算 sha：c01、c06 从回收区取
        sha = _sha_of_trashed(env.lib, f.path) if f.root == "inbox" else sha256_file(path)
        entry = ledger.get(sha)
        assert env.llm.count(f.id) == e["llm_calls"], f.id
        if not e["in_plan"]:
            assert entry is None, f.id
            continue
        want = e["ledger"]
        assert entry is not None, f.id
        assert entry.outcome == want["outcome"], (f.id, entry)
        if "citekey" in want:
            assert entry.citekey == want["citekey"], f.id
        if "detail" in want:
            assert entry.detail == want["detail"], f.id

        if "review" in e:
            item = review_for(env, path.name)
            assert item.kind == e["review"]["kind"], f.id
            if "reason" in e["review"]:
                assert item.payload["reason"] == e["review"]["reason"], f.id
            assert item.status == "open"
            if "match" in e:
                assert item.payload["match"] == e["match"], f.id
            if "best" in e:
                assert item.payload["candidates"][0][0] == e["best"], f.id
            if e["review"]["kind"] == "doi_unverified":
                assert item.payload["extracted_doi"] == e["extracted_doi"]
                assert item.payload["found_doi"] == e["found_doi"]
            assert item.payload["source"]["sha256"] == sha
            assert item.payload["message"]

        if want["outcome"] == "ingested" and "role" not in e and "plan_skip" not in e:
            ck = want["citekey"]
            _check_note(env, ck, f, e)
        if e.get("role") == "si_of":
            dest = e["dest"]
            assert (lib.papers_dir / dest).is_file(), f.id
            assert (
                dest
                in read_note(
                    lib.note_path(want["citekey"]), lib.config.note.sections
                ).paper.si_files
            )
        if e.get("role") == "orphan" and e.get("orphan") == "bind":
            assert (lib.papers_dir / e["dest"]).is_file()
        if e.get("dedupe_layer") in ("doi_local", "title"):
            assert any(d.match == want["citekey"] for d in report.duplicates), f.id
        if e.get("plan_skip"):
            assert any(s.reason == e["plan_skip"] for s in report.skipped), f.id

    # 库外来源只读
    assert tree_snapshot(env.src.external_root) == ext_before
    # 库内 inbox 来源进回收区，inbox 里不再有它们
    assert not list((env.lib / "inbox").rglob("*.pdf"))
    # 词表新增项一律 unreviewed
    vocab = Vocab.load(env.lib / "vocab")
    j = vocab.journal("Journal of Fictional Materials Chemistry")
    assert j is not None and j.abbr == "JFictMaterChem" and j.unreviewed
    new_tag = FX.by_id("c15a").expect["vocab_new"]["tags"][0]
    assert vocab.normalize_tag(new_tag)[1]
    assert [t.unreviewed for t in vocab.tags if t.name == new_tag] == [True]
    assert vocab.journal("Advanced Materials Interfaces") is None  # 缩写冲突：不临时编一个
    # 审核条目总数：4 + 弱信号 + 孤儿 SI×2 + 冲突 + 缩写 + 非期刊 + ocr + 年份 ...
    assert len(ctx.state.review_list(status="open")) == len(report.review)
    kinds = sorted(i.kind for i in ctx.state.review_list())
    assert kinds == sorted(
        f.expect["review"]["kind"] for f in FX.files if "review" in f.expect and f.expect["in_plan"]
    )

    # 全流程后 doctor 不报下列问题
    rep = doctor.check(ctx)
    bad = {i.code for i in rep.issues} & {"note_invalid", "si_mismatch", "orphan_file"}
    assert not bad, [i for i in rep.issues if i.code in bad]


def _sha_of_trashed(lib: Path, rel: str) -> str:
    from papernest.core.library import sha256_file

    hits = list((lib / ".papernest" / "trash").glob(f"*-ingest-inbox*/inbox/{rel}"))
    assert len(hits) == 1, rel
    return sha256_file(hits[0])


def _check_note(env: Env, ck: str, f: Any, e: dict[str, Any]) -> None:
    lib = env.ctx.library
    note = read_note(lib.note_path(ck), lib.config.note.sections)
    p = note.paper
    assert p.citekey == ck
    assert p.status.value == "skimmed" and p.rating is None and p.related == []
    assert p.entry_type.value == "article"
    assert [s.id for s in note.sections] == FX.section_ids
    assert all(s.content.strip() for s in note.sections)
    if "doi" in e:
        assert p.doi == e["doi"], f.id
    if e.get("doi_status") == "verified":
        assert p.volume and p.pages, f.id  # 来自 Crossref 的卷期页
    assert p.si_files == e.get("si_files", [])
    main = lib.main_file(ck)
    assert main is not None and main.name == f"{ck}{env.src.path(f.id).suffix.lower()}"
    assert main.read_bytes() == env.src.path(f.id).read_bytes() if f.root == "external" else True
    text = lib.text_path(ck).read_text(encoding="utf-8")
    assert f"[fx:{f.id}]" in text and "\r" not in text
    if e.get("has_warning"):
        pass  # 警告在报告里，见下面的专门测试
    for name in e.get("si_files", []):
        assert (lib.papers_dir / name).is_file()
    assert p.added.microsecond == 0


def test_warnings_and_sources_in_report(env: Env) -> None:
    report = run_all(env)
    by_ck = {i.citekey: i for i in report.ingested}
    for f in FX.files:
        if f.expect.get("has_warning") and f.expect["ledger"]["outcome"] == "ingested":
            assert by_ck[f.expect["ledger"]["citekey"]].warnings, f.id
    c05 = by_ck[FX.by_id("c05").expect["citekey"]]
    assert c05.si == FX.by_id("c05").expect["si_files"]
    assert c05.source == "Perovskite Interface Passivation Study.pdf"


def test_second_run_is_idempotent_and_free(env: Env) -> None:
    run_all(env)
    calls = env.llm.count()
    papers = len(env.ctx.library.list_citekeys())
    second = run_all(env)
    assert env.llm.count() == calls and second.llm_calls == 0
    assert not second.ingested and not second.duplicates and not second.review and not second.errors
    assert len(env.ctx.library.list_citekeys()) == papers
    assert {s.reason for s in second.skipped} >= {"ingested", "duplicate", "pending_review"}


# ---- 任务层面 ----


def test_ingest_resume_keyed_by_sha256(env: Env, tmp_path: Path) -> None:
    """同一文件改名、换目录后第二次运行 0 次 LLM 调用、不重复入库。"""
    one = tmp_path / "one"
    one.mkdir()
    shutil.copy(env.src.path("c02"), one / "first-name.pdf")
    r1 = run_ingest(env.ctx, IngestParams(sources=[one]), _job(env))
    assert len(r1.ingested) == 1 and env.llm.count("c02") == 1
    two = tmp_path / "two" / "nested"
    two.mkdir(parents=True)
    shutil.move(str(one / "first-name.pdf"), two / "renamed-completely.pdf")
    r2 = run_ingest(env.ctx, IngestParams(sources=[tmp_path / "two"]), _job(env))
    assert env.llm.count("c02") == 1 and r2.llm_calls == 0
    assert not r2.ingested and r2.skipped[0].reason == "ingested"
    assert len(env.ctx.library.list_citekeys()) == 13


def _job(env: Env) -> Any:
    rec = env.ctx.state.job_create("ingest", {})
    env.ctx.state.job_update(rec.id, status="running")

    class H(NullJob):
        job_id = rec.id

    return H()


class CancelAfter(NullJob):
    """第 n 次 progress 之后的下一次 check_cancelled 抛 CANCELLED。"""

    def __init__(self, job_id: str, n: int) -> None:
        self.job_id = job_id
        self.n = n
        self.count = 0

    def progress(self, done: int, total: int, message: str = "") -> None:
        self.count += 1

    def check_cancelled(self) -> None:
        if self.count > self.n:
            raise PaperNestError(ErrorCode.CANCELLED, "已取消")


def test_cancel_then_resume_completes_without_repeating_llm(env: Env) -> None:
    straight = len(FX.files)  # 仅为引用，下面分别跑
    _ = straight
    first = env.ctx.state.job_create("ingest", {})
    env.ctx.state.job_update(first.id, status="running")
    with pytest.raises(PaperNestError) as ei:
        run_ingest(env.ctx, env.params, CancelAfter(first.id, 4))
    assert ei.value.code == ErrorCode.CANCELLED
    partial = len(env.ctx.library.list_citekeys()) - 12
    assert 0 < partial < FX.totals["ingested_papers"]
    # 取消后没有遗留的占用
    assert not [e for e in env.ctx.state.ledger_list() if e.outcome == "in_progress"]
    calls_before = env.llm.count()
    env.ctx.state.job_update(first.id, status="cancelled")
    rec = run_foreground(
        env.ctx,
        "ingest",
        {**env.params.model_dump(mode="json"), "resumed_from": first.id},
        console=False,
    )
    assert rec.status == "succeeded", rec.error
    # 已缓存的抽取不再调 LLM；两次合计与一次跑完相同
    assert env.llm.count() == FX.totals["llm_calls"]
    assert env.llm.count() >= calls_before
    assert len(env.ctx.library.list_citekeys()) == 12 + FX.totals["ingested_papers"]


def test_stale_running_job_releases_claim_for_new_job(env: Env, tmp_path: Path) -> None:
    """中断恢复：伪造 heartbeat 过期的 running 任务与它占用的台账行。"""
    from datetime import datetime, timedelta

    from papernest.core.library import sha256_file

    solo = tmp_path / "solo"
    solo.mkdir()
    path = solo / "only.pdf"
    shutil.copy(env.src.path("c02"), path)
    sha = sha256_file(path)
    st = env.ctx.state
    old = st.job_create("ingest", {})
    st.job_update(old.id, status="running")
    assert st.ledger_claim(sha, path.name, old.id)
    params = IngestParams(sources=[solo])
    # 占用仍然有效 → 预览显示被占用，执行时跳过
    plan = plan_ingest(env.ctx, params)
    assert [f.status for f in plan.files if f.path == path] == ["claimed"]
    # 心跳过期
    with st._tx() as conn:  # noqa: SLF001 - 伪造过期心跳
        conn.execute(
            "UPDATE jobs SET heartbeat_at=? WHERE id=?",
            ((datetime.now() - timedelta(minutes=5)).isoformat(), old.id),
        )
    assert old.id in st.mark_stale_jobs_interrupted()
    plan = plan_ingest(env.ctx, params)
    assert [f.status for f in plan.files if f.path == path] == ["pending"]
    report = run_ingest(env.ctx, params, _job(env))
    assert [i.citekey for i in report.ingested] == [FX.by_id("c02").expect["citekey"]]


def test_missing_key_fails_before_claiming(env: Env) -> None:
    env.ctx.llm = None
    rec = run_foreground(env.ctx, "ingest", env.params.model_dump(mode="json"), console=False)
    assert rec.status == "failed" and rec.error is not None
    assert rec.error["code"] == "credentials_missing"
    assert env.ctx.state.ledger_list() == []


def test_llm_output_error_marks_error_and_batch_continues(env: Env) -> None:
    env.llm.responses["c02"] = {"__error__": "llm_output"}
    report = run_all(env)
    assert [e.code for e in report.errors] == ["llm_output_invalid"]
    assert report.errors[0].source == "no-doi-lithium-sulfur.pdf"
    assert len(report.ingested) == FX.totals["ingested_papers"] - 1
    from papernest.core.library import sha256_file

    entry = env.ctx.state.ledger_get(sha256_file(env.src.path("c02")))
    assert entry is not None and entry.outcome == "error" and entry.detail == "llm_output_invalid"
    # 修好之后下次运行会重试这一篇
    env.llm.responses["c02"] = {
        **__import__("tests.helpers.ingest_fixture", fromlist=["x"]).load_llm_responses()["c02"]
    }
    again = run_all(env)
    assert [i.source for i in again.ingested] == ["no-doi-lithium-sulfur.pdf"]


def test_credentials_error_fails_whole_job(env: Env) -> None:
    class Denied(FixtureLLM):
        def complete_json(self, *a: Any, **k: Any) -> Any:
            raise PaperNestError(ErrorCode.CREDENTIALS_INVALID, "密钥无效")

    env.ctx.llm = Denied()
    rec = run_foreground(env.ctx, "ingest", env.params.model_dump(mode="json"), console=False)
    assert rec.status == "failed" and rec.error is not None
    assert rec.error["code"] == "credentials_invalid"
    # 没有任何文献被入库，也没有遗留的占用
    assert len(env.ctx.library.list_citekeys()) == 12
    assert not [e for e in env.ctx.state.ledger_list() if e.outcome == "in_progress"]


def test_concurrent_writes_no_lost_update_ingest(env: Env, tmp_path: Path) -> None:
    """两个任务同时各入库一篇，两篇都在；同时入库同一篇，LLM 只调一次。"""
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    shutil.copy(env.src.path("c02"), a / "p.pdf")
    shutil.copy(env.src.path("c03"), b / "p.pdf")

    def go(sources: Path, out: list[Any]) -> None:
        ctx = make_ctx(env.lib, llm=env.llm, crossref=make_crossref()[0])
        try:
            out.append(run_foreground(ctx, "ingest", {"sources": [str(sources)]}, console=False))
        finally:
            ctx.close()

    results: list[Any] = []
    threads = [threading.Thread(target=go, args=(s, results)) for s in (a, b)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert [(r.status, r.error) for r in results] == [("succeeded", None)] * 2
    env.ctx.index.sync()
    assert len(env.ctx.library.list_citekeys()) == 14

    same = tmp_path / "same"
    same.mkdir()
    shutil.copy(env.src.path("c04"), same / "x.pdf")
    out2: list[Any] = []
    threads = [threading.Thread(target=go, args=(same, out2)) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert env.llm.count("c04") == 1
    env.ctx.index.sync()
    assert len(env.ctx.library.list_citekeys()) == 15
