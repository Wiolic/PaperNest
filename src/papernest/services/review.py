"""审核队列：列出、查看、裁决（规格 05 第 10 节）。

入库类裁决在当前调用里同步完成：复用抽取缓存与 payload 里的 `resolved`，不再调 LLM
（`ingest_as_paper` 例外：SI 没有抽取结果，需要抽取一次；`retry` 重新做内容识别）。
"""

from __future__ import annotations

from functools import reduce
from operator import or_
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from papernest.adapters.base import WorkMeta
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import is_valid_doi, normalize_doi
from papernest.core.state import ReviewItem
from papernest.services.context import ServiceContext
from papernest.services.ingest import build_system_prompt, extract_with_cache, prepare_main
from papernest.services.ingest_commit import (
    Applied,
    MainItem,
    Overrides,
    PaperRequest,
    SiRef,
    apply_finalized,
    apply_prepared,
    cleanup_sources,
    finalize_paper,
)
from papernest.services.ingest_meta import ingest_from_review
from papernest.services.ingest_resolve import Resolved, fields_from_work, resolve_metadata
from papernest.services.ingest_si import bind_to_existing, review_orphan
from papernest.services.ingest_web import load_web_request

DECIDERS = ("user:cli", "user:web", "user:gui", "agent:mcp")


class _Dec(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Skip(_Dec):
    action: Literal["skip"]


class Exclude(_Dec):
    action: Literal["exclude"]


class Keep(_Dec):
    action: Literal["keep"]


class IngestNew(_Dec):
    action: Literal["ingest"]


class MetaIngest(_Dec):
    """meta_check 的"入库"。`use` 只对 doi_mismatch 有意义：found 按查到的，candidate 按文件的。"""

    action: Literal["ingest"]
    use: Literal["found", "candidate"] | None = None


class IngestMeta(_Dec):
    action: Literal["ingest"]
    use: Literal["found", "candidate"] | None = None  # 只给 REST 的联合体用：meta_check 的 use
    year: int | None = None
    journal: str | None = None
    journal_abbr: str | None = None
    condensed_title: str | None = None
    title: str | None = None  # 只对网页条目生效，用于补标题；其他条目忽略并给警告


class UseDoi(_Dec):
    action: Literal["use_doi"]
    doi: str


class NoDoi(_Dec):
    action: Literal["no_doi"]


class Bind(_Dec):
    action: Literal["bind"]
    citekey: str


class IngestAsPaper(_Dec):
    action: Literal["ingest_as_paper"]


class Retry(_Dec):
    action: Literal["retry"]


def _union(*types: Any) -> Any:
    """按 action 判别的联合类型；只有一种时也加上判别器。"""
    return Annotated[reduce(or_, types), Field(discriminator="action")]


DECISION_MODELS: dict[str, TypeAdapter[Any]] = {
    "duplicate": TypeAdapter(_union(Skip, IngestNew, Exclude)),
    "doi_unverified": TypeAdapter(_union(UseDoi, NoDoi, Skip, Exclude)),
    "si_pairing": TypeAdapter(_union(Bind, IngestAsPaper, Retry, Skip, Exclude)),
    "metadata_missing": TypeAdapter(_union(IngestMeta, Skip, Exclude)),
    "non_journal": TypeAdapter(_union(IngestNew, Skip, Exclude)),
    "needs_ocr": TypeAdapter(_union(Skip, Keep, Exclude)),
    # 10e：题录入库的核对与疑似重复（第 5.4 节）
    "meta_check": TypeAdapter(_union(MetaIngest, Skip)),
    # 10e 新类型：裁决解析随后续段落实现（resolve 暂报 NOT_SUPPORTED）
    "fulltext_rewrite": TypeAdapter(_union(Keep, Skip)),
}
# 这些类型的条目没有 payload["source"]，resolve 走专门的分支（尚未实现）
NOT_YET_RESOLVABLE = frozenset({"fulltext_rewrite"})
ACTIONS = {
    "duplicate": ["skip", "ingest", "exclude"],
    "doi_unverified": ["use_doi", "no_doi", "skip", "exclude"],
    "si_pairing": ["bind", "ingest_as_paper", "retry", "skip", "exclude"],
    "metadata_missing": ["ingest", "skip", "exclude"],
    "non_journal": ["ingest", "skip", "exclude"],
    "needs_ocr": ["skip", "keep", "exclude"],
    "meta_check": ["ingest", "skip"],
    "fulltext_rewrite": ["keep", "skip"],
}


# 对外（REST）用的全部裁决体：IngestNew 是 IngestMeta 的子集（所有字段可选），故不单列。
# 具体某个条目允许哪些 action 仍由 resolve() 按 kind 校验。
AnyDecision = Annotated[
    Skip | Exclude | Keep | IngestMeta | UseDoi | NoDoi | Bind | IngestAsPaper | Retry,
    Field(discriminator="action"),
]


class ResolveResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item: ReviewItem
    citekey: str | None = None
    ledger_outcome: str | None = None
    warnings: list[str] = Field(default_factory=list)


# ---- 列出与查看 ----


def list_items(
    ctx: ServiceContext, *, status: str = "open", kind: str | None = None
) -> list[ReviewItem]:
    """`status` 取 open | resolved | dismissed | all。"""
    if status not in ("open", "resolved", "dismissed", "all"):
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, f"未知的审核状态：{status}")
    if kind is not None and kind not in DECISION_MODELS:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, f"未知的审核类型：{kind}")
    return ctx.state.review_list(
        status=None if status == "all" else status,  # type: ignore[arg-type]
        kind=kind,  # type: ignore[arg-type]
    )


