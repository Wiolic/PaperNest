"""入库相关 CLI：ingest、inbox、review（规格 05 第 11 节）；job 在 job.py。

入口层只做参数与输出；业务在 services.ingest、services.review、services.jobs。
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import typer
from typer.core import TyperGroup

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import JobRecord, ReviewItem
from papernest.interfaces.cli.commands import _maintenance as mrender
from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard
from papernest.services import ingest_meta as meta_service
from papernest.services import ingest_web as web_service
from papernest.services import maintenance_ops as ops
from papernest.services import review as review_service
from papernest.services.ingest import (
    IngestParams,
    IngestPlan,
    IngestReport,
    add_to_inbox,
    list_inbox,
    plan_ingest,
)
from papernest.services.ingest_meta import (
    DoiSource,
    FileSource,
    HitSource,
    MetaIngestReport,
    MetaPlan,
    MetaSource,
)
from papernest.services.ingest_web import IngestUrlReport, UrlIngestPlan
from papernest.services.jobs import run_foreground

EXIT_CANCELLED = 130


class _IngestGroup(TyperGroup):
    """`ingest url …` 走子命令；其余写法（`ingest [路径] --apply`）仍是原来的入库命令 run。"""

    # 不标注 click 的类型：新版 typer 自带一份 click，与独立安装的类型不兼容
    def resolve_command(self, ctx: Any, args: list[str]) -> Any:
        if args and args[0] not in self.commands:
            args = ["run", *args]
        return super().resolve_command(ctx, args)


ingest_app = typer.Typer(
    cls=_IngestGroup,
    help="入库：`ingest [路径…] [--apply]` 处理 PDF；`ingest url <网址>…` 从网址入库",
    no_args_is_help=False,
    invoke_without_command=False,
)
inbox_app = typer.Typer(help="inbox（待入库文件夹）", no_args_is_help=True)
review_app = typer.Typer(help="审核队列", no_args_is_help=True)

_ROLE = {"main": "主文献", "si": "SI", "weak_si": "弱信号 SI", "orphan_si": "孤儿 SI"}
_STATUS = {
    "pending": "待处理",
    "processed": "已处理",
    "awaiting_review": "等待审核",
    "claimed": "被占用",
    "skipped": "跳过",
}


def _render_plan(plan: IngestPlan) -> str:
    lines = [f"共 {len(plan.files)} 个文件，预计 LLM 调用约 {plan.llm_calls_estimate} 次"]
    for f in plan.files:
        extra = f"（{f.reason}）" if f.reason else ""
        lines.append(f"  [{_STATUS[f.status]}{extra}] {_ROLE[f.role]}  {f.path}")
    pending = len(plan.pending_mains)
    lines.append(f"待处理主文献 {pending} 篇；加 --apply 开始入库")
    return "\n".join(lines)


def _render_report(r: IngestReport) -> str:
    attached = f"已挂回 {len(r.attached)}，" if r.attached else ""
    lines = [
        f"入库 {len(r.ingested)} 篇，{attached}重复 {len(r.duplicates)}，待审核 {len(r.review)}，"
        f"跳过 {len(r.skipped)}，出错 {len(r.errors)}，LLM 调用 {r.llm_calls} 次"
    ]
    for i in r.ingested:
        si = f"（SI {len(i.si)} 个）" if i.si else ""
        lines.append(f"  [入库] {i.citekey}  ← {i.source}{si}")
        lines += [f"      警告：{w}" for w in i.warnings]
    for a in r.attached:
        si = f"（SI {len(a.si)} 个）" if a.si else ""
        lines.append(f"  [挂回] {a.source} → 已挂到 {a.citekey}{si}")
        lines += [f"      警告：{w}" for w in a.warnings]
        if a.review_id:
            lines.append(f"      笔记仅据摘要，可按全文重写：审核条目 {a.review_id}")
    lines += [f"  [SI 绑定] {b.source} → {b.citekey}" for b in r.si_bound]
    lines += [f"  [重复] {d.source} = {d.match}（{d.layer}）" for d in r.duplicates]
    lines += [f"  [出错] {e.source}：{e.code} {e.message}" for e in r.errors]
    if r.review:
        lines.append("  待审核条目：" + ", ".join(r.review) + "（papernest review list）")
    return "\n".join(lines)


def _job_json(rec: JobRecord) -> dict[str, Any]:
    return {
        "job_id": rec.id,
        "status": rec.status,
        "report": rec.result,
        "error": rec.error,
    }


def _finish(rec: JobRecord, as_json: bool, text: str) -> None:
    """按任务终态输出并设置退出码：cancelled → 130，failed → 1。"""
    if as_json:
        typer.echo(_dump_json(_job_json(rec)))
    if rec.status == "cancelled":
        if not as_json:
            typer.echo(
                f"任务已取消（{rec.id}），可用 `papernest job resume {rec.id}` 续跑。", err=True
            )
        raise typer.Exit(EXIT_CANCELLED)
    if rec.status == "failed":
        err = rec.error or {}
        if not as_json:
            typer.echo(f"错误：{err.get('message', '任务失败')}", err=True)
        raise typer.Exit(1)
    if not as_json:
        typer.echo(text)


def _dump_json(obj: Any) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False, indent=2)


# ---- ingest ----


@ingest_app.command("run", hidden=True)
def ingest(
    ctx: typer.Context,
    paths: Annotated[
        list[Path] | None, typer.Argument(help="来源文件夹或文件；缺省为库的 inbox/")
    ] = None,
    limit: Annotated[
        int | None, typer.Option("--limit", min=1, help="最多处理多少篇主文献")
    ] = None,
    include_non_journal: Annotated[
        bool,
        typer.Option(
            "--include-non-journal", help="非学术文献（手册、幻灯片、专利等）也按文献入库"
        ),
    ] = False,
    apply: Annotated[bool, typer.Option("--apply", help="真正入库；缺省只输出预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """把来源文件夹里的 PDF 入库（先预览，--apply 才执行）。"""
    # 预览不调 LLM、不触网，不应依赖密钥或网络客户端
    with _guard(as_json), _context(ctx, library, "online" if apply else "offline") as sc:
        params = IngestParams(
            sources=list(paths or []),
            limit=limit,
            skip_non_journal=False if include_non_journal else None,
        )
        if not apply:
            plan = plan_ingest(sc, params)
            _emit(plan, as_json, lambda: _render_plan(plan))
            return
        rec = run_foreground(sc, "ingest", params.model_dump(mode="json"), console=not as_json)
        text = _render_report(IngestReport.model_validate(rec.result)) if rec.result else ""
        _finish(rec, as_json, text)


_URL_ROUTE = {
    "pdf": "PDF",
    "webpage": "网页",
    "paper_landing": "论文落地页",
    "too_short": "正文过短",
    "failed": "抓取失败",
    "invalid": "网址不合法",
    "duplicate": "已在库中",
}
_URL_OUTCOME = {
    "ingested": "入库",
    "duplicate": "重复",
    "attached": "已挂回",
    "review": "待审核",
    "wanted": "已加入想要的文献",
    "in_library": "已在库中",
    "skipped": "跳过",
    "error": "出错",
}


def _render_url_plan(plan: UrlIngestPlan) -> str:
    lines = [f"共 {len(plan.items)} 个网址，预计 LLM 调用约 {plan.llm_calls} 次"]
    for it in plan.items:
        mark = "可入库" if it.selectable else "不入库"
        head = f"  [{it.index}] [{_URL_ROUTE.get(it.route, it.route)}｜{mark}] {it.url}"
        lines.append(head)
        detail = "；".join(x for x in (it.title, it.site_name, it.reason) if x)
        if detail:
            lines.append(f"        {detail}")
    lines += [f"警告：{w}" for w in plan.warnings]
    return "\n".join(lines)


def _render_url_report(r: IngestUrlReport) -> str:
    lines = [f"处理 {len(r.results)} 条，LLM 调用 {r.llm_calls} 次"]
    for x in r.results:
        ck = f" {x.citekey}" if x.citekey else ""
        msg = f"：{x.message}" if x.message else ""
        if x.outcome == "attached":
            lines.append(f"  [已挂回] 已挂到 {x.citekey} ← {x.url}{msg}")
        else:
            lines.append(f"  [{_URL_OUTCOME.get(x.outcome, x.outcome)}]{ck} ← {x.url}{msg}")
        lines += [f"      警告：{w}" for w in x.warnings]
    lines += [f"警告：{w}" for w in r.warnings]
    return "\n".join(lines)


@ingest_app.command("url")
def ingest_url(
    ctx: typer.Context,
    urls: Annotated[list[str], typer.Argument(help="要入库的网址（1–20 个）")],
    yes: Annotated[
        bool, typer.Option("--yes", help="不再询问，直接入库计划里可入库的条目")
    ] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """抓取网址、打印分流计划；确认（或 --yes）后入库。会联网，入库会调 LLM。"""
    with _guard(as_json), _context(ctx, library, "online") as sc:
        plan = web_service.plan_ingest_urls(sc, urls)
        ready = [it for it in plan.items if it.selectable]
        if not as_json:
            typer.echo(_render_url_plan(plan))
        if not ready:
            if as_json:
                typer.echo(_dump_json({"plan": plan.model_dump(mode="json"), "applied": False}))
            else:
                typer.echo("没有可入库的条目。")
            return
        if not yes:
            if as_json:
                # JSON 模式不交互：只输出计划，加 --yes 才执行
                typer.echo(_dump_json({"plan": plan.model_dump(mode="json"), "applied": False}))
                return
            if not typer.confirm(f"入库以上 {len(ready)} 条？", default=False):
                typer.echo("已取消，未入库。")
                return
        rec = web_service.apply_ingest_urls(sc, plan.plan_id, None, runner=None)
        if as_json:
            typer.echo(
                _dump_json(
                    {"plan": plan.model_dump(mode="json"), "applied": True, **_job_json(rec)}
                )
            )
            if rec.status == "failed":
                raise typer.Exit(1)
            return
        text = _render_url_report(IngestUrlReport.model_validate(rec.result)) if rec.result else ""
        _finish(rec, False, text)


# ---- ingest meta（只入题录，规格 10e 第 9 节） ----

_VERDICT = {"new": "新", "duplicate": "已在库", "invalid": "无效"}


def render_meta_plan(plan: MetaPlan) -> str:
    new = sum(1 for i in plan.items if i.verdict == "new")
    dup = sum(1 for i in plan.items if i.verdict == "duplicate")
    bad = sum(1 for i in plan.items if i.verdict == "invalid")
    lines = [
        f"共 {len(plan.items)} 条，新 {new}，已在库 {dup}，无效 {bad}；"
        f"{'写简版笔记' if plan.write_notes else '只存题录'}，"
        f"预计 LLM 调用 {plan.llm_calls} 次，联网约 {plan.network_calls_estimate} 次"
    ]
    for i in plan.items:
        mark = "☑" if i.selected_default else "☐"
        where = " ".join(x for x in (i.journal or "", str(i.year or "")) if x)
        extra = f"（{i.reason}）" if i.reason else ""
        match = f" → {i.match}" if i.match else ""
        lines.append(
            f"  {mark} {i.key}  [{_VERDICT[i.verdict]}{extra}] {i.title or '(待查)'}"
            f" | {where or '-'} | {i.doi or '无 DOI'}{match}"
        )
        lines += [f"        警告：{w}" for w in i.warnings]
    lines += [
        f"  解析失败：第 {e.line} 行（第 {e.index} 条）{e.message}" for e in plan.parse_errors
    ]
    lines += [f"警告：{w}" for w in plan.warnings]
    return "\n".join(lines)


def render_meta_report(r: MetaIngestReport) -> str:
    lines = [
        f"新建 {len(r.created)}，重复 {len(r.duplicates)}，待审核 {len(r.reviews)}，"
        f"失败 {len(r.failed)}，无效 {len(r.invalid)}，LLM 调用 {r.llm_calls} 次"
    ]
    for c in r.created:
        basis = "仅据摘要" if c.note_basis == "abstract" else "只有题录"
        lines.append(f"  [新建] {c.citekey}（{basis}）{c.title}")
        lines += [f"      警告：{w}" for w in c.warnings]
    for d in r.duplicates:
        lines.append(f"  [重复] {d.title or d.key} = {d.match or '本批内'}（{d.layer}）")
    lines += [f"  [待审核] {x.key}：{x.item_id}（{x.reason}）" for x in r.reviews]
    lines += [f"  [失败] {x.key}：{x.reason}" for x in r.failed]
    lines += [f"  [无效] {x.key}：{x.reason}" for x in r.invalid]
    lines += [f"警告：{w}" for w in r.warnings]
    if r.reviews:
        lines.append("待审核条目用 `papernest review list` 查看")
    return "\n".join(lines)


def _meta_source(dois: list[str] | None, file: Path | None, hits: list[str] | None) -> MetaSource:
    if sum([bool(dois), file is not None, bool(hits)]) != 1:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, "请三选一：--doi D…、--file F 或 --hits RUN:KEY…"
        )
    if dois:
        return DoiSource(kind="doi", dois=[x for d in dois for x in d.split()])
    if file is not None:
        return FileSource(kind="file", path=str(file))
    runs: dict[str, list[str]] = {}
    for h in hits or []:
        run_id, sep, key = h.partition(":")
        if not sep or not run_id or not key:
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, f"--hits 要写成 RUN:KEY：{h}")
        runs.setdefault(run_id, []).append(key)
    if len(runs) != 1:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "--hits 一次只能取自同一次查新")
    ((run_id, keys),) = runs.items()
    return HitSource(kind="hit", run_id=run_id, keys=keys)


@ingest_app.command("meta")
def ingest_meta(
    ctx: typer.Context,
    doi: Annotated[
        list[str] | None, typer.Option("--doi", help="DOI（可多次，或空格分隔）")
    ] = None,
    file: Annotated[
        Path | None, typer.Option("--file", help="RIS 或 BibTeX 文件（只存题录，默认不调 LLM）")
    ] = None,
    hits: Annotated[
        list[str] | None, typer.Option("--hits", help="查新候选 RUN:KEY（可多次）")
    ] = None,
    notes: Annotated[
        bool | None,
        typer.Option(
            "--notes/--no-notes", help="按摘要写简版笔记（会调 LLM）；缺省：文件否、其余是"
        ),
    ] = None,
    apply: Annotated[bool, typer.Option("--apply", help="真正入库；缺省只打印计划")] = False,
    yes: Annotated[bool, typer.Option("--yes", help="LLM 调用超过 20 次时确认")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """只入题录（没有 PDF）：DOI、查新候选或 RIS/BibTeX 文件；会建条目，写笔记时调 LLM。"""
    with _guard(as_json), _context(ctx, library, "online" if apply else "offline") as sc:
        plan = meta_service.plan_ingest_meta(sc, _meta_source(doi, file, hits), write_notes=notes)
        if not apply:
            _emit(
                plan,
                as_json,
                lambda: "\n".join([render_meta_plan(plan), "（预览；加 --apply 入库）"]),
            )
            return
        if not as_json:
            typer.echo(render_meta_plan(plan))
        rec = meta_service.apply_ingest_meta(sc, plan.plan_id, None, write_notes=notes, confirm=yes)
        text = render_meta_report(MetaIngestReport.model_validate(rec.result)) if rec.result else ""
        _finish(rec, as_json, text)


# ---- inbox ----


@inbox_app.command("add")
def inbox_add(
    ctx: typer.Context,
    files: Annotated[list[Path], typer.Argument(help="要放进 inbox 的文件")],
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """把文件复制进库的 inbox/（文件名会被净化，相同内容不重复）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        out: list[dict[str, str]] = []
        for f in files:
            if not f.is_file():
                raise PaperNestError(ErrorCode.SOURCE_MISSING, f"文件不存在：{f}", {"path": str(f)})
            dest = add_to_inbox(sc, f.name, f.read_bytes())
            out.append({"source": str(f), "inbox": str(dest)})
        _emit(out, as_json, lambda: "\n".join(f"{o['source']} → {o['inbox']}" for o in out))


