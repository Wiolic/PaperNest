"""discover fields / run / runs / show / export / watermark（规格 08 第 9 节）。

`run` 缺省只预览，`--apply` 提交任务并前台跑；`watermark --set` 同样缺省预览。
业务在 `services.discovery`，这里只做参数与输出。
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Annotated, Any

import typer

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import DiscoveryHit, DiscoveryRun
from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard
from papernest.interfaces.cli.commands.ingest import _finish
from papernest.services import discovery as svc
from papernest.services.discovery_export import export_refs
from papernest.services.jobs import run_foreground

discover_app = typer.Typer(
    help="查新（按领域用 OpenAlex 穷举期刊 × 时间窗 × 检索式）", no_args_is_help=True
)

FieldArg = Annotated[str, typer.Argument(help="领域名（discover fields 里看）")]
RunArg = Annotated[str, typer.Argument(help="查新记录编号（discover runs 里看）")]


def _day(value: str, what: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"{what} 不是 YYYY-MM-DD 格式的日期：{value}"
        ) from None


def plan_lines(plan: svc.DiscoverPlan) -> list[str]:
    mode = "回溯" if plan.mode == "backfill" else "增量"
    lines = [
        f"领域：{plan.field}（{mode}）",
        f"时间窗：{plan.from_date.isoformat()} 起（不设上限）",
        f"期刊（{len(plan.journals)} 本）：",
    ]
    for j in plan.journals:
        lines.append(f"  {j.name} → {j.source_id or '未解析'}（{j.how}）")
    lines.append(f"检索式（{len(plan.queries)} 条）：")
    for e in plan.estimated:
        lines.append(f"  - {e.query}：约 {e.count} 条" + ("（过宽，会截断）" if e.too_wide else ""))
    lines.append(
        f"预计 OpenAlex 请求 {plan.requests_estimate} 次；"
        f"{'推进' if plan.advances_watermark else '不推进'}水位"
    )
    lines.extend(f"警告：{w}" for w in plan.warnings)
    return lines


def result_lines(result: svc.DiscoverResult) -> list[str]:
    summary = Path(result.summary_path)
    text = summary.read_text(encoding="utf-8").rstrip() if summary.is_file() else ""
    lines = [text] if text else []
    lines.append(f"查新记录：{result.run_id}")
    lines.append(f"表格：{result.xlsx_path}")
    lines.append("水位已推进" if result.advanced_watermark else "水位未推进（只跑了部分检索式）")
    lines.extend(f"警告：{w}" for w in result.warnings)
    return lines


def _run_line(r: DiscoveryRun) -> str:
    c = r.counts
    brief = f"共 {c['total']}，新 {c.get('new', 0)}" if "total" in c else "—"
    return f"{r.id}  {r.field}  {r.mode}  {r.status}  {r.started_at}  {brief}"


def _hit_line(h: DiscoveryHit) -> str:
    where = " ".join(p for p in (h.journal or "-", str(h.year or "")) if p)
    tail = f"  → {h.matched_citekey}" if h.matched_citekey else ""
    return f"[{h.status}] [{h.category or 'Unclear'}] {h.title} | {where} | {h.doi or h.key}{tail}"


@discover_app.command("fields")
def discover_fields(
    ctx: typer.Context, library: LibraryOpt = None, as_json: JsonOpt = False
) -> None:
    """列出 discovery.yaml 里定义的领域与各自的水位。"""
    with _guard(as_json), _context(ctx, library) as sc:
        fields = svc.list_fields(sc)

        def text() -> str:
            if not fields:
                return "还没有定义领域；用 `vocab set discovery` 写入 discovery.yaml。"
            out: list[str] = []
            for f in fields:
                journals = "top 期刊" if f.journals == "top" else f"{len(f.journals)} 本期刊"
                out.append(
                    f"{f.name}  {journals}  检索式 {len(f.queries)} 条  "
                    f"水位 {f.last_scanned or '无'}"
                )
            return "\n".join(out)

        _emit([f.model_dump(mode="json") for f in fields], as_json, text)


@discover_app.command("run")
def discover_run(
    ctx: typer.Context,
    field: FieldArg,
    mode: Annotated[
        str, typer.Option("--mode", help="auto（有水位走增量，否则回溯）| backfill | incremental")
    ] = "auto",
    since: Annotated[str | None, typer.Option("--since", help="显式起点 YYYY-MM-DD")] = None,
    query: Annotated[
        list[str] | None,
        typer.Option("--query", help="只跑这几条检索式（可多次；不推进水位）"),
    ] = None,
    apply: Annotated[bool, typer.Option("--apply", help="真正查新；缺省只输出预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """对一个领域查新（缺省只预览，`--apply` 提交任务并前台跑）。"""
    with _guard(as_json), _context(ctx, library, "online") as sc:
        if mode not in ("auto", "backfill", "incremental"):
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, "--mode 只能是 auto、backfill、incremental"
            )
        params = svc.DiscoverParams(
            field=field,
            mode=mode,  # type: ignore[arg-type]
            since=_day(since, "--since") if since else None,
            queries=query or None,
        )
        if not apply:
            plan = svc.plan_discover(sc, params)
            _emit(
                plan,
                as_json,
                lambda: "\n".join([*plan_lines(plan), "（预览；加 --apply 开始查新）"]),
            )
            return
        rec = run_foreground(sc, "discover", params.model_dump(mode="json"), console=not as_json)
        out = (
            "\n".join(result_lines(svc.DiscoverResult.model_validate(rec.result)))
            if rec.result
            else ""
        )
        _finish(rec, as_json, out)


@discover_app.command("runs")
def discover_runs(
    ctx: typer.Context,
    field: Annotated[str | None, typer.Option("--field", help="只看这个领域")] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, help="最多列多少条")] = 20,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """列出查新记录（新的在前）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        runs = svc.list_runs(sc, field, limit)
        _emit(
            [r.model_dump(mode="json") for r in runs],
            as_json,
            lambda: "\n".join(_run_line(r) for r in runs) or "没有查新记录。",
        )


