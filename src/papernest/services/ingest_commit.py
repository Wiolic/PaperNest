"""单篇文献的落盘：查重、元数据缺失检查、citekey 与词表、组装笔记、原子提交、来源清理与台账。

入库任务的串行段（规格 05 第 3.3 节第 7–11 步）与审核裁决（第 10 节）共用这里的函数。
调用方不需要持有写锁：`finalize_paper` 自己加锁（同线程可重入）。
"""

from __future__ import annotations

import copy
import os
import re
import traceback
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from papernest.core import citekey as ck_mod
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import EntryType, Note, Paper, PaperType, Section, Status
from papernest.core.note_io import dump_note
from papernest.core.textsim import is_missing_title
from papernest.core.vocab import Vocab
from papernest.prompts.ingest_extract import IngestExtraction
from papernest.services import attach, dedupe
from papernest.services.context import ServiceContext
from papernest.services.ingest_resolve import Resolved, clean_year
from papernest.services.jobs import scrub_text
from papernest.services.si_pairing import si_name


def strip_heading_echo(heading: str, content: str) -> str:
    """模型有时在小节正文开头重复小节标题（"值得追的参考文献：1) ..."），去掉这一前缀。"""
    m = re.match(rf"\s*{re.escape(heading)}\s*[：:]?\s*", content)
    if m is None or m.end() >= len(content.rstrip()):
        return content
    return content[m.end() :]


_STOP_WORDS = frozenset(
    {"a", "an", "the", "of", "in", "on", "for", "and", "or", "to", "by", "with"}
    | {"from", "at", "as", "via", "using", "toward", "towards", "is", "are"}
)


def log_internal_error(ctx: ServiceContext, job_id: str | None, name: str) -> None:
    """单篇 internal 错误的 traceback 写进任务日志（规格 03：不含密钥）；写日志失败不影响批次。"""
    if not job_id:
        return
    with suppress(Exception):
        ctx.state.job_log(job_id, scrub_text(f"[{name}] internal 错误\n{traceback.format_exc()}"))


@dataclass(frozen=True)
class SiRef:
    path: Path
    sha256: str


@dataclass
class MainItem:
    path: Path
    sha256: str
    name: str
    si: list[SiRef] = field(default_factory=list)
    # 网址入库（规格 10b）：url 写进笔记；kind="webpage" 表示 path 是抓到的 HTML 快照，
    # 落盘时 entry_type 强制为 webpage 并写 accessed
    url: str | None = None
    accessed: date | None = None
    kind: Literal["file", "webpage"] = "file"


def web_source(item: MainItem) -> dict[str, Any] | None:
    """审核 payload 里记下的网址入库信息；普通文件没有。"""
    if item.url is None and item.kind == "file":
        return None
    return {
        "url": item.url,
        "accessed": item.accessed.isoformat() if item.accessed else None,
        "kind": item.kind,
    }


@dataclass
class PaperRequest:
    item: MainItem
    extraction: IngestExtraction
    resolved: Resolved
    text: str
    job_id: str | None = None
    extract_ref: dict[str, Any] | None = None
    pages: int = 0  # 页数；挂回 PDF 时写进 fulltext_rewrite 审核（审核裁决重建的请求里为 0）


@dataclass
class Overrides:
    """审核裁决带来的修改与放行。"""

    year: int | None = None
    journal: str | None = None
    journal_abbr: str | None = None
    condensed_title: str | None = None
    title: str | None = None  # 只对网页条目生效：补标题（metadata_missing 的 title 原因）
    accept_missing: bool = False  # 年份、期刊缺失时直接按 unknown 生成，不再进审核
    exclude: frozenset[str] = frozenset()  # 查重时排除这些 citekey


@dataclass
class Finalized:
    outcome: Literal["ingested", "duplicate", "review", "attached"]
    citekey: str | None = None
    si_files: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    match: str | None = None
    layer: str | None = None
    review_kind: str | None = None
    review_extra: dict[str, Any] = field(default_factory=dict)
    review_message: str = ""


@dataclass
class Prepared:
    """并行段每篇主文献的产出；串行段据此落盘或建审核条目。"""

    item: MainItem
    kind: Literal["ready", "duplicate_local", "needs_ocr", "non_journal", "error"]
    text: str = ""
    page_count: int = 0
    char_count: int = 0
    extraction: IngestExtraction | None = None
    resolved: Resolved | None = None
    extract_ref: dict[str, Any] | None = None
    match: str | None = None
    error_code: str = ""
    error_message: str = ""


