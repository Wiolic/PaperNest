"""SI 配对：文件名配对、孤儿 SI 内容识别、绑定到已有文献（规格 05 第 5 节，R02、P04）。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from rapidfuzz import fuzz, process

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import sha256_file
from papernest.core.models import IngestCfg
from papernest.core.note_io import dump_note, read_note
from papernest.core.textsim import has_si_marker, normalize_filename, normalize_title
from papernest.prompts import si_identify
from papernest.services.context import ServiceContext

CANDIDATE_EXTS = frozenset({".pdf", ".docx", ".doc"})
_WORD_EXTS = frozenset({".docx", ".doc"})
_FIRST_PAGE_CHARS = 3000
_ALTERNATIVES = 4


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- 5.1 文件名配对（纯函数） ----


class FolderPairing(_Model):
    mains: list[Path]
    # 只含有强配对 SI 的主文献；SI 按文件名排序
    pairs: dict[Path, list[Path]] = Field(default_factory=dict)
    # 主文献 → 弱信号 SI（只报告，不自动绑定）
    weak: dict[Path, Path] = Field(default_factory=dict)
    unpaired_si: list[Path] = Field(default_factory=list)


def _name_key(p: Path) -> tuple[str, str]:
    return (p.name.casefold(), p.name)


def is_si_candidate(path: Path) -> bool:
    """.docx/.doc 一律算；.pdf 的文件名里有 SI 标记词（或 mmc\\d+、moesm\\d+）才算。"""
    ext = path.suffix.lower()
    if ext in _WORD_EXTS:
        return True
    return ext == ".pdf" and has_si_marker(path.stem)


def _usable(name: str, min_chars: int) -> bool:
    compact = name.replace(" ", "")
    return len(compact) >= min_chars and not compact.isdigit()


def classify_folder(files: list[Path], cfg: IngestCfg) -> FolderPairing:
    """同一文件夹内的主文献与 SI 配对。传入的文件应已按候选扩展名过滤。"""
    files = sorted((f for f in files if f.suffix.lower() in CANDIDATE_EXTS), key=_name_key)
    mains = [f for f in files if not is_si_candidate(f)]
    sis = [f for f in files if is_si_candidate(f)]

    main_names = {m: normalize_filename(m.stem) for m in mains}
    pairs: dict[Path, list[Path]] = {}
    unmatched: list[Path] = []
    for si in sis:
        si_name = normalize_filename(si.stem)
        best: tuple[float, Path] | None = None
        if _usable(si_name, cfg.si_filename_min_chars):
            for m in mains:
                m_name = main_names[m]
                if not _usable(m_name, cfg.si_filename_min_chars):
                    continue
                sim = float(fuzz.ratio(si_name, m_name)) / 100
                # 相似度并列时取文件名靠前的（mains 已排序，严格大于才替换）
                if sim >= cfg.si_filename_threshold and (best is None or sim > best[0]):
                    best = (sim, m)
        if best is None:
            unmatched.append(si)
        else:
            pairs.setdefault(best[1], []).append(si)

    weak: dict[Path, Path] = {}
    # 弱信号：文件夹里恰好 2 个文件、1 主 1 SI，且没有强配对
    if len(files) == 2 and len(mains) == 1 and len(unmatched) == 1 and not pairs:
        weak[mains[0]] = unmatched[0]
        unmatched = []
    return FolderPairing(mains=mains, pairs=pairs, weak=weak, unpaired_si=unmatched)


# ---- 5.2 孤儿 SI 内容识别 ----


class OrphanMatch(_Model):
    is_si: bool
    candidate_title: str
    confidence: Literal["high", "medium", "low"]
    best: tuple[str, float] | None = None
    alternatives: list[tuple[str, float]] = Field(default_factory=list)
    # 给调用方的处置建议：bind = 可自动绑定到 best；review = 进审核 si_pairing（reason 即审核原因）
    action: Literal["bind", "review"] = "review"
    reason: Literal["ambiguous", "no_match", "not_si", "unsupported_format"] | None = None


def _rank_titles(ctx: ServiceContext, title: str, floor: float) -> list[tuple[str, float]]:
    query = normalize_title(title)
    if not query:
        return []
    choices = {ck: normalize_title(t) for ck, t in ctx.index.all_titles()}
    choices = {ck: n for ck, n in choices.items() if n}
    hits = process.extract(
        query, choices, scorer=fuzz.ratio, limit=_ALTERNATIVES + 1, score_cutoff=floor * 100
    )
    ranked = [(ck, float(score) / 100) for _n, score, ck in hits]
    ranked.sort(key=lambda t: (-t[1], t[0]))
    return ranked


def identify_orphan(ctx: ServiceContext, path: Path, job_id: str | None) -> OrphanMatch:
    """读首页文字让 LLM 识别所属主论文，再与库里标题比相似度。只返回结论，不写审核与台账。"""
    path = Path(path)
    cfg = ctx.library.config
    if path.suffix.lower() == ".doc":
        return OrphanMatch(
            is_si=True,
            candidate_title="",
            confidence="low",
            action="review",
            reason="unsupported_format",
        )
    llm = ctx.require_llm()
    extractor = ctx.require_pdf_text()
    # .docx 由抽取器用 python-docx 取文字；max_chars 同样截到首页的量
    page = extractor.extract(path, max_pages=1, max_chars=_FIRST_PAGE_CHARS)
    text = page.text()[:_FIRST_PAGE_CHARS]
    if not text.strip():
        return OrphanMatch(
            is_si=False,
            candidate_title="",
            confidence="low",
            action="review",
            reason="no_match",
        )

    model = cfg.llm.model_extract
    sha = sha256_file(path)
    cached = ctx.state.extract_cache_get(sha, si_identify.PROMPT_VERSION, model)
    if cached is not None:
        ident = si_identify.SiIdentification.model_validate(cached)
    else:
        ident = llm.complete_json(
            "extract",
            si_identify.render_system(),
            si_identify.render_user(text),
            si_identify.SiIdentification,
            job_id=job_id,
        )
        ctx.state.extract_cache_put(
            sha, si_identify.PROMPT_VERSION, model, ident.model_dump(mode="json")
        )

    report = cfg.ingest.si_orphan_report_threshold
    auto = cfg.ingest.si_orphan_auto_threshold
    ranked = _rank_titles(ctx, ident.candidate_title, report) if ident.candidate_title else []
    best = ranked[0] if ranked else None
    alternatives = ranked[1 : 1 + _ALTERNATIVES]

    def result(
        action: Literal["bind", "review"],
        reason: Literal["ambiguous", "no_match", "not_si", "unsupported_format"] | None,
    ) -> OrphanMatch:
        return OrphanMatch(
            is_si=ident.is_si,
            candidate_title=ident.candidate_title,
            confidence=ident.confidence,
            best=best,
            alternatives=alternatives,
            action=action,
            reason=reason,
        )

    if not ident.is_si:
        return result("review", "not_si")
    if best is None:
        return result("review", "no_match")
    near_auto = [r for r in ranked if r[1] >= auto]
    if len(near_auto) == 1:
        return result("bind", None)
    # 多个同样接近的候选（如标题只差一个字的两条记录）不自动绑定，交给人
    return result("review", "ambiguous")


# ---- 5.3 绑定 SI 到已有文献 ----


class BindItem(_Model):
    source: Path
    dest_name: str  # papers/ 下的目标文件名


class BindPlan(_Model):
    citekey: str
    items: list[BindItem]

    @property
    def dest_names(self) -> list[str]:
        return [i.dest_name for i in self.items]


def _si_seq(name: str, citekey: str) -> int | None:
    m = re.fullmatch(rf"{re.escape(citekey)}_SI(\d*)\.[A-Za-z0-9]+", name)
    if not m:
        return None
    return int(m.group(1)) if m.group(1) else 1


def si_name(citekey: str, seq: int, ext: str) -> str:
    """序号 1 不写数字：`<ck>_SI.pdf`、`<ck>_SI2.pdf`……扩展名一律小写。"""
    ext = ext.lower().lstrip(".")
    return f"{citekey}_SI.{ext}" if seq == 1 else f"{citekey}_SI{seq}.{ext}"


def plan_bind(ctx: ServiceContext, citekey: str, si_paths: list[Path]) -> BindPlan:
    lib = ctx.library
    if not si_paths:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "没有要绑定的 SI 文件")
    if not lib.note_path(citekey).is_file():
        raise PaperNestError(
            ErrorCode.CITEKEY_NOT_FOUND, f"找不到文献：{citekey}", {"citekey": citekey}
        )
    for p in si_paths:
        if not Path(p).is_file():
            raise PaperNestError(ErrorCode.SOURCE_MISSING, f"源文件不存在：{p}", {"path": str(p)})
    note = read_note(lib.note_path(citekey), lib.config.note.sections)
    on_disk = [p.name for p in lib.papers_dir.iterdir()] if lib.papers_dir.is_dir() else []
    seqs = [s for n in on_disk if (s := _si_seq(n, citekey)) is not None]
    seqs += [s for n in note.paper.si_files if (s := _si_seq(n, citekey)) is not None]
    nxt = max(seqs, default=0) + 1
    items: list[BindItem] = []
    for i, src in enumerate(si_paths):
        items.append(BindItem(source=Path(src), dest_name=si_name(citekey, nxt + i, src.suffix)))
    return BindPlan(citekey=citekey, items=items)


def apply_bind(ctx: ServiceContext, plan: BindPlan) -> list[str]:
    """复制 SI 进 papers/ 并把文件名追加到笔记的 si_files；源文件不动（清理由调用方负责）。"""
    lib = ctx.library
    with lib.write_lock():
        note_path = lib.note_path(plan.citekey)
        if not note_path.is_file():
            raise PaperNestError(
                ErrorCode.CITEKEY_NOT_FOUND,
                f"找不到文献：{plan.citekey}",
                {"citekey": plan.citekey},
            )
        for item in plan.items:
            if not item.source.is_file():
                raise PaperNestError(
                    ErrorCode.SOURCE_MISSING,
                    f"源文件不存在：{item.source}",
                    {"path": str(item.source)},
                )
        note = read_note(note_path, lib.config.note.sections)
        dests = [lib.papers_dir / i.dest_name for i in plan.items]
        files: list[tuple[Path, bytes | Path]] = [
            (d, i.source) for d, i in zip(dests, plan.items, strict=True)
        ]
        lib.commit_files(files, "si-bind")
        merged = list(dict.fromkeys([*note.paper.si_files, *plan.dest_names]))
        updated = note.model_copy(
            update={"paper": note.paper.model_copy(update={"si_files": merged})}
        )
        try:
            lib.atomic_write(note_path, dump_note(updated))
        except BaseException:
            lib.trash(dests, "si-bind-rollback")
            raise
        ctx.index.sync()  # 在锁内同步：别的连接同时 sync 同一个索引会撞主键
    return plan.dest_names
