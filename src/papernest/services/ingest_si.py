"""主文献流程之外的 SI：弱信号、晚到的强配对 SI、孤儿 SI（规格 05 第 5.2、5.3、10 节）。

占用（`ledger_claim`）由调用方做；这里只做识别、绑定、建审核条目和写台账。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.textsim import title_similarity
from papernest.services import si_pairing
from papernest.services.context import ServiceContext
from papernest.services.ingest_commit import Applied, cleanup_sources, make_payload
from papernest.services.ingest_plan import PlanFile

CREDENTIAL_CODES = frozenset({ErrorCode.CREDENTIALS_MISSING, ErrorCode.CREDENTIALS_INVALID})

SI_REASON_MESSAGES = {
    "weak": "文件夹里只有一个主文献和这一个附件，名字对不上，不敢自动绑定。",
    "ambiguous": "有多个同样接近的候选主论文，请人工确认。",
    "no_match": "没有在库里找到对应的主论文（主论文可能尚未入库，之后可重试）。",
    "not_si": "内容看起来不是补充材料。",
    "unsupported_format": "旧版 .doc 无法读取内容，请人工指定所属文献。",
}


def bind_to_existing(ctx: ServiceContext, citekey: str, path: Path, sha: str, name: str) -> Applied:
    """把 SI 绑到已有文献：复制、改笔记、台账 ingested（si_of）、清理 inbox 来源。"""
    plan = si_pairing.plan_bind(ctx, citekey, [path])
    names = si_pairing.apply_bind(ctx, plan)
    ctx.state.ledger_put(sha, name, "ingested", citekey, "si_of")
    return Applied(
        outcome="ingested",
        citekey=citekey,
        ledger_outcome="ingested",
        si_files=names,
        warnings=cleanup_sources(ctx, [path]),
        si_only=True,
    )


def si_review_payload(
    path: Path,
    sha256: str,
    name: str,
    job_id: str | None,
    reason: str,
    candidates: list[tuple[str, float]],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return make_payload(
        path=path,
        sha256=sha256,
        name=name,
        si=[],
        job_id=job_id,
        extract_ref=None,
        resolved=None,
        message=SI_REASON_MESSAGES.get(reason, ""),
        extra={"reason": reason, "candidates": [[c, s] for c, s in candidates], **(extra or {})},
    )


def open_si_review(
    ctx: ServiceContext,
    path: Path,
    sha: str,
    name: str,
    job_id: str | None,
    reason: str,
    candidates: list[tuple[str, float]],
    extra: dict[str, Any] | None = None,
) -> Applied:
    payload = si_review_payload(path, sha, name, job_id, reason, candidates, extra)
    review = ctx.state.review_add("si_pairing", payload, job_id)
    ctx.state.ledger_put(sha, name, "pending_review", None, review.id)
    return Applied(
        outcome="review",
        review_id=review.id,
        review_kind="si_pairing",
        ledger_outcome="pending_review",
    )


def review_orphan(
    ctx: ServiceContext, path: Path, sha: str, name: str, job_id: str | None
) -> Applied:
    """内容识别孤儿 SI：能自动绑定就绑，否则建 si_pairing 审核条目。"""
    m = si_pairing.identify_orphan(ctx, path, job_id)
    if m.action == "bind" and m.best is not None:
        return bind_to_existing(ctx, m.best[0], path, sha, name)
    cands = ([m.best] if m.best else []) + list(m.alternatives)
    return open_si_review(
        ctx,
        path,
        sha,
        name,
        job_id,
        m.reason or "no_match",
        cands,
        {"candidate_title": m.candidate_title, "confidence": m.confidence},
    )


def handle_leftover_si(ctx: ServiceContext, f: PlanFile, job_id: str) -> Applied:
    """弱信号 SI 进审核；晚到的强配对 SI 绑到已入库的主文献；其余按孤儿 SI 识别。

    一个文件出错只写台账 error，不中断批次；密钥错误写台账后继续抛出。
    """
    state = ctx.state
    try:
        if f.role == "weak_si":
            entry = state.ledger_get(f.main_sha256 or "")
            cands: list[tuple[str, float]] = []
            if entry and entry.citekey and entry.outcome in ("ingested", "duplicate", "attached"):
                cands = [(entry.citekey, title_similarity(Path(f.main or "").stem, f.path.stem))]
            return open_si_review(
                ctx,
                f.path,
                f.sha256,
                f.name,
                job_id,
                "weak",
                cands,
                {"main": str(f.main) if f.main else None},
            )
        if f.role == "si" and f.main_sha256:
            entry = state.ledger_get(f.main_sha256)
            if entry and entry.outcome in ("ingested", "attached") and entry.citekey:
                return bind_to_existing(ctx, entry.citekey, f.path, f.sha256, f.name)
        return review_orphan(ctx, f.path, f.sha256, f.name, job_id)
    except PaperNestError as e:
        state.ledger_put(f.sha256, f.name, "error", None, str(e.code))
        if e.code in CREDENTIAL_CODES:
            raise
        return Applied(outcome="error", error_code=str(e.code), error_message=e.message)
    except Exception as e:  # noqa: BLE001 - 一个文件出错不中断批次
        state.ledger_put(f.sha256, f.name, "error", None, ErrorCode.INTERNAL.value)
        return Applied(
            outcome="error",
            error_code=ErrorCode.INTERNAL.value,
            error_message=f"{type(e).__name__}: {e}",
        )
