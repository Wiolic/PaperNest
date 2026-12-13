"""入库预览：参数、报告与计划模型，扫描来源并分类（规格 05 第 3.1、3.2 节）。

不调 LLM、不触网、不写库。
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import sha256_file
from papernest.services import si_pairing
from papernest.services.context import ServiceContext

CANDIDATE_EXTS = si_pairing.CANDIDATE_EXTS


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- 参数、预览、报告 ----


class IngestParams(_Model):
    sources: list[Path] = Field(default_factory=list)  # 空 = 库的 inbox/
    recursive: bool = True
    limit: int | None = None  # 本次最多处理多少篇主文献（不含 SI）
    skip_non_journal: bool | None = None  # None = 读配置


PlanStatus = Literal["pending", "processed", "awaiting_review", "claimed", "skipped"]
PlanRole = Literal["main", "si", "weak_si", "orphan_si"]


class PlanFile(_Model):
    path: Path
    name: str
    sha256: str
    role: PlanRole
    status: PlanStatus
    reason: str = ""  # 台账结果、same_batch_duplicate、limit 等
    detail: str = ""
    main: Path | None = None  # si / weak_si 所属的主文献
    main_sha256: str | None = None


class IngestPlan(_Model):
    sources: list[Path]
    files: list[PlanFile]
    llm_calls_estimate: int = 0

    @property
    def pending_mains(self) -> list[PlanFile]:
        return [f for f in self.files if f.role == "main" and f.status == "pending"]


class IngestedItem(_Model):
    citekey: str
    source: str
    path: str
    si: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class DuplicateItem(_Model):
    source: str
    path: str
    match: str | None
    layer: str  # doi_local | doi | title


class AttachedItem(_Model):
    """这份 PDF 被挂到了库里已有但没有主文件的条目上（规格 10e 第 6.1 节）。"""

    source: str
    path: str
    citekey: str
    layer: str  # doi_local | doi
    si: list[str] = Field(default_factory=list)
    review_id: str | None = None  # 条目的笔记不是全文笔记时开的 fulltext_rewrite 审核
    warnings: list[str] = Field(default_factory=list)


class SkippedItem(_Model):
    source: str
    path: str
    reason: str
    detail: str = ""


class ErrorItem(_Model):
    source: str
    path: str
    code: str
    message: str


class SiBoundItem(_Model):
    source: str
    path: str
    citekey: str
    dest: list[str] = Field(default_factory=list)


class IngestReport(_Model):
    ingested: list[IngestedItem] = Field(default_factory=list)
    si_bound: list[SiBoundItem] = Field(default_factory=list)  # 单独绑定到已有文献的孤儿 SI
    duplicates: list[DuplicateItem] = Field(default_factory=list)
    attached: list[AttachedItem] = Field(default_factory=list)  # 挂回已有条目（"已挂到 <citekey>"）
    review: list[str] = Field(default_factory=list)  # 新建的审核条目 id
    skipped: list[SkippedItem] = Field(default_factory=list)
    errors: list[ErrorItem] = Field(default_factory=list)
    llm_calls: int = 0  # 实际请求数，含重试与修正轮
    llm_repair_rounds: int = 0


# ---- 扫描（3.2） ----


def _sort_key(p: Path) -> tuple[str, str]:
    s = str(p)
    return (s.casefold(), s)


def _blocked(path: Path, lib_root: Path, inbox: Path) -> bool:
    """库根目录下除 inbox/ 以外的位置不扫描，免得把库自己的 papers/ 再入一遍。"""
    p = path.resolve()
    if p == lib_root or lib_root not in p.parents:
        return False
    return not (p == inbox or inbox in p.parents)


def _usable(name: str, size_of: Path) -> bool:
    if name.startswith(".") or name.startswith("~$"):
        return False
    try:
        return size_of.stat().st_size > 0
    except OSError:
        return False


def _collect(ctx: ServiceContext, params: IngestParams) -> dict[Path, list[Path]]:
    lib = ctx.library
    lib_root = lib.root.resolve()
    inbox = (lib.root / "inbox").resolve()
    exclude = {n.casefold() for n in lib.config.ingest.exclude_folder_names}
    sources = [Path(s) for s in params.sources] or [lib.root / "inbox"]
    groups: dict[Path, list[Path]] = {}
    seen: set[Path] = set()

    def consider(f: Path) -> None:
        if f.suffix.lower() not in CANDIDATE_EXTS or not _usable(f.name, f):
            return
        if _blocked(f, lib_root, inbox):
            return
        key = f.resolve()
        if key in seen:
            return
        seen.add(key)
        groups.setdefault(f.parent, []).append(f)

    for src in sources:
        if src.is_file():
            consider(src)
        elif src.is_dir():
            for dirpath, dirnames, filenames in os.walk(src):
                here = Path(dirpath)
                dirnames[:] = sorted(
                    d
                    for d in dirnames
                    if params.recursive
                    and d.casefold() not in exclude
                    and not _blocked(here / d, lib_root, inbox)
                )
                for fname in sorted(filenames):
                    consider(here / fname)
        else:
            raise PaperNestError(
                ErrorCode.SOURCE_MISSING, f"来源路径不存在：{src}", {"path": str(src)}
            )
    return groups


def _ledger_status(ctx: ServiceContext, sha: str) -> tuple[PlanStatus, str]:
    entry = ctx.state.ledger_get(sha)
    if entry is None:
        return "pending", ""
    if entry.outcome in ("ingested", "duplicate", "excluded", "attached"):
        return "processed", entry.outcome
    if entry.outcome == "pending_review":
        return "awaiting_review", entry.outcome
    if entry.outcome == "in_progress" and ctx.state.ledger_is_claimed(sha):
        return "claimed", entry.outcome
    return "pending", ""  # error、skipped、无记录、占用已失效


def plan_ingest(ctx: ServiceContext, params: IngestParams) -> IngestPlan:
    """不调 LLM、不触网、不写库。"""
    cfg = ctx.library.config.ingest
    groups = _collect(ctx, params)
    shas: dict[Path, str] = {}
    files: list[PlanFile] = []

    def sha_of(p: Path) -> str:
        if p not in shas:
            shas[p] = sha256_file(p)
        return shas[p]

    for folder in sorted(groups, key=_sort_key):
        members = sorted(groups[folder], key=_sort_key)
        pairing = si_pairing.classify_folder(members, cfg)
        main_of: dict[Path, Path] = {si: m for m, sis in pairing.pairs.items() for si in sis}
        weak_of: dict[Path, Path] = {si: m for m, si in pairing.weak.items()}
        orphan = set(pairing.unpaired_si)
        mains = set(pairing.mains)
        for p in members:
            sha = sha_of(p)
            status, reason = _ledger_status(ctx, sha)
            role: PlanRole
            main: Path | None = None
            if p in mains:
                role = "main"
            elif p in main_of:
                role, main = "si", main_of[p]
            elif p in weak_of:
                role, main = "weak_si", weak_of[p]
            elif p in orphan:
                role = "orphan_si"
            else:  # 其他扩展名已在收集时过滤；保守起见当孤儿 SI
                role = "orphan_si"
            files.append(
                PlanFile(
                    path=p,
                    name=p.name,
                    sha256=sha,
                    role=role,
                    status=status,
                    reason=reason,
                    main=main,
                    main_sha256=sha_of(main) if main else None,
                )
            )

    by_path = {f.path: f for f in files}
    # 强配对 SI 的主文献：待处理 → 跟随；已入库 → 直接绑定；其他情形按孤儿 SI 内容识别
    for f in files:
        if f.role == "si" and f.status == "pending" and f.main is not None:
            main_file = by_path[f.main]
            if main_file.status == "pending":
                continue
            ledger = ctx.state.ledger_get(main_file.sha256)
            if not (ledger and ledger.outcome in ("ingested", "attached") and ledger.citekey):
                f.role, f.main, f.main_sha256 = "orphan_si", None, None

    # 同批内容相同的第二份文件：预览阶段就合并（STATUS 第 62 条裁决）
    first: dict[str, PlanFile] = {}
    for f in files:
        if f.sha256 in first:
            if f.status == "pending":
                f.status, f.reason = "skipped", "same_batch_duplicate"
                f.detail = f"与 {first[f.sha256].path} 内容相同"
        else:
            first[f.sha256] = f

    if params.limit is not None:
        kept = 0
        deferred: set[Path] = set()
        for f in files:
            if f.role == "main" and f.status == "pending":
                if kept < params.limit:
                    kept += 1
                else:
                    f.status, f.reason = "skipped", "limit"
                    deferred.add(f.path)
        for f in files:
            if f.main in deferred and f.status == "pending":
                f.status, f.reason = "skipped", "limit"

    estimate = sum(
        1
        for f in files
        if f.status == "pending"
        and (f.role == "main" or (f.role == "orphan_si" and f.path.suffix.lower() != ".doc"))
    )
    return IngestPlan(
        sources=[Path(s) for s in params.sources], files=files, llm_calls_estimate=estimate
    )


# ---- inbox 列表（规格 06） ----


class InboxFile(_Model):
    path: str  # 相对 inbox/，正斜杠
    size: int
    modified: str  # 本地时间，ISO 格式，到秒


def list_inbox(ctx: ServiceContext) -> list[InboxFile]:
    """inbox/ 里 plan_ingest 会考虑的文件（沿用同一套扫描：扩展名、非空、忽略 .、~$ 开头）。"""
    inbox = ctx.library.root / "inbox"
    if not inbox.is_dir():
        return []
    out: list[InboxFile] = []
    for files in _collect(ctx, IngestParams()).values():
        for f in files:
            st = f.stat()
            out.append(
                InboxFile(
                    path=f.relative_to(inbox).as_posix(),
                    size=st.st_size,
                    modified=datetime.fromtimestamp(st.st_mtime).replace(microsecond=0).isoformat(),
                )
            )
    return sorted(out, key=lambda x: (x.path.casefold(), x.path))
