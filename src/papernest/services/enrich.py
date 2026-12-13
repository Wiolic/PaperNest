"""卷期页补齐：迁移不触网，卷期页留空，这里从 Crossref 补（规格 04 第 8 节）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from papernest.adapters.base import WorkMeta
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.note_io import dump_note, read_note
from papernest.core.textsim import title_similarity
from papernest.services.context import ServiceContext
from papernest.services.jobs import JobHandle, NullJob

_FILL_FIELDS = ("volume", "issue", "pages")

SkipReason = Literal[
    "no_doi",
    "not_found",
    "title_mismatch",
    "network_error",
    "nothing_to_fill",
    "note_invalid",
    "changed",
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EnrichChange(_Model):
    citekey: str
    fields: dict[str, tuple[str | None, str | None]]  # 字段 → (现值, 新值)
    source_doi: str | None = None
    similarity: float | None = None


class EnrichSkip(_Model):
    citekey: str
    reason: SkipReason
    detail: str = ""


class JournalAbbrFill(_Model):
    """期刊缩写回填：journals.yaml 里该期刊条目的 iso_abbr 为空，Crossref 给了缩写。"""

    journal: str  # journals.yaml 里的规范全名
    iso_abbr: str


class EnrichPlan(_Model):
    changes: list[EnrichChange]
    skipped: list[EnrichSkip]
    journal_abbrs: list[JournalAbbrFill] = []


class EnrichResult(_Model):
    written: list[str]
    failed: list[EnrichSkip]
    journal_abbrs: list[JournalAbbrFill] = []  # 实际写入词表的缩写


def _blank(v: str | None) -> bool:
    return v is None or not v.strip()


def looks_like_iso_abbr(short: str, full: str) -> bool:
    """Crossref 的 short-container-title 不一定是 ISO 4：Wiley 常给 "Adv Funct Materials"、
    "Intl J of Energy Research"，甚至全称（阶段 10 验收发现）。ISO 4 缩写的缩略词带句点，
    所以要求含句点且比全名短；不合格宁可留空（样式回退印全称）。"""
    s = short.strip()
    return bool(s) and "." in s and len(s) < len(full.strip())


_STOP = {"&", "&amp;", "and", "of", "the", "for", "in", "on", "-"}


def add_iso_periods(short: str, full: str) -> str:
    """Crossref 常把 ISO 缩写的句点去掉（"Nat Catal"、"Angew Chem Int Ed"）。短名无句点时，
    若每个词依次是全名某词的前缀，就给缩短了的词补句点；有长于 6 字母却未缩的词
    （"Materials"，Wiley 截断的特征）则原样返回，交给 looks_like_iso_abbr 拒绝。"""
    s = short.strip()
    if not s or "." in s:
        return s
    full_words = [w for w in full.replace(",", " ").split() if w.casefold() not in _STOP]
    out: list[str] = []
    j = 0
    for w in s.split():
        if w.casefold() in _STOP:
            continue
        while j < len(full_words) and not full_words[j].casefold().startswith(w.casefold()):
            j += 1
        if j == len(full_words):
            return s
        fw = full_words[j]
        j += 1
        if len(w) < len(fw):
            out.append(w + ".")
        elif len(w) > 6:
            return s
        else:
            out.append(w)
    return " ".join(out)


def _pick_abbrs(votes: dict[str, list[str]]) -> list[JournalAbbrFill]:
    """同一期刊多篇给出的缩写：取出现次数最多的，平局取第一次见到的。"""
    out: list[JournalAbbrFill] = []
    for journal, abbrs in votes.items():
        counts: dict[str, int] = {}
        for a in abbrs:
            counts[a] = counts.get(a, 0) + 1
        best = max(counts.values())
        out.append(
            JournalAbbrFill(journal=journal, iso_abbr=next(a for a in abbrs if counts[a] == best))
        )
    return out


def plan_enrich(
    ctx: ServiceContext,
    citekeys: list[str] | None,
    *,
    find_doi: bool = False,
    overwrite: bool = False,
    job: JobHandle | None = None,
) -> EnrichPlan:
    job = job or NullJob()
    crossref = ctx.require_crossref()
    cfg = ctx.library.config
    threshold = cfg.ingest.crossref_title_threshold
    targets = list(citekeys) if citekeys is not None else ctx.library.list_citekeys()
    changes: list[EnrichChange] = []
    skipped: list[EnrichSkip] = []
    abbr_votes: dict[str, list[str]] = {}  # 期刊规范全名 → Crossref 给出的缩写（按出现顺序）

    for i, ck in enumerate(targets, 1):
        job.check_cancelled()
        job.progress(i, len(targets), ck)
        path = ctx.library.note_path(ck)
        if not path.is_file():
            raise PaperNestError(ErrorCode.CITEKEY_NOT_FOUND, f"找不到文献：{ck}", {"citekey": ck})
        try:
            paper = read_note(path, cfg.note.sections).paper
        except PaperNestError as e:
            skipped.append(EnrichSkip(citekey=ck, reason="note_invalid", detail=e.message))
            continue

        work: WorkMeta | None
        similarity: float | None
        try:
            if paper.doi:
                work = crossref.by_doi(paper.doi)
                if work is None:
                    skipped.append(EnrichSkip(citekey=ck, reason="not_found"))
                    continue
                similarity = title_similarity(paper.title, work.title)
                if similarity < threshold:
                    # DOI 可能张冠李戴，不提议任何改动
                    skipped.append(
                        EnrichSkip(
                            citekey=ck,
                            reason="title_mismatch",
                            detail=f"相似度 {similarity:.2f}；Crossref 标题：{work.title}",
                        )
                    )
                    continue
            else:
                if not find_doi:
                    skipped.append(EnrichSkip(citekey=ck, reason="no_doi"))
                    continue
                match = crossref.search_title(paper.title, threshold=threshold)
                if match is None:
                    skipped.append(EnrichSkip(citekey=ck, reason="not_found"))
                    continue
                work, similarity = match.work, match.similarity
        except PaperNestError as e:
            if e.code != ErrorCode.EXTERNAL_SERVICE:
                raise
            skipped.append(EnrichSkip(citekey=ck, reason="network_error", detail=e.message))
            continue

        entry = ctx.vocab.journal(paper.journal)
        short = add_iso_periods(work.journal_short or "", entry.name) if entry else ""
        if (
            entry is not None
            and _blank(entry.iso_abbr)
            and looks_like_iso_abbr(short, entry.name)
            and short.casefold() not in {entry.name.casefold(), (paper.journal or "").casefold()}
        ):
            abbr_votes.setdefault(entry.name, []).append(short)

        fields: dict[str, tuple[str | None, str | None]] = {}
        for name in _FILL_FIELDS:
            new = getattr(work, name)
            cur = getattr(paper, name)
            if _blank(new):
                continue
            if _blank(cur) or (overwrite and cur != new):
                fields[name] = (cur, new)
        if find_doi and paper.doi is None and work.doi:
            fields["doi"] = (None, work.doi)
        if not fields:
            skipped.append(EnrichSkip(citekey=ck, reason="nothing_to_fill"))
            continue
        changes.append(
            EnrichChange(
                citekey=ck, fields=fields, source_doi=work.doi or paper.doi, similarity=similarity
            )
        )
    return EnrichPlan(changes=changes, skipped=skipped, journal_abbrs=_pick_abbrs(abbr_votes))


def _apply_journal_abbrs(
    ctx: ServiceContext, fills: list[JournalAbbrFill]
) -> list[JournalAbbrFill]:
    """只填空值，绝不覆盖已有 iso_abbr；条目不存在则不新建。"""
    done: list[JournalAbbrFill] = []
    for f in fills:
        entry = ctx.vocab.journal(f.journal)
        if entry is not None and _blank(entry.iso_abbr):
            entry.iso_abbr = f.iso_abbr
            done.append(f)
    if done:
        ctx.vocab.save()
    return done


def apply_enrich(ctx: ServiceContext, plan: EnrichPlan) -> EnrichResult:
    written: list[str] = []
    failed: list[EnrichSkip] = []
    cfg = ctx.library.config
    with ctx.library.write_lock():
        for ch in plan.changes:
            path = ctx.library.note_path(ch.citekey)
            try:
                note = read_note(path, cfg.note.sections)
            except PaperNestError as e:
                failed.append(
                    EnrichSkip(citekey=ch.citekey, reason="note_invalid", detail=e.message)
                )
                continue
            stale = [
                name for name, (cur, _new) in ch.fields.items() if getattr(note.paper, name) != cur
            ]
            if stale:
                # 计划生成后用户手改过这些字段：不覆盖
                failed.append(
                    EnrichSkip(
                        citekey=ch.citekey,
                        reason="changed",
                        detail=f"笔记在预览后被修改（{', '.join(stale)}），已跳过",
                    )
                )
                continue
            paper = note.paper.model_copy(update={n: new for n, (_c, new) in ch.fields.items()})
            ctx.library.atomic_write(path, dump_note(note.model_copy(update={"paper": paper})))
            written.append(ch.citekey)
        filled = _apply_journal_abbrs(ctx, plan.journal_abbrs)
    if written:
        ctx.index.sync()
    return EnrichResult(written=written, failed=failed, journal_abbrs=filled)


class EnrichRequest(_Model):
    """REST 的补齐请求：citekeys 与 all 二选一。"""

    citekeys: list[str] | None = None
    all: bool = False
    find_doi: bool = False
    overwrite: bool = False


class EnrichOutcome(_Model):
    plan: EnrichPlan
    result: EnrichResult | None = None


def plan_enrich_request(ctx: ServiceContext, req: EnrichRequest) -> EnrichPlan:
    if bool(req.citekeys) == req.all:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "请给出 citekeys，或 all=true（二选一）")
    return plan_enrich(
        ctx, None if req.all else req.citekeys, find_doi=req.find_doi, overwrite=req.overwrite
    )


def apply_enrich_request(ctx: ServiceContext, req: EnrichRequest) -> EnrichOutcome:
    """服务端重算计划再写入，不采信客户端给的计划内容。"""
    plan = plan_enrich_request(ctx, req)
    result = apply_enrich(ctx, plan) if plan.changes or plan.journal_abbrs else None
    return EnrichOutcome(plan=plan, result=result)
