"""查新记录导出：xlsx 与 summary.txt（规格 08 第 4.6 节，LEGACY_MAP R39）。

写文件一律经 `Library.atomic_write`；xlsx 用 `services/exports.py` 的 `write_xlsx_table`。
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from papernest.core.state import DiscoveryHit, DiscoveryRun
from papernest.services.context import ServiceContext
from papernest.services.exports import write_xlsx_table
from papernest.services.ingest import sanitize_filename

__all__ = ["ExportedRun", "export_dir", "render_summary", "write_export"]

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
