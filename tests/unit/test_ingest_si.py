"""services/ingest_si：弱信号、晚到 SI 与出错分支（规格 05 第 5.2、5.3、10 节）。"""

from __future__ import annotations

from pathlib import Path

import pytest

import papernest.services.ingest_si as ingest_si
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import sha256_file
from papernest.services.ingest_plan import PlanFile
from papernest.services.ingest_si import handle_leftover_si
from tests.helpers.ingest_env import Env, make_env

CK = "2023-JACS-Nickel-Catalyst-Selective"


@pytest.fixture
def env(small_lib_path: Path, tmp_path: Path) -> Env:
    return make_env(small_lib_path, tmp_path)


def pf(path: Path, role: str, main: Path | None = None, main_sha: str | None = None) -> PlanFile:
    return PlanFile(
        path=path,
        name=path.name,
        sha256=sha256_file(path),
        role=role,  # type: ignore[arg-type]
        status="pending",
        main=main,
        main_sha256=main_sha,
    )


def test_weak_si_candidate_from_ingested_main(env: Env) -> None:
    si = env.src.path("c16_weak")
    main = env.src.path("c16")
    msha = "m" * 64
    env.ctx.state.ledger_put(msha, main.name, "ingested", CK, None)
    out = handle_leftover_si(env.ctx, pf(si, "weak_si", main, msha), "job1")
    assert out.outcome == "review" and out.review_kind == "si_pairing"
    item = env.ctx.state.review_get(out.review_id or "")
    assert item is not None
    assert item.payload["reason"] == "weak"
    assert item.payload["candidates"][0][0] == CK
    assert env.ctx.state.ledger_get(sha256_file(si)).outcome == "pending_review"  # type: ignore[union-attr]


def test_weak_si_without_main_has_no_candidates(env: Env) -> None:
    si = env.src.path("c16_weak")
    out = handle_leftover_si(env.ctx, pf(si, "weak_si"), "job1")
    item = env.ctx.state.review_get(out.review_id or "")
    assert item is not None and item.payload["candidates"] == []
    assert item.payload["main"] is None


def test_late_strong_si_binds_to_ingested_main(env: Env) -> None:
    si = env.src.path("c04_si")
    msha = "a" * 64
    env.ctx.state.ledger_put(msha, "main.pdf", "ingested", CK, None)
    out = handle_leftover_si(env.ctx, pf(si, "si", env.src.path("c04"), msha), "job1")
    assert out.outcome == "ingested" and out.si_only and out.citekey == CK
    assert out.si_files and env.ctx.library.si_files(CK)
    entry = env.ctx.state.ledger_get(sha256_file(si))
    assert entry is not None and entry.detail == "si_of"


def test_paper_error_recorded_and_batch_continues(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: object, **k: object) -> None:
        raise PaperNestError(ErrorCode.EXTERNAL_SERVICE, "网络不通")

    monkeypatch.setattr(ingest_si, "review_orphan", boom)
    si = env.src.path("c04_si")
    out = handle_leftover_si(env.ctx, pf(si, "orphan_si"), "job1")
    assert out.outcome == "error" and out.error_code == str(ErrorCode.EXTERNAL_SERVICE)
    entry = env.ctx.state.ledger_get(sha256_file(si))
    assert entry is not None and entry.outcome == "error"


def test_credential_error_recorded_then_reraised(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: object, **k: object) -> None:
        raise PaperNestError(ErrorCode.CREDENTIALS_MISSING, "没有密钥")

    monkeypatch.setattr(ingest_si, "review_orphan", boom)
    si = env.src.path("c04_si")
    with pytest.raises(PaperNestError) as ei:
        handle_leftover_si(env.ctx, pf(si, "orphan_si"), "job1")
    assert ei.value.code == ErrorCode.CREDENTIALS_MISSING
    entry = env.ctx.state.ledger_get(sha256_file(si))
    assert entry is not None and entry.outcome == "error"


def test_unexpected_exception_becomes_internal_error(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: object, **k: object) -> None:
        raise ValueError("意外")

    monkeypatch.setattr(ingest_si, "review_orphan", boom)
    si = env.src.path("c04_si")
    out = handle_leftover_si(env.ctx, pf(si, "orphan_si"), "job1")
    assert out.outcome == "error" and out.error_code == ErrorCode.INTERNAL.value
    assert "ValueError" in (out.error_message or "")
    entry = env.ctx.state.ledger_get(sha256_file(si))
    assert entry is not None and entry.outcome == "error"