def get_item(ctx: ServiceContext, item_id: str) -> ReviewItem:
    item = ctx.state.review_get(item_id)
    if item is None:
        raise PaperNestError(
            ErrorCode.REVIEW_NOT_FOUND, f"找不到审核条目：{item_id}", {"id": item_id}
        )
    return item


# ---- 裁决 ----


def _parse(item: ReviewItem, decision: dict[str, Any]) -> _Dec:
    try:
        return DECISION_MODELS[item.kind].validate_python(decision)  # type: ignore[no-any-return]
    except ValidationError as e:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"裁决不合法：{item.kind} 条目可选的 action 是 {', '.join(ACTIONS[item.kind])}"
            f"（{e.error_count()} 处错误）",
            {"kind": item.kind, "actions": ACTIONS[item.kind]},
        ) from e


def parse_decision(item: ReviewItem, decision: dict[str, Any]) -> BaseModel:
    """按条目类型校验决定体（预览与执行共用）；不合法报 invalid_argument。"""
    return _parse(item, decision)


def _source(item: ReviewItem) -> tuple[Path, str, str]:
    s = item.payload["source"]
    return Path(s["path"]), s["sha256"], s["original_name"]


def _si_refs(item: ReviewItem) -> list[SiRef]:
    return [SiRef(Path(s["path"]), s["sha256"]) for s in item.payload.get("si", [])]


def _require_files(paths: list[Path]) -> None:
    for p in paths:
        if not p.is_file():
            raise PaperNestError(ErrorCode.SOURCE_MISSING, f"源文件不存在：{p}", {"path": str(p)})


def _drop_ledger(ctx: ServiceContext, item: ReviewItem) -> None:
    """撤回这个条目对台账的占位：主文件与随它的 SI 都回到"待处理"。"""
    _path, sha, _name = _source(item)
    ctx.state.ledger_delete(sha)
    for s in _si_refs(item):
        ctx.state.ledger_delete(s.sha256)


def _close_without_ingest(
    ctx: ServiceContext, item: ReviewItem, outcome: str, citekey: str | None, detail: str
) -> list[str]:
    path, sha, name = _source(item)
    ctx.state.ledger_put(sha, name, outcome, citekey, detail)  # type: ignore[arg-type]
    for s in _si_refs(item):
        ctx.state.ledger_delete(s.sha256)
    return cleanup_sources(ctx, [path])


def _load_request(ctx: ServiceContext, item: ReviewItem) -> PaperRequest:
    """从 payload、抽取缓存与源文件还原一次落盘所需的全部输入。"""
    path, sha, name = _source(item)
    web = item.payload["source"].get("web")
    if web is not None and web.get("kind") == "webpage":
        return load_web_request(ctx, item.payload, item.job_id)
    si = _si_refs(item)
    _require_files([path, *(s.path for s in si)])
    cfg = ctx.library.config
    with_text = ctx.require_pdf_text().extract(path)
    ref = item.payload.get("extract_ref")
    if ref is None:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, "该条目没有抽取记录，无法入库", {"id": item.id}
        )
    section_ids = [s.id for s in cfg.note.sections]
    cached = ctx.state.extract_cache_get(ref["sha256"], ref["prompt_version"], ref["model"])
    from papernest.prompts import ingest_extract

    schema = ingest_extract.schema_for(section_ids)
    extraction = None
    if cached is not None:
        try:
            extraction = schema.model_validate(cached)
        except ValueError:
            extraction = None
    if extraction is None:  # 缓存被清过：只好重新抽取一次
        extraction = extract_with_cache(
            ctx, sha, with_text.text(), build_system_prompt(ctx), section_ids, item.job_id
        )
    raw = item.payload.get("resolved")
    resolved = (
        Resolved.model_validate(raw)
        if raw is not None
        else resolve_metadata(ctx, extraction, Path(name).stem)
    )
    return PaperRequest(
        item=MainItem(path, sha, name, si, url=(web or {}).get("url")),
        extraction=extraction,
        resolved=resolved,
        text=with_text.text(),
        job_id=item.job_id,
        extract_ref=ref,
    )


