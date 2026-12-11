"""收件"入库失败"的重试与移到回收区（10c 第 5.3 节第 4 段约定）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import sha256_file
from papernest.services import inbox_errors, inbox_feed
from tests.helpers.ingest_env import Env, make_env


@pytest.fixture
def env(small_lib_path: Path, tmp_path: Path) -> Env:
    return make_env(small_lib_path, tmp_path)


def _failed(env: Env, name: str, data: bytes, *, in_inbox: bool = True) -> str:
    inbox = env.ctx.library.root / "inbox"
    inbox.mkdir(exist_ok=True)
    p = inbox / name if in_inbox else env.ctx.library.root.parent / name
    p.write_bytes(data)
    sha = sha256_file(p)
    env.ctx.state.ledger_put(sha, name, "error", None, "抽取失败（虚构）")
    if not in_inbox:
        p.unlink()
    return sha


def test_find_source_by_sha(env: Env) -> None:
    sha = _failed(env, "broken.pdf", b"%PDF-1.4 broken one")
    (env.ctx.library.root / "inbox" / "other.pdf").write_bytes(b"%PDF-1.4 other")
    src = inbox_errors.find_error_source(env.ctx, sha)
    assert src is not None and src.name == "broken.pdf"


def test_retry_plans_only_that_file(env: Env) -> None:
    sha = _failed(env, "broken.pdf", b"%PDF-1.4 broken two")
    (env.ctx.library.root / "inbox" / "other.pdf").write_bytes(b"%PDF-1.4 other")
    plan = inbox_errors.plan_retry_error(env.ctx, sha)
    assert [f.name for f in plan.files] == ["broken.pdf"]
    assert plan.files[0].status == "pending"  # error 行不算已处理


def test_retry_missing_source(env: Env) -> None:
    sha = _failed(env, "gone.pdf", b"%PDF-1.4 gone", in_inbox=False)
    with pytest.raises(PaperNestError) as ei:
        inbox_errors.plan_retry_error(env.ctx, sha)
    assert ei.value.code == ErrorCode.SOURCE_MISSING
    assert "已不在收件夹" in ei.value.message


def test_discard_trashes_file_and_drops_row(env: Env) -> None:
    sha = _failed(env, "broken.pdf", b"%PDF-1.4 broken three")
    assert inbox_feed.inbox_counts(env.ctx).by_kind["error"] == 1
    plan = inbox_errors.plan_discard_error(env.ctx, sha)
    assert plan.file == "inbox/broken.pdf"
    assert (env.ctx.library.root / "inbox" / "broken.pdf").exists()  # plan 不动文件
    res = inbox_errors.apply_discard_error(env.ctx, sha)
    assert res.trashed is not None
    assert not (env.ctx.library.root / "inbox" / "broken.pdf").exists()
    assert (env.ctx.library.root / res.trashed / "inbox" / "broken.pdf").is_file()
    assert env.ctx.state.ledger_get(sha) is None
    assert inbox_feed.inbox_counts(env.ctx).by_kind["error"] == 0


def test_discard_without_file_only_drops_row(env: Env) -> None:
    sha = _failed(env, "gone.pdf", b"%PDF-1.4 gone two", in_inbox=False)
    assert inbox_errors.plan_discard_error(env.ctx, sha).file is None
    res = inbox_errors.apply_discard_error(env.ctx, sha)
    assert res.trashed is None and env.ctx.state.ledger_get(sha) is None


def test_unknown_or_non_error_row(env: Env) -> None:
    with pytest.raises(PaperNestError) as ei:
        inbox_errors.plan_discard_error(env.ctx, "0" * 64)
    assert ei.value.code == ErrorCode.NOT_FOUND
    p = env.ctx.library.root / "inbox"
    p.mkdir(exist_ok=True)
    (p / "ok.pdf").write_bytes(b"%PDF ok")
    sha = sha256_file(p / "ok.pdf")
    env.ctx.state.ledger_put(sha, "ok.pdf", "ingested", "X", None)
    with pytest.raises(PaperNestError):
        inbox_errors.plan_retry_error(env.ctx, sha)
