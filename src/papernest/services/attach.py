"""给没有主文件的条目挂上 PDF（规格 10e 第 6.1、6.2 节）。

两条路共用同一个执行函数 `attach_pdf`：
- 入库流水线认出"这份 PDF 就是库里那篇没有主文件的条目"（`ingest_commit` 调用，PDF 从 inbox 移入）；
- 用户手动"附上 PDF…"（`plan_attach_pdf` / `apply_attach_pdf`，本机任意位置的文件，复制不移动）。

挂回只加文件：主文件、`text/<ck>.txt`、本次带的 SI（并追加到笔记 `si_files`）。笔记其他字段一律
不改。条目的笔记不是全文笔记（`note_basis` 非空）时另开审核 `fulltext_rewrite`，问是否按全文重写。
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from papernest.adapters.pdf_text import find_dois
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import sha256_file
from papernest.core.models import EntryType, normalize_doi
from papernest.core.note_io import read_note
from papernest.services import si_pairing
from papernest.services.context import ServiceContext

__all__ = [
    "AttachDone",
    "AttachPlan",
    "AttachResult",
    "AttachWarning",
    "apply_attach_pdf",
    "attach_pdf",
    "attachable",
    "plan_attach_pdf",
]


def _pdf_lock() -> threading.Lock:
    """pdfium 不是线程安全的，与入库流水线共用同一把锁（延迟导入：ingest 依赖本模块）。"""
    from papernest.services.ingest import _PDF_LOCK

    return _PDF_LOCK


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AttachWarning(_Model):
    code: Literal["doi_differs", "scanned"]
    message: str


class AttachPlan(_Model):
    citekey: str
    path: str  # 用户选的本机文件
    pdf_name: str
    sha256: str
    pages: int
    char_count: int
    scanned: bool
    pdf_doi: str | None = None  # 首页找到的第一个 DOI
    paper_doi: str | None = None
    note_basis: Literal["abstract", "metadata"] | None = None
    warnings: list[AttachWarning] = Field(default_factory=list)
    _text: str = PrivateAttr(default="")  # 预览时抽出的文字；不进序列化，apply 缺了就重抽


class AttachResult(_Model):
    citekey: str
    main_file: str  # 相对库根，正斜杠
    text_written: bool
    review_id: str | None = None  # 开了 fulltext_rewrite 时的审核条目 id
    warnings: list[AttachWarning] = Field(default_factory=list)


@dataclass
class AttachDone:
    citekey: str
    main: Path
    text_written: bool
    si_files: list[str] = field(default_factory=list)
    review_id: str | None = None
    wanted_ids: list[str] = field(default_factory=list)


def _bad(message: str, **details: object) -> PaperNestError:
    return PaperNestError(ErrorCode.INVALID_ARGUMENT, message, dict(details))


def attachable(
    ctx: ServiceContext, citekey: str
) -> Literal["attach", "has_main", "webpage", "missing"]:
    """这条目能不能接收一份新 PDF：没有主文件且不是网页才行。以磁盘为准，不看索引。"""
    lib = ctx.library
    if not lib.note_path(citekey).is_file():
        return "missing"
    note = read_note(lib.note_path(citekey), lib.config.note.sections)
    if note.paper.entry_type == EntryType.WEBPAGE:
        return "webpage"
    if lib.main_file(citekey) is not None:
        return "has_main"
    return "attach"


def _mark_wanted(ctx: ServiceContext, citekey: str, doi: str | None, sha256: str) -> list[str]:
    """相关的待下载条目记为 ingested：同一份文件、预填了该 citekey、或 DOI 相同。"""
    norm = normalize_doi(doi)
    out: list[str] = []
    for w in ctx.state.wanted_list(["wanted", "downloading", "downloaded", "failed"]):
        related = (
            (w.sha256 is not None and w.sha256 == sha256)
            or w.citekey == citekey
            or (norm is not None and w.doi == norm)
        )
        if not related:
            continue
        ctx.state.wanted_update(
            w.id, status="ingested", citekey=citekey, failure_reason=None, detail=None
        )
        out.append(w.id)
    return out


def attach_pdf(
    ctx: ServiceContext,
    citekey: str,
    src: Path,
    *,
    move: bool,
    sha256: str,
    source_name: str,
    text: str,
    pages: int,
    char_count: int,
    si: Sequence[tuple[Path, str]] = (),
    job_id: str | None = None,
) -> AttachDone:
    """ "挂回执行"（6.1 与 6.2 共用）：同一把写锁内完成文件、SI、台账、wanted 与审核条目。

    `si` 是 (路径, sha256) 列表。不清理来源：inbox 里的 SI 与空目录由调用方（入库提交）处理。
    `text` 为空（扫描件）时不写 text/。
    """
    lib = ctx.library
    with lib.write_lock():
        state = attachable(ctx, citekey)
        if state == "missing":
            raise PaperNestError(
                ErrorCode.CITEKEY_NOT_FOUND, f"找不到文献：{citekey}", {"citekey": citekey}
            )
        if state == "webpage":
            raise _bad(f"{citekey} 是网页条目，不能挂 PDF。", citekey=citekey)
        note = read_note(lib.note_path(citekey), lib.config.note.sections)
        paper = note.paper
        main = lib.attach_main(citekey, src, move=move)  # 已有主文件 → FILE_EXISTS
        text_written = bool(text.strip())
        if text_written:
            lib.atomic_write(lib.text_path(citekey), text)
        si_files: list[str] = []
        if si:
            si_files = si_pairing.apply_bind(
                ctx, si_pairing.plan_bind(ctx, citekey, [p for p, _ in si])
            )
        state_db = ctx.state
        state_db.ledger_put(sha256, source_name, "attached", citekey)
        for path, sha in si:
            state_db.ledger_put(sha, path.name, "ingested", citekey, "si_of")
        wanted_ids = _mark_wanted(ctx, citekey, paper.doi, sha256)
        review_id: str | None = None
        if paper.note_basis is not None:
            item = state_db.review_add(
                "fulltext_rewrite",
                {
                    "citekey": citekey,
                    "pdf_name": source_name,
                    "note_basis": paper.note_basis,
                    "pages": pages,
                    "char_count": char_count,
                    # 收件列表显示用
                    "title": paper.title,
                    "message": "已挂上 PDF，笔记目前不是按全文写的，要按全文重写吗？",
                },
                job_id,
            )
            review_id = item.id
        ctx.index.sync()
    return AttachDone(
        citekey=citekey,
        main=main,
        text_written=text_written,
        si_files=si_files,
        review_id=review_id,
        wanted_ids=wanted_ids,
    )


# ---- 手动附上（6.2） ----


def _check_pdf_header(path: Path) -> None:
    try:
        with path.open("rb") as f:
            head = f.read(1024)
    except OSError as e:
        raise PaperNestError(
            ErrorCode.SOURCE_MISSING, f"读不了文件：{path}", {"path": str(path)}
        ) from e
    if b"%PDF-" not in head:
        raise _bad(f"这个文件不是 PDF：{path.name}", path=str(path))


def plan_attach_pdf(ctx: ServiceContext, citekey: str, path: Path) -> AttachPlan:
    """预览：不写库。抽首页 DOI 与文字，给出 `doi_differs`、`scanned` 警告。"""
    path = Path(path)
    state = attachable(ctx, citekey)
    if state == "missing":
        raise PaperNestError(
            ErrorCode.CITEKEY_NOT_FOUND, f"找不到文献：{citekey}", {"citekey": citekey}
        )
    if state == "webpage":
        raise _bad(f"{citekey} 是网页条目，不能挂 PDF。", citekey=citekey)
    if state == "has_main":
        raise PaperNestError(
            ErrorCode.FILE_EXISTS, f"{citekey} 已有主文件，不能再挂。", {"citekey": citekey}
        )
    if not path.is_file():
        raise PaperNestError(ErrorCode.SOURCE_MISSING, f"找不到文件：{path}", {"path": str(path)})
    _check_pdf_header(path)
    note = read_note(ctx.library.note_path(citekey), ctx.library.config.note.sections)
    paper = note.paper
    with _pdf_lock():
        pdf = ctx.require_pdf_text().extract(path)
    pdf_dois = find_dois(pdf.pages[0]) if pdf.pages else []
    paper_doi = normalize_doi(paper.doi)
    warnings: list[AttachWarning] = []
    if paper_doi and pdf_dois and paper_doi not in pdf_dois:
        warnings.append(
            AttachWarning(
                code="doi_differs",
                message=(
                    f"PDF 首页的 DOI（{pdf_dois[0]}）与条目的 DOI（{paper_doi}）不同，"
                    "请确认文件无误。"
                ),
            )
        )
    if pdf.is_scanned:
        warnings.append(
            AttachWarning(
                code="scanned",
                message="PDF 里几乎没有可抽取的文字（疑似扫描件），照常挂上，但不生成全文缓存。",
            )
        )
    plan = AttachPlan(
        citekey=citekey,
        path=str(path),
        pdf_name=path.name,
        sha256=sha256_file(path),
        pages=pdf.page_count,
        char_count=pdf.char_count,
        scanned=pdf.is_scanned,
        pdf_doi=pdf_dois[0] if pdf_dois else None,
        paper_doi=paper_doi,
        note_basis=paper.note_basis,
        warnings=warnings,
    )
    plan._text = "" if pdf.is_scanned else pdf.text()
    return plan


def apply_attach_pdf(ctx: ServiceContext, plan: AttachPlan) -> AttachResult:
    """执行：复制（不移动）文件，台账记 attached；`note_basis` 非空时开 `fulltext_rewrite`。"""
    path = Path(plan.path)
    if not path.is_file():
        raise PaperNestError(ErrorCode.SOURCE_MISSING, f"找不到文件：{path}", {"path": str(path)})
    if sha256_file(path) != plan.sha256:
        raise _bad("文件在预览之后变了，请重新预览。", path=str(path))
    text = plan._text
    if not text and not plan.scanned:
        with _pdf_lock():
            text = ctx.require_pdf_text().extract(path).text()
    done = attach_pdf(
        ctx,
        plan.citekey,
        path,
        move=False,
        sha256=plan.sha256,
        source_name=plan.pdf_name,
        text=text,
        pages=plan.pages,
        char_count=plan.char_count,
    )
    return AttachResult(
        citekey=plan.citekey,
        main_file=done.main.relative_to(ctx.library.root).as_posix(),
        text_written=done.text_written,
        review_id=done.review_id,
        warnings=plan.warnings,
    )