def _adopt_doi(ctx: ServiceContext, req: PaperRequest, doi: str) -> Resolved:
    res = req.resolved.model_copy(deep=True)
    stem = Path(req.item.name).stem
    work: WorkMeta | None = None
    if res.found_work is not None and doi == res.found_doi:
        work = WorkMeta.model_validate(res.found_work)
    elif doi != res.extracted_doi and ctx.crossref is not None:
        try:
            work = ctx.crossref.by_doi(doi)
        except PaperNestError as e:
            if e.code != ErrorCode.EXTERNAL_SERVICE:
                raise
    if work is not None:
        fields = fields_from_work(req.extraction, work, stem)
        res = res.model_copy(update={**fields, "source": "crossref_doi", "doi_status": "verified"})
        res.warnings.append(f"已按审核采用 DOI {doi}，元数据取自 Crossref")
    else:
        res.doi = doi
        res.doi_status = "unverified"
        res.source = "llm"
        res.warnings.append(f"已按审核采用 DOI {doi}，Crossref 未核实")
    return res


def _result(
    ctx: ServiceContext,
    item: ReviewItem,
    dec: _Dec,
    decided_by: str,
    applied: Applied | None,
    *,
    ledger_outcome: str | None = None,
    citekey: str | None = None,
    warnings: list[str] | None = None,
    dismissed: bool = False,
) -> ResolveResult:
    warns = list(warnings or [])
    if applied is not None:
        warns += applied.warnings
        citekey = citekey or applied.citekey
        ledger_outcome = ledger_outcome or applied.ledger_outcome
        if applied.outcome == "review":
            warns.append(
                f"裁决后又发现新问题，已新建审核条目 {applied.review_id}（{applied.review_kind}）"
            )
        if applied.outcome == "error":
            raise PaperNestError(
                applied.error_code or ErrorCode.INTERNAL, applied.error_message or "入库失败"
            )
    closed = ctx.state.review_resolve(
        item.id, dec.model_dump(mode="json", exclude_none=True), decided_by, dismissed=dismissed
    )
    return ResolveResult(
        item=closed, citekey=citekey, ledger_outcome=ledger_outcome, warnings=warns
    )


def _ingest_request(
    ctx: ServiceContext, item: ReviewItem, req: PaperRequest, ov: Overrides
) -> Applied:
    return apply_finalized(ctx, req, finalize_paper(ctx, req, ov))


def check_meta_decision(item: ReviewItem, dec: BaseModel) -> None:
    """meta_check 的"入库"决定体检查（预览与执行共用）：doi_mismatch 必须说明采用哪一边。"""
    if (
        isinstance(dec, MetaIngest)
        and item.payload.get("reason") == "doi_mismatch"
        and dec.use is None
    ):
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            "doi_mismatch 条目入库要用 use 指明：found（按查到的）或 candidate（按文件的）",
            {"id": item.id, "actions": ["found", "candidate"]},
        )


def _resolve_meta_check(
    ctx: ServiceContext, item: ReviewItem, dec: _Dec, decided_by: str
) -> ResolveResult:
    """题录入库的审核（规格 10e 第 5.4 节）：跳过只关条目；入库同步建条目（可能调一次 P12）。"""
    dumped = dec.model_dump(mode="json", exclude_none=True)
    if isinstance(dec, Skip):
        return ResolveResult(item=ctx.state.review_resolve(item.id, dumped, decided_by))
    assert isinstance(dec, MetaIngest)
    check_meta_decision(item, dec)
    res = ingest_from_review(ctx, item.payload, dec.use, job_id=item.job_id)
    closed = ctx.state.review_resolve(item.id, dumped, decided_by)
    return ResolveResult(
        item=closed, citekey=res.citekey or res.duplicate_of, warnings=list(res.warnings)
    )