@inbox_app.command("list")
def inbox_list(ctx: typer.Context, library: LibraryOpt = None, as_json: JsonOpt = False) -> None:
    """列出 inbox/ 里待入库的文件。"""
    with _guard(as_json), _context(ctx, library) as sc:
        files = list_inbox(sc)

        def render() -> str:
            if not files:
                return "inbox 是空的。"
            return "\n".join(f"{f.path}  {f.size} 字节  {f.modified}" for f in files)

        _emit([f.model_dump(mode="json") for f in files], as_json, render)


@inbox_app.command("clear")
def inbox_clear(
    ctx: typer.Context,
    apply: Annotated[bool, typer.Option("--apply", help="真正执行；缺省只输出预览")] = False,
    yes: Annotated[
        bool, typer.Option("--yes", help="确认超过 5 个文件的清理（需与 --apply 同用）")
    ] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """清空 inbox（文件进回收区，可恢复；缺省只预览，--apply 才执行）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        req = ops.ClearInboxRequest(confirm=yes)
        plan = ops.plan_clear_inbox_request(sc, req)
        if apply and plan.needs_confirmation and not yes:
            if not as_json:
                typer.echo("\n".join(mrender.clear_inbox_lines(plan)))
            raise mrender.need_yes_error("一次清理的 inbox 文件")
        result = ops.apply_clear_inbox_request(sc, req) if apply else None
        mrender.emit_op(
            plan,
            result,
            as_json,
            mrender.clear_inbox_lines(plan),
            mrender.clear_inbox_result_lines(result) if result else [],
        )


# ---- review ----


def _item_line(i: ReviewItem) -> str:
    src = i.payload.get("source", {}).get("original_name", "")
    if not src:  # meta_check 带 candidate，fulltext_rewrite 带 citekey
        src = (i.payload.get("candidate") or {}).get("title") or i.payload.get("citekey", "")
    return f"{i.id}  [{i.kind}]  {src}  {i.payload.get('message', '')}"


@review_app.command("list")
def review_list(
    ctx: typer.Context,
    kind: Annotated[str | None, typer.Option("--kind", help="只看某一类")] = None,
    all_: Annotated[bool, typer.Option("--all", help="包含已处理的")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """列出审核条目（缺省只列待处理）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        items = review_service.list_items(sc, status="all" if all_ else "open", kind=kind)
        _emit(
            [i.model_dump(mode="json") for i in items],
            as_json,
            lambda: "\n".join(_item_line(i) for i in items) or "没有待处理的审核条目。",
        )


@review_app.command("show")
def review_show(
    ctx: typer.Context,
    item_id: Annotated[str, typer.Argument(help="审核条目 id")],
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """查看一个审核条目的全部内容。"""
    with _guard(as_json), _context(ctx, library) as sc:
        item = review_service.get_item(sc, item_id)
        actions = review_service.ACTIONS[item.kind]

        def render() -> str:
            lines = [_item_line(item), f"状态：{item.status}　可选 action：{', '.join(actions)}"]
            lines += [f"  {k}: {v}" for k, v in item.payload.items() if k != "message"]
            return "\n".join(lines)

        _emit({**item.model_dump(mode="json"), "actions": actions}, as_json, render)


@review_app.command("resolve")
def review_resolve(
    ctx: typer.Context,
    item_id: Annotated[str, typer.Argument(help="审核条目 id")],
    action: Annotated[str, typer.Option("--action", help="裁决动作，见 review show")],
    citekey: Annotated[str | None, typer.Option("--citekey")] = None,
    doi: Annotated[str | None, typer.Option("--doi")] = None,
    year: Annotated[int | None, typer.Option("--year")] = None,
    journal: Annotated[str | None, typer.Option("--journal")] = None,
    journal_abbr: Annotated[str | None, typer.Option("--journal-abbr")] = None,
    condensed_title: Annotated[str | None, typer.Option("--condensed-title")] = None,
    title: Annotated[str | None, typer.Option("--title", help="只对网页条目生效：补标题")] = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """裁决一个审核条目；会导致入库的裁决当场完成。"""
    with _guard(as_json), _context(ctx, library, "online") as sc:
        decision = {
            k: v
            for k, v in {
                "action": action,
                "citekey": citekey,
                "doi": doi,
                "year": year,
                "journal": journal,
                "journal_abbr": journal_abbr,
                "condensed_title": condensed_title,
                "title": title,
            }.items()
            if v is not None
        }
        res = review_service.resolve(sc, item_id, decision, "user:cli")

        def render() -> str:
            lines = [f"已裁决 {res.item.id}（{action}）"]
            if res.citekey:
                lines.append(f"citekey：{res.citekey}")
            lines += [f"警告：{w}" for w in res.warnings]
            return "\n".join(lines)

        _emit(res, as_json, render)


def register(app: typer.Typer) -> None:
    app.add_typer(ingest_app, name="ingest")
    app.add_typer(inbox_app, name="inbox")
    app.add_typer(review_app, name="review")