@dataclass
class Applied:
    outcome: Literal["ingested", "duplicate", "review", "error", "attached"]
    citekey: str | None = None
    review_id: str | None = None
    review_kind: str | None = None
    ledger_outcome: str | None = None
    si_files: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    match: str | None = None
    layer: str | None = None
    error_code: str = ""
    error_message: str = ""
    si_only: bool = False  # 只是把 SI 绑到已有文献，没有新文献


# ---- 审核 payload ----


def make_payload(
    *,
    path: Path,
    sha256: str,
    name: str,
    si: Iterable[SiRef],
    job_id: str | None,
    extract_ref: dict[str, Any] | None,
    resolved: Resolved | None,
    message: str,
    extra: dict[str, Any] | None = None,
    web: dict[str, Any] | None = None,
) -> dict[str, Any]:
    source: dict[str, Any] = {"path": str(path), "sha256": sha256, "original_name": name}
    if web is not None:
        source["web"] = web
    payload: dict[str, Any] = {
        "source": source,
        "job_id": job_id,
        "extract_ref": extract_ref,
        "resolved": resolved.model_dump(mode="json") if resolved else None,
        "si": [{"path": str(s.path), "sha256": s.sha256} for s in si],
        "message": message,
    }
    payload.update(extra or {})
    return payload


# ---- citekey ----


def _fallback_condensed(title: str) -> str:
    words = [w for w in re.findall(r"[A-Za-z0-9]+", title) if w.lower() not in _STOP_WORDS]
    return ck_mod.condense_words(words[:5], ck_mod.DEFAULT_PRESERVE)


def _has_alnum(s: str | None) -> bool:
    return bool(s and re.search(r"[A-Za-z0-9]", s))


def known_citekeys(ctx: ServiceContext) -> set[str]:
    known = set(ctx.library.known_citekeys())
    known.update(e.citekey for e in ctx.state.ledger_list() if e.citekey)
    return known