def resolve(
    ctx: ServiceContext, item_id: str, decision: dict[str, Any], decided_by: str
) -> ResolveResult:
    if decided_by not in DECIDERS:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, f"decided_by 只能是 {', '.join(DECIDERS)}")
    item = get_item(ctx, item_id)
    dec = _parse(item, decision)
    if item.status != "open":
        raise PaperNestError(
            ErrorCode.REVIEW_CLOSED,
            f"审核条目已处理（{item.status}）：{item_id}",
            {"id": item_id, "status": item.status},
        )
    if item.kind in NOT_YET_RESOLVABLE:
        raise PaperNestError(
            ErrorCode.NOT_SUPPORTED,
            f"暂不支持裁决 {item.kind} 类型的审核条目。",
            {"id": item_id, "kind": item.kind},
        )
    if item.kind == "meta_check":  # 题录条目没有源文件，不走下面的台账与来源清理
        return _resolve_meta_check(ctx, item, dec, decided_by)
    path, sha, name = _source(item)

    # ---- 不入库的裁决 ----
    if isinstance(dec, Exclude):
        warns = _close_without_ingest(ctx, item, "excluded", None, "review_exclude")
        return _result(ctx, item, dec, decided_by, None, ledger_outcome="excluded", warnings=warns)
    if isinstance(dec, Keep):
        _drop_ledger(ctx, item)
        return _result(ctx, item, dec, decided_by, None, dismissed=True)
    if isinstance(dec, Skip):
        if item.kind == "duplicate":
            match = item.payload.get("match")
            warns = _close_without_ingest(ctx, item, "duplicate", match, "review_skip")
            return _result(
                ctx, item, dec, decided_by, None,
                ledger_outcome="duplicate", citekey=match, warnings=warns,
            )  # fmt: skip
        warns = _close_without_ingest(ctx, item, "skipped", None, "review_skip")
        return _result(ctx, item, dec, decided_by, None, ledger_outcome="skipped", warnings=warns)

    # ---- SI 归属 ----
    if item.kind == "si_pairing":
        _require_files([path])
        if isinstance(dec, Bind):
            applied = bind_to_existing(ctx, dec.citekey, path, sha, name)
            return _result(ctx, item, dec, decided_by, applied)
        if isinstance(dec, Retry):
            with ctx.library.write_lock():
                ctx.index.sync()  # 主论文可能是刚入库的
            applied = review_orphan(ctx, path, sha, name, item.job_id)
            return _result(ctx, item, dec, decided_by, applied)
        assert isinstance(dec, IngestAsPaper)
        main = MainItem(path, sha, name, [])
        prep = prepare_main(
            ctx,
            main,
            system=build_system_prompt(ctx),
            job_id=item.job_id,
            skip_non_journal=False,
        )
        applied = apply_prepared(ctx, prep, item.job_id, raise_errors=True)
        return _result(ctx, item, dec, decided_by, applied)

    # ---- 入库类 ----
    req = _load_request(ctx, item)
    ov = Overrides()
    extra_warns: list[str] = []
    if isinstance(dec, UseDoi):
        doi = normalize_doi(dec.doi)
        if not is_valid_doi(doi):
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, f"DOI 格式不合法：{dec.doi}")
        assert doi is not None
        req.resolved = _adopt_doi(ctx, req, doi)
    elif isinstance(dec, NoDoi):
        res = req.resolved.model_copy(deep=True)
        res.doi, res.doi_status, res.source = None, "none", "llm"
        res.warnings.append("已按审核不使用 DOI")
        req.resolved = res
    elif isinstance(dec, IngestMeta):
        if dec.title and req.item.kind != "webpage":
            extra_warns.append("title 只对网页条目生效，已忽略")
        if dec.use is not None:
            extra_warns.append("use 只对 meta_check 条目有意义，已忽略")
        ov = Overrides(
            year=dec.year,
            journal=dec.journal,
            journal_abbr=dec.journal_abbr,
            condensed_title=dec.condensed_title,
            title=dec.title,
            accept_missing=True,
        )
    elif isinstance(dec, IngestNew):
        if item.kind == "duplicate":
            match = item.payload.get("match")
            ov = Overrides(exclude=frozenset([match] if match else []))
        else:  # non_journal
            ov = Overrides(accept_missing=True)
    else:  # pragma: no cover - 判别联合已穷尽
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "不支持的 action")
    applied = _ingest_request(ctx, item, req, ov)
    return _result(ctx, item, dec, decided_by, applied, warnings=extra_warns)
