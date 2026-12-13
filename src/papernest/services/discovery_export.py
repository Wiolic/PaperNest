"""查新记录导出：xlsx 与 summary.txt（规格 08 第 4.6 节，LEGACY_MAP R39）。

写文件一律经 `Library.atomic_write`；xlsx 用 `services/exports.py` 的 `write_xlsx_table`。
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.index import PaperRow
from papernest.core.state import DiscoveryHit, DiscoveryRun
from papernest.services.context import ServiceContext
from papernest.services.exports import render_bib_entry, render_ris_entry, write_xlsx_table
from papernest.services.ingest import sanitize_filename

__all__ = [
    "ExportedRun",
    "copy_export_to",
    "export_dir",
    "export_refs",
    "render_summary",
    "write_export",
]

XLSX_HEADERS = ["Title", "Authors", "Journal", "Year", "DOI", "Link", "Status", "Category", "Note"]
XLSX_WIDTHS = [55, 35, 30, 8, 22, 35, 18, 14, 30]
UNCLEAR = "Unclear"
FOOTER = "分类为关键词粗分，交叉体系请人工核实"


class ExportedRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    xlsx_path: Path
    summary_path: Path
    summary: str


def export_dir(ctx: ServiceContext) -> Path:
    return ctx.library.root / "exports" / "discovery"


def _short_id(run_id: str) -> str:
    return run_id[2:] if run_id.startswith("r-") else run_id


def _link(h: DiscoveryHit) -> str:
    if h.doi:
        return f"https://doi.org/{h.doi}"
    return h.landing_url or ""


def _cat_rank(order: list[str]) -> dict[str, int]:
    rank = {name: i for i, name in enumerate(order)}
    rank.setdefault(UNCLEAR, len(rank))
    return rank


def _sorted(hits: list[DiscoveryHit], order: list[str]) -> list[DiscoveryHit]:
    rank = _cat_rank(order)
    big = len(rank) + 1
    return sorted(
        hits,
        key=lambda h: (
            h.status != "new",
            rank.get(h.category or UNCLEAR, big),
            -(h.year or 0),
            (h.title or "").casefold(),
            h.key,
        ),
    )


def _earlier_date(ctx: ServiceContext, run: DiscoveryRun, h: DiscoveryHit) -> str | None:
    """以前的运行里出现过时，返回那次运行的日期；本次首次出现返回 None。"""
    if not h.first_seen_run or h.first_seen_run == run.id:
        return None
    earlier = ctx.state.discovery_run_get(h.first_seen_run)
    return earlier.started_at[:10] if earlier else ""


def _note(ctx: ServiceContext, run: DiscoveryRun, h: DiscoveryHit) -> str:
    parts: list[str] = []
    if h.matched_citekey:
        parts.append(h.matched_citekey)
    earlier = _earlier_date(ctx, run, h)
    if earlier is not None:
        parts.append(f"以前出现过（{earlier}）" if earlier else "以前出现过")
    if h.is_oa:
        parts.append("OA")
    return "; ".join(parts)


def render_summary(
    ctx: ServiceContext, run: DiscoveryRun, hits: list[DiscoveryHit], order: list[str]
) -> str:
    by = {s: [h for h in hits if h.status == s] for s in
          ("new", "in_library", "in_inbox", "excluded", "wanted", "dismissed")}  # fmt: skip
    new = _sorted(by["new"], order)
    lines = [
        f"共 {len(hits)} 条候选, {len(new)} 条需要下载（按分类列出, "
        f"{len(by['in_library'])} 条已在库跳过）",
        f"已在 inbox {len(by['in_inbox'])} 条，已排除 {len(by['excluded'])} 条，"
        f"已在待下载清单 {len(by['wanted'])} 条，已标不要 {len(by['dismissed'])} 条",
    ]
    groups: dict[str, list[DiscoveryHit]] = {}
    for h in new:
        groups.setdefault(h.category or UNCLEAR, []).append(h)
    for cat, items in groups.items():
        lines += ["", f"## {cat}（{len(items)}）"]
        for h in items:
            where = " ".join(p for p in (h.journal or "-", str(h.year or "")) if p)
            row = f"- {h.title} | {where} | {h.doi or '(无 DOI)'}"
            if _earlier_date(ctx, run, h) is not None:
                row += " | 以前出现过"
            lines.append(row)
    lines += ["", FOOTER, ""]
    return "\n".join(lines)


def write_export(
    ctx: ServiceContext,
    run: DiscoveryRun,
    hits: list[DiscoveryHit],
    order: list[str],
    when: date,
) -> ExportedRun:
    stem = sanitize_filename(f"{run.field}-{when:%Y%m%d}-{_short_id(run.id)}.xlsx", b"")[:-5]
    out = export_dir(ctx)
    xlsx, summary_path = out / f"{stem}.xlsx", out / f"{stem}.summary.txt"
    rows = [
        [
            h.title or "",
            "; ".join(h.authors),
            h.journal or "",
            h.year if h.year is not None else "",
            h.doi or "",
            _link(h),
            h.status,
            h.category or UNCLEAR,
            _note(ctx, run, h),
        ]
        for h in _sorted(hits, order)
    ]
    write_xlsx_table(ctx, xlsx, "candidates", XLSX_HEADERS, rows, XLSX_WIDTHS)
    summary = render_summary(ctx, run, hits, order)
    ctx.library.atomic_write(summary_path, summary)
    return ExportedRun(run_id=run.id, xlsx_path=xlsx, summary_path=summary_path, summary=summary)


# ---- 导出 RIS / BibTeX（规格 10e 第 7.3 节） ----

_KEY_BAD = re.compile(r"[^A-Za-z0-9:._+/\-]+")


def _bib_key(h: DiscoveryHit) -> str:
    """候选还没有 citekey：BibTeX 键用 DOI，没有 DOI 用 OpenAlex 号，再不行用候选键。"""
    raw = h.doi or (h.openalex_id or "").rsplit("/", 1)[-1] or h.key
    return _KEY_BAD.sub("_", raw) or "hit"


def _hit_row(h: DiscoveryHit) -> PaperRow:
    """把候选题录转成 `PaperRow` 形状，好复用 exports 的渲染函数。"""
    return PaperRow(
        citekey=_bib_key(h),
        title=h.title or "",
        authors=list(h.authors),
        year=h.year,
        journal=h.journal,
        doi=h.doi,
        url=None if h.doi else h.landing_url,
        volume=None,
        issue=None,
        pages=None,
        entry_type="article",
        type=None,
        tags=[],
        keywords=[],
        methods="",
        characterization=[],
        characterization_unmapped=[],
        system="",
        status="unread",
        rating=None,
        related=[],
        added="",
        has_pdf=False,
        si_count=0,
        is_top_journal=False,
    )


def export_refs(
    ctx: ServiceContext,
    run_id: str,
    fmt: Literal["ris", "bibtex"],
    keys: list[str] | None = None,
) -> Path:
    """把一次查新的候选（可只取 `keys`）导出成 RIS 或 BibTeX，供 Zotero/EndNote 读入。"""
    if fmt not in ("ris", "bibtex"):
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "格式只能是 ris 或 bibtex")
    run = ctx.state.discovery_run_get(run_id)
    if run is None:
        raise PaperNestError(ErrorCode.NOT_FOUND, f"找不到查新记录：{run_id}", {"id": run_id})
    hits = [h for h in ctx.state.discovery_hits_list(run_id) if h.title]
    if keys:
        wanted = set(keys)
        missing = wanted - {h.key for h in hits}
        if missing:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                f"这次查新里没有这些候选：{'、'.join(sorted(missing))}",
                {"keys": sorted(missing)},
            )
        hits = [h for h in hits if h.key in wanted]
    if not hits:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "没有可导出的候选")
    if fmt == "ris":
        text = "\n".join(
            render_ris_entry(_hit_row(h), abstract=h.abstract, citekey_note=False) for h in hits
        )
        suffix = ".ris"
    else:
        used: set[str] = set()
        entries: list[str] = []
        for h in hits:
            row = _hit_row(h)
            key = row.citekey
            n = 1
            while key in used:  # 同一键重复时 BibTeX 会互相覆盖，加序号区分
                n += 1
                key = f"{row.citekey}-{n}"
            used.add(key)
            entries.append(
                render_bib_entry(row.model_copy(update={"citekey": key}), abstract=h.abstract)
            )
        text = "\n".join(entries)
        suffix = ".bib"
    when = date.fromisoformat(run.started_at[:10])
    stem = sanitize_filename(f"{run.field}-{when:%Y%m%d}.pdf", b"")[:-4]
    path = export_dir(ctx) / f"{stem}{suffix}"
    ctx.library.atomic_write(path, text)
    return path


def copy_export_to(ctx: ServiceContext, src: Path, dest: Path) -> Path:
    """把库内导出文件复制到用户选的位置（界面"另存为"用）；只复制，不动源文件。"""
    src = Path(src)
    if not src.is_file() or export_dir(ctx).resolve() not in src.resolve().parents:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "只能复制查新导出目录里的文件")
    ctx.library.atomic_write(Path(dest), src.read_bytes())
    return Path(dest)