class _NeedReview(Exception):
    def __init__(self, kind: str, extra: dict[str, Any], message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.extra = extra
        self.message = message


def _journal_abbr(
    vocab: Vocab, journal: str | None, suggested: str | None, override: str | None
) -> str | None:
    """词表里有就用词表的；没有就把建议缩写登记为 unreviewed。无法确定时抛 _NeedReview。"""
    if not journal:
        return None
    known = vocab.journal_abbr(journal)
    if known:
        return known
    raw = override if override else suggested
    abbr = re.sub(r"[^A-Za-z0-9]", "", raw or "")
    current = {"journal": journal, "journal_abbr": abbr or None}
    if not abbr:
        raise _NeedReview(
            "metadata_missing",
            {"reason": "abbr_missing", "current": current},
            f"期刊「{journal}」不在词表里，且没有可用的缩写，请指定 journal_abbr。",
        )
    try:
        vocab.add_journal(journal, abbr, unreviewed=True)
    except PaperNestError as e:
        if e.code != ErrorCode.VOCAB_CONFLICT:
            raise
        raise _NeedReview(
            "metadata_missing",
            {"reason": "abbr_conflict", "current": current, "conflict": e.message},
            f"期刊缩写 {abbr} 已被别的期刊占用（{e.message}），请指定另一个 journal_abbr。",
        ) from e
    return abbr


# 非期刊条目在出处不在词表时的 citekey 中段（规格 10 第 0.1 节）
_FALLBACK_ABBR = {
    "conference": "Conf",
    "preprint": "Preprint",
    "chapter": "Chapter",
    "book": "Book",
    "thesis": "Thesis",
    "webpage": "Web",
    "other": None,  # 写 unknown
}


def citekey_abbr(
    vocab: Vocab, entry_type: str, journal: str | None, suggested: str | None, override: str | None
) -> str | None:
    """citekey 的出处缩写位。article/review 走期刊规则；其余类型出处不由 LLM 建议、不收编进词表。"""
    if entry_type in ("article", "review"):
        return _journal_abbr(vocab, journal, suggested, override)
    known = vocab.journal_abbr(journal)
    return known if known else _FALLBACK_ABBR.get(entry_type)


def build_citekey(
    ctx: ServiceContext,
    vocab: Vocab,
    ex: IngestExtraction,
    res: Resolved,
    ov: Overrides,
    entry_type: str | None = None,
) -> str:
    abbr = citekey_abbr(
        vocab, entry_type or ex.entry_type, res.journal, ex.journal_abbr, ov.journal_abbr
    )
    condensed = ov.condensed_title or ex.condensed_title
    if not _has_alnum(condensed):
        condensed = _fallback_condensed(res.title)
    base = ck_mod.build(res.year, abbr, condensed or "Paper")
    return ck_mod.uniquify(base, known_citekeys(ctx))


# ---- 组装笔记 ----


def _dedup(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for s in items:
        s = s.strip()
        if s and s.casefold() not in seen:
            seen.add(s.casefold())
            out.append(s)
    return out


def build_note(
    ctx: ServiceContext,
    vocab: Vocab,
    ex: IngestExtraction,
    res: Resolved,
    citekey: str,
    si_files: list[str],
    *,
    entry_type: str | None = None,
    url: str | None = None,
    accessed: date | None = None,
) -> Note:
    tags: list[str] = []
    for raw in ex.tags:
        name, known = vocab.normalize_tag(raw)
        if not known:
            vocab.add_tag(name, unreviewed=True)
        tags.append(name)
    characterization, unmapped, _ = vocab.absorb_characterization(ex.characterization)
    try:
        paper = Paper(
            citekey=citekey,
            title=res.title,
            authors=res.authors,
            year=res.year,
            journal=res.journal,
            doi=res.doi,
            volume=res.volume,
            issue=res.issue,
            pages=res.pages,
            url=url,
            accessed=accessed,
            entry_type=EntryType(entry_type or ex.entry_type),
            type=PaperType(ex.type) if ex.type else None,
            tags=_dedup(tags),
            keywords=_dedup(ex.keywords),
            methods=ex.methods,
            characterization=_dedup(characterization),
            characterization_unmapped=_dedup(unmapped),
            system=ex.system,
            status=Status.SKIMMED,
            rating=None,
            related=[],
            si_files=si_files,
            added=datetime.now().replace(microsecond=0),
        )
    except ValidationError as e:
        raise PaperNestError(
            ErrorCode.NOTE_INVALID, f"组装笔记失败：{e.errors(include_url=False)[0]['msg']}"
        ) from e
    sections = [
        Section(
            id=s.id,
            heading=s.heading,
            content=strip_heading_echo(s.heading, ex.sections.get(s.id, "")),
        )
        for s in ctx.library.config.note.sections
    ]
    return Note(paper=paper, sections=sections)


# ---- 来源清理（9.3） ----


def cleanup_sources(ctx: ServiceContext, paths: Iterable[Path]) -> list[str]:
    """只清理库 inbox/ 内的文件（进回收区）；库外一律不动。返回警告。"""
    lib = ctx.library
    inbox = (lib.root / "inbox").resolve()
    targets: list[Path] = []
    for p in paths:
        p = Path(p)
        if p.is_file() and inbox in p.resolve().parents:
            targets.append(p)
    if not targets:
        return []
    try:
        lib.trash(targets, "ingest-inbox")
    except (OSError, PaperNestError) as e:
        return [f"清理 inbox 里的来源文件失败：{e}"]
    for p in targets:
        prune_empty_parents(ctx, p)
    return []


def prune_empty_parents(ctx: ServiceContext, path: Path) -> None:
    """文件离开 inbox 后，顺着它的上级目录删空目录（到 inbox/ 为止，inbox 本身不删）。"""
    inbox = (ctx.library.root / "inbox").resolve()
    parent = Path(path).parent
    while parent.resolve() != inbox and inbox in parent.resolve().parents:
        try:
            os.rmdir(parent)  # 只删空目录
        except OSError:
            break
        parent = parent.parent


# ---- 单篇提交（9.2） ----


def finalize_paper(
    ctx: ServiceContext, req: PaperRequest, ov: Overrides | None = None
) -> Finalized:
    """串行段第 7–11 步。查重 / 缺失 / 缩写问题返回 review，落盘失败抛错（库内无残留）。"""
    ov = ov or Overrides()
    lib = ctx.library
    ex = req.extraction
    is_web = req.item.kind == "webpage"
    # 网页快照：P01 只会在论文类型里选，代码强制为 webpage（规格 10b 第 4 节）
    entry_type: str = "webpage" if is_web else ex.entry_type
    res = req.resolved.model_copy(deep=True)
    if ov.year is not None:
        res.year = clean_year(ov.year)
    if ov.journal:
        res.journal = ov.journal.strip() or res.journal
    if ov.title and is_web:
        res.title = ov.title.strip() or res.title

    def review(kind: str, message: str, **extra: Any) -> Finalized:
        return Finalized(
            outcome="review", review_kind=kind, review_message=message, review_extra=extra
        )

    with lib.write_lock():
        ctx.index.sync()  # 同一批先落盘的文献对后面可见

        if res.doi_status == "conflict":
            return review(
                "doi_unverified",
                "抽取到的 DOI 与 Crossref 按标题找到的 DOI 不一致，请确认用哪个。",
                extracted_doi=res.extracted_doi,
                found_doi=res.found_doi,
                extracted_crossref_title=res.crossref_doi_title,
                found_crossref_title=res.found_title,
                found_work=res.found_work,
            )

        verdict = dedupe.check(
            ctx, doi=res.doi, title=res.title, exclude=ov.exclude, url=req.item.url
        )
        if verdict.verdict == "duplicate":
            if verdict.layer == "doi" and verdict.match and _attachable_file(req.item):
                # 命中的条目没有主文件：这份 PDF 是它缺的那份（规格 10e 第 6.1 节）
                target = _attach_decision(ctx, verdict.match, res.doi)
                if target == "attach":
                    return Finalized(outcome="attached", citekey=verdict.match, layer="doi")
                if target == "ambiguous":
                    return review(
                        "duplicate",
                        f"{verdict.reason}，而且这个 DOI 对应多篇、命中的没有主文件，"
                        "请选择这份 PDF 的去向。",
                        match=verdict.match,
                        similarity=None,
                        layer="doi",
                        new_doi=res.doi,
                        match_doi=res.doi,
                        crossref={},
                    )
            return Finalized(
                outcome="duplicate", match=verdict.match, layer=verdict.layer or "title"
            )
        if verdict.verdict == "suspect":
            return review(
                "duplicate",
                f"{verdict.reason}，请确认是否重复。",
                match=verdict.match,
                similarity=verdict.similarity,
                layer=verdict.layer,
                new_doi=verdict.detail.get("new_doi"),
                match_doi=verdict.detail.get("match_doi"),
                crossref=verdict.detail,
            )
        warnings = list(res.warnings) + verdict.warnings

        # 非期刊条目没有出处时 citekey 走回退词，不必为此进审核
        needs_journal = entry_type in ("article", "review")
        if is_web:
            # 规格 10b 3.3：网页只看标题；年份可缺，出处至少有主机名
            if not ov.accept_missing and is_missing_title(res.title):
                return review(
                    "metadata_missing",
                    "元数据缺失（标题），请补充或接受 unknown。",
                    reason="title",
                    current={"title": res.title, "year": res.year, "journal": res.journal},
                )
        elif not ov.accept_missing and (res.year is None or (needs_journal and not res.journal)):
            missing = "year" if res.year is None else "journal"
            return review(
                "metadata_missing",
                f"元数据缺失（{'年份' if missing == 'year' else '期刊'}），请补充或接受 unknown。",
                reason=missing,
                current={"year": res.year, "journal": res.journal},
            )

        vocab = copy.deepcopy(ctx.vocab)  # 在副本上改，落盘成功后才替换并保存（8.2）
        try:
            citekey = build_citekey(ctx, vocab, ex, res, ov, entry_type)
        except _NeedReview as nr:
            return review(nr.kind, nr.message, **nr.extra)

        si_files = [si_name(citekey, i, s.path.suffix) for i, s in enumerate(req.item.si, start=1)]
        note = build_note(
            ctx,
            vocab,
            ex,
            res,
            citekey,
            si_files,
            entry_type=entry_type,
            url=req.item.url,
            accessed=req.item.accessed,
        )
        src = req.item.path
        if not src.is_file():
            raise PaperNestError(
                ErrorCode.SOURCE_MISSING, f"源文件不存在：{src}", {"path": str(src)}
            )
        for s in req.item.si:
            if not s.path.is_file():
                raise PaperNestError(
                    ErrorCode.SOURCE_MISSING, f"SI 源文件不存在：{s.path}", {"path": str(s.path)}
                )
        files: list[tuple[Path, bytes | Path]] = [
            (lib.papers_dir / f"{citekey}{src.suffix.lower()}", src)
        ]
        files += [
            (lib.papers_dir / name, s.path) for name, s in zip(si_files, req.item.si, strict=True)
        ]
        files.append((lib.text_path(citekey), req.text.encode("utf-8")))
        files.append((lib.note_path(citekey), dump_note(note).encode("utf-8")))
        lib.commit_files(files, "ingest")  # 笔记最后落盘

        if (
            len(vocab.tags) != len(ctx.vocab.tags)
            or len(vocab.journals) != len(ctx.vocab.journals)
            or len(vocab.methods) != len(ctx.vocab.methods)
        ):
            try:
                vocab.save()
            except (OSError, PaperNestError) as e:
                warnings.append(f"词表保存失败（新增项未写入）：{e}")
        ctx.vocab = vocab
        ctx.index.sync()
    return Finalized(outcome="ingested", citekey=citekey, si_files=si_files, warnings=warnings)


# ---- 台账与审核条目 ----


def _si_rows(ctx: ServiceContext, item: MainItem, outcome: str, **kw: Any) -> None:
    for s in item.si:
        if outcome == "delete":
            ctx.state.ledger_delete(s.sha256)
        else:
            ctx.state.ledger_put(s.sha256, s.path.name, outcome, **kw)  # type: ignore[arg-type]


def _attachable_file(item: MainItem) -> bool:
    """只有普通 PDF 文件能挂回（网页快照、docx 不行）。"""
    return item.kind == "file" and item.path.suffix.lower() == ".pdf"


def _attach_decision(
    ctx: ServiceContext, citekey: str, doi: str | None
) -> Literal["attach", "ambiguous", "none"]:
    """命中的条目是否该自动挂回：没有主文件且不是网页才挂；同 DOI 多篇时不自动挂。

    必须在写锁内调用（与 `attach_pdf` 同锁），保证"判断"和"挂"之间主文件不会被别人补上。
    """
    if attach.attachable(ctx, citekey) != "attach":
        return "none"
    if doi and len(ctx.index.find_by_doi(doi)) > 1:
        return "ambiguous"
    return "attach"


def apply_attached(
    ctx: ServiceContext,
    item: MainItem,
    citekey: str,
    *,
    text: str,
    pages: int,
    layer: str,
    job_id: str | None,
) -> Applied:
    """入库流水线里的挂回：PDF 从 inbox 移成主文件（库外来源改为复制），SI 一并挂上。"""
    inbox = (ctx.library.root / "inbox").resolve()
    in_inbox = inbox in item.path.resolve().parents
    done = attach.attach_pdf(
        ctx,
        citekey,
        item.path,
        move=in_inbox,
        sha256=item.sha256,
        source_name=item.name,
        text=text,
        pages=pages,
        char_count=len(text),
        si=[(s.path, s.sha256) for s in item.si],
        job_id=job_id,
    )
    if in_inbox:
        prune_empty_parents(ctx, item.path)
    warnings = cleanup_sources(ctx, [s.path for s in item.si])
    return Applied(
        outcome="attached",
        citekey=citekey,
        ledger_outcome="attached",
        si_files=done.si_files,
        warnings=warnings,
        layer=layer,
        review_id=done.review_id,
        review_kind="fulltext_rewrite" if done.review_id else None,
    )


def apply_finalized(ctx: ServiceContext, req: PaperRequest, fin: Finalized) -> Applied:
    item = req.item
    state = ctx.state
    if fin.outcome == "attached":
        assert fin.citekey is not None
        return apply_attached(
            ctx,
            item,
            fin.citekey,
            text=req.text,
            pages=req.pages,
            layer=fin.layer or "doi",
            job_id=req.job_id,
        )
    if fin.outcome == "ingested":
        state.ledger_put(item.sha256, item.name, "ingested", fin.citekey)
        _si_rows(ctx, item, "ingested", citekey=fin.citekey, detail="si_of")
        if fin.citekey:
            state.triage_add(fin.citekey)  # 收件"新入库待过目"（10c）；只有新入库的才登记
        warnings = list(fin.warnings)
        warnings += cleanup_sources(ctx, [item.path, *(s.path for s in item.si)])
        return Applied(
            outcome="ingested",
            citekey=fin.citekey,
            ledger_outcome="ingested",
            si_files=fin.si_files,
            warnings=warnings,
        )
    if fin.outcome == "duplicate":
        state.ledger_put(item.sha256, item.name, "duplicate", fin.match, fin.layer)
        _si_rows(ctx, item, "delete")  # 重复件的 SI 留给以后按孤儿 SI 识别
        warnings = cleanup_sources(ctx, [item.path])
        return Applied(
            outcome="duplicate",
            citekey=fin.match,
            ledger_outcome="duplicate",
            match=fin.match,
            layer=fin.layer,
            warnings=warnings,
        )
    assert fin.review_kind is not None
    payload = make_payload(
        path=item.path,
        sha256=item.sha256,
        name=item.name,
        si=item.si,
        job_id=req.job_id,
        extract_ref=req.extract_ref,
        resolved=req.resolved,
        message=fin.review_message,
        extra=fin.review_extra,
        web=web_source(item),
    )
    return _open_review(ctx, item, fin.review_kind, payload, req.job_id)


def _open_review(
    ctx: ServiceContext,
    item: MainItem,
    kind: str,
    payload: dict[str, Any],
    job_id: str | None,
) -> Applied:
    review = ctx.state.review_add(kind, payload, job_id)  # type: ignore[arg-type]
    ctx.state.ledger_put(item.sha256, item.name, "pending_review", None, review.id)
    _si_rows(ctx, item, "pending_review", detail=f"si_of_review:{review.id}")
    return Applied(
        outcome="review",
        review_id=review.id,
        review_kind=kind,
        ledger_outcome="pending_review",
        warnings=[],
    )


def apply_prepared(
    ctx: ServiceContext, prep: Prepared, job_id: str | None, *, raise_errors: bool = False
) -> Applied:
    """串行段对一篇主文献的处理。`raise_errors=False`（任务）时出错写台账 error，批次继续。"""
    item = prep.item
    state = ctx.state
    try:
        if prep.kind == "error":
            raise PaperNestError(prep.error_code or ErrorCode.INTERNAL, prep.error_message)
        if prep.kind == "duplicate_local":
            if prep.match and _attachable_file(item):
                with ctx.library.write_lock():
                    ctx.index.sync()  # 同批里先挂上的文件对这里可见
                    row = ctx.index.get(prep.match)
                    verdict = _attach_decision(ctx, prep.match, row.doi if row else None)
                    if verdict == "attach":
                        return apply_attached(
                            ctx,
                            item,
                            prep.match,
                            text=prep.text,
                            pages=prep.page_count,
                            layer="doi_local",
                            job_id=job_id,
                        )
            state.ledger_put(item.sha256, item.name, "duplicate", prep.match, "doi_local")
            _si_rows(ctx, item, "delete")
            return Applied(
                outcome="duplicate",
                citekey=prep.match,
                match=prep.match,
                layer="doi_local",
                ledger_outcome="duplicate",
                warnings=cleanup_sources(ctx, [item.path]),
            )
        if prep.kind == "needs_ocr":
            payload = make_payload(
                path=item.path,
                sha256=item.sha256,
                name=item.name,
                si=item.si,
                job_id=job_id,
                extract_ref=None,
                resolved=None,
                message="PDF 里几乎没有可抽取的文字（疑似扫描件），需要先做 OCR。",
                extra={"pages": prep.page_count, "chars": prep.char_count},
                web=web_source(item),
            )
            return _open_review(ctx, item, "needs_ocr", payload, job_id)
        assert prep.extraction is not None
        if prep.kind == "non_journal":
            ex = prep.extraction
            payload = make_payload(
                path=item.path,
                sha256=item.sha256,
                name=item.name,
                si=item.si,
                job_id=job_id,
                extract_ref=prep.extract_ref,
                resolved=None,
                message="判定为非学术文献（手册、幻灯片、海报、专利、说明书、技术报告等），默认不入库。",
                extra={"title": ex.title, "type": ex.type, "journal": ex.journal},
                web=web_source(item),
            )
            return _open_review(ctx, item, "non_journal", payload, job_id)
        assert prep.resolved is not None
        req = PaperRequest(
            item=item,
            extraction=prep.extraction,
            resolved=prep.resolved,
            text=prep.text,
            job_id=job_id,
            extract_ref=prep.extract_ref,
            pages=prep.page_count,
        )
        return apply_finalized(ctx, req, finalize_paper(ctx, req))
    except Exception as e:  # noqa: BLE001 - 一篇出错不中断批次
        if raise_errors:
            raise
        if not isinstance(e, PaperNestError):
            log_internal_error(ctx, job_id, item.name)
        code = e.code if isinstance(e, PaperNestError) else ErrorCode.INTERNAL.value
        message = e.message if isinstance(e, PaperNestError) else f"{type(e).__name__}: {e}"
        with suppress(Exception):
            state.ledger_put(item.sha256, item.name, "error", None, str(code))
            _si_rows(ctx, item, "delete")
        return Applied(outcome="error", error_code=str(code), error_message=message)