@discover_app.command("show")
def discover_show(
    ctx: typer.Context,
    run_id: RunArg,
    status: Annotated[
        list[str] | None,
        typer.Option(
            "--status", help="new / in_library / in_inbox / excluded / wanted / dismissed"
        ),
    ] = None,
    category: Annotated[str | None, typer.Option("--category", help="只看这个分类")] = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """查看一次查新的命中（可按状态、分类过滤）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        run = svc.get_run(sc, run_id)
        hits = svc.list_hits(
            sc,
            run_id,
            status=status or None,  # type: ignore[arg-type]  # 服务层校验取值
            category=category,
        )
        body: dict[str, Any] = {
            "run": run.model_dump(mode="json"),
            "hits": [h.model_dump(mode="json") for h in hits],
        }

        def text() -> str:
            lines = [_run_line(run), *(f"警告：{w}" for w in run.warnings)]
            lines.append(f"命中 {len(hits)} 条")
            lines.extend(_hit_line(h) for h in hits)
            return "\n".join(lines)

        _emit(body, as_json, text)


@discover_app.command("export")
def discover_export(
    ctx: typer.Context,
    run_id: RunArg,
    fmt: Annotated[
        str | None,
        typer.Option(
            "--format", help="ris 或 bibtex：导出题录文件（含摘要）；缺省导出 xlsx 与摘要"
        ),
    ] = None,
    keys: Annotated[
        list[str] | None, typer.Option("--keys", help="只导出这些候选 key（可多次）；缺省全部")
    ] = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """重新导出一次查新的 xlsx 与 summary.txt；加 `--format ris|bibtex` 导出给文献管理软件。"""
    with _guard(as_json), _context(ctx, library) as sc:
        if fmt is not None:
            if fmt not in ("ris", "bibtex"):
                raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "--format 只能是 ris 或 bibtex")
            path = export_refs(sc, run_id, fmt, keys or None)  # type: ignore[arg-type]
            _emit({"path": str(path)}, as_json, lambda: f"已导出：{path}")
            return
        if keys:
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "--keys 要与 --format 一起用")
        res = svc.export_run(sc, run_id)
        _emit(
            res,
            as_json,
            lambda: f"{res.summary.rstrip()}\n表格：{res.xlsx_path}\n摘要：{res.summary_path}",
        )


@discover_app.command("watermark")
def discover_watermark(
    ctx: typer.Context,
    field: Annotated[str | None, typer.Argument(help="领域名；省略则列出全部")] = None,
    set_: Annotated[str | None, typer.Option("--set", help="手工把水位改成 YYYY-MM-DD")] = None,
    note: Annotated[str, typer.Option("--note", help="修改说明")] = "",
    apply: Annotated[bool, typer.Option("--apply", help="真正修改；缺省只输出预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """查看各领域的扫描水位；`--set` 手工校正（缺省只预览）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        if set_ is not None:
            if field is None:
                raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "--set 需要同时给出领域名")
            day = _day(set_, "--set")
            plan = svc.plan_set_watermark(sc, field, day, note)
            if apply:
                wm = svc.apply_set_watermark(sc, field, day, note)
                _emit(
                    wm,
                    as_json,
                    lambda: f"{wm.field} 水位已改为 {wm.last_scanned}（原 {plan.old or '无'}）",
                )
            else:
                _emit(
                    plan,
                    as_json,
                    lambda: (
                        f"{plan.field} 水位：{plan.old or '无'} → {plan.new}"
                        + ("" if plan.changed else "（无变化）")
                        + "\n（预览；加 --apply 写入）"
                    ),
                )
            return
        marks = [svc.get_watermark(sc, field)] if field else svc.watermarks(sc)

        def text() -> str:
            lines: list[str] = []
            for w in marks:
                lines.append(f"{w.field}  {w.last_scanned or '无'}  历史 {len(w.history)} 条")
                lines.extend(
                    f"    {h.get('date', '?')}  {h.get('note', '')}" for h in w.history[-3:]
                )
            return "\n".join(lines) or "还没有定义领域。"

        _emit([w.model_dump(mode="json") for w in marks], as_json, text)


def register(app: typer.Typer) -> None:
    app.add_typer(discover_app, name="discover")
