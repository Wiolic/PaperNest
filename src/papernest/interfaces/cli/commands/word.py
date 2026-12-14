"""word status / styles / insert / refresh / style / bibliography-here / autocite / cite-selection /
plain / upgrade-legacy（规格 10 第 10 节、10g 第 5 节）。

这些命令改的是用户已打开的 Word 文档（Word 里一次 Ctrl+Z 可撤销），不改文献库。不传 `--doc`
时用唯一或活动文档，输出里写明是哪份。`plain` 与 `upgrade-legacy` 缺省只预览，`--apply` 才执行；
`autocite` 调 LLM、只读文档，加 `--apply` 才把每条建议的 `default_keys` 写进文档；
`cite-selection` 同理，只处理 Word 里选中的一句，`--target` 只读目标、不调 LLM。
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated

import typer

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.cli.commands._common import (
    JsonOpt,
    LibraryOpt,
    _context,
    _dump,
    _emit,
    _guard,
)
from papernest.interfaces.cli.commands._knowledge import split_keywords
from papernest.interfaces.cli.commands._selection import (
    CitekeyOpt,
    JournalOpt,
    KeywordRegexOpt,
    StatusOpt,
    TagOpt,
    TitleRegexOpt,
    TopJournalsOpt,
    YearFromOpt,
    YearToOpt,
    build_selection,
)
from papernest.interfaces.cli.commands.ingest import _job_json
from papernest.services import word
from papernest.services.jobs import run_foreground
from papernest.services.word import (
    AutociteApplyResult,
    AutociteChoice,
    AutociteParams,
    AutociteResult,
    DocStatus,
    InsertResult,
    LegacyApplyResult,
    LegacyPlan,
    PlainCopyPlan,
    PlainCopyResult,
    RefreshResult,
    SelCiteApplyResult,
    SelCiteParams,
    SelCiteResult,
    SelCiteTarget,
)

word_app = typer.Typer(
    help="Word 引用（会修改已打开的 Word 文档，可在 Word 里撤销）", no_args_is_help=True
)

DocOpt = Annotated[
    str | None,
    typer.Option("--doc", help="文档 key 或名字；缺省取唯一或活动文档，输出里写明是哪份"),
]


# ---- 文字渲染 ----


def _refresh_lines(r: RefreshResult) -> list[str]:
    head = f"文档：{r.document or '（未知）'}，样式 {r.style}"
    lines = [
        head,
        f"引用 {r.citations} 处，参考文献 {r.references} 条，改写 {r.changed} 处",
    ]
    lines += [f"  [未识别引用] {u.text}（{u.paragraph}）" for u in r.unknown]
    lines += [f"  [已修复] {a} → {b}" for a, b in r.repaired]
    lines += [f"  [按快照渲染] {k}" for k in r.from_snapshot]
    lines += [f"  [库里已无] {k}" for k in r.missing]
    lines += [f"  [警告] {w}" for w in r.warnings]
    return lines


def _status_lines(s: DocStatus) -> list[str]:
    d = s.document
    lines = [
        f"文档：{d.name}{'（活动）' if d.active else ''}",
        f"样式：{s.style or '尚未使用'}",
        f"引用 {s.citations} 处，文献 {s.references} 篇，参考文献表 {s.bibliographies} 个",
        f"修订：{'开' if s.track_revisions else '关'}",
    ]
    if s.other_story_citations:
        lines.append(f"脚注/文本框里的引用 {s.other_story_citations} 处（未处理）")
    if s.legacy_citemap:
        lines.append("旁边有旧系统的 citemap，可用 `word upgrade-legacy` 升级")
    lines += [f"  [未识别引用] {u.text}（{u.paragraph}）" for u in s.unknown]
    lines += [f"  [库里已无] {k}" for k in s.missing]
    lines += [f"  [警告] {w}" for w in s.warnings]
    return lines


def _suggestions_lines(res: AutociteResult) -> list[str]:
    lines = [
        f"文档：{res.doc_key}",
        f"共 {len(res.suggestions)} 条建议，跳过 {res.skipped_paragraphs} 个段落，"
        f"LLM 调用 {res.llm_calls} 次",
    ]
    for s in res.suggestions:
        if not s.needs_citation:
            continue
        mark = "已有引用" if s.already_cited else ("未定位" if not s.located else "")
        lines.append(
            f"[{s.sid}] P{s.para_index} {s.sentence[:60]}" + (f"（{mark}）" if mark else "")
        )
        lines += [f"    support  {j.citekey}：{j.reason}" for j in s.support]
        lines += [f"    contradict  {j.citekey}：{j.reason}" for j in s.contradict]
        if s.default_keys:
            lines.append(f"    默认引用：{', '.join(s.default_keys)}")
    return lines


def _autocite_apply_lines(a: AutociteApplyResult) -> list[str]:
    lines = [f"已写入 {len(a.inserted)} 处引用（文档：{a.document}），可在 Word 里撤销"]
    lines += [f"  [未定位] {n.sid}：{n.sentence[:60]}" for n in a.not_located]
    lines += [f"  [警告] {w}" for w in a.warnings]
    return lines


def _plain_plan_lines(p: PlainCopyPlan) -> list[str]:
    c = p.counts
    lines = [
        f"文档：{p.doc_name}",
        f"本软件引用 {c.cites} 处，参考文献表 {c.bibliographies} 个，其他软件引文域 "
        f"{c.citation_fields} 个，其他域 {c.other_fields} 个（不动）",
        f"副本路径：{p.copy_path}（原文档不改）",
    ]
    for kind, n in c.fields.items():
        if n:
            lines.append(f"  {kind}：{n}")
    return lines


def _legacy_plan_lines(p: LegacyPlan) -> list[str]:
    lines = [
        f"文档：{p.doc_name}",
        f"citemap：{p.citemap_path}",
        f"旧样式 {p.legacy_style or '未知'}，升级后样式 {p.target_style}",
        f"可转换标记 {len(p.markers)} 处；未知编号 {len(p.unknown_markers)} 处（原样保留）；"
        f"库里已无 {len(p.missing_markers)} 处（不转换）",
    ]
    if p.note:
        lines.append(f"说明：{p.note}")
    if p.references_preview:
        lines.append("旧参考文献小节（将整体换成参考文献表）前几段：")
        lines += [f"    {t}" for t in p.references_preview]
    lines += [f"  [未知标记] {m.marker}（{m.paragraph}）" for m in p.unknown_markers]
    lines += [f"  [库里已无] {k}" for k in p.missing]
    lines += [f"  [警告] {w}" for w in p.warnings]
    return lines


# ---- 只读 ----


@word_app.command("status")
def status(
    ctx: typer.Context, doc: DocOpt = None, library: LibraryOpt = None, as_json: JsonOpt = False
) -> None:
    """列出 Word 里打开的文档；带 --doc 时显示那一份的引用状态。"""
    with _guard(as_json), _context(ctx, library) as sc:
        if doc is not None:
            st = word.document_status(sc, doc)
            _emit(st, as_json, lambda: "\n".join(_status_lines(st)))
            return
        docs = word.list_documents(sc)
        payload = {"documents": [d.model_dump(mode="json") for d in docs]}

        def render() -> str:
            if not docs:
                return "Word 里没有打开的文档"
            return "\n".join(
                f"{'*' if d.active else ' '} {d.name}"
                + ("" if d.saved else "（有未保存改动）")
                + ("（只读）" if d.read_only else "")
                for d in docs
            )

        _emit(payload, as_json, render)


@word_app.command("styles")
def styles(ctx: typer.Context, library: LibraryOpt = None, as_json: JsonOpt = False) -> None:
    """列出可用的引用样式。"""
    with _guard(as_json), _context(ctx, library) as sc:
        items = word.list_word_styles(sc)
        payload = [asdict(s) for s in items]

        def render() -> str:
            return "\n".join(
                f"{s.id}\t{s.name}\t{s.kind}" + ("" if s.available else f"\t[不可用：{s.error}]")
                for s in items
            )

        _emit(payload, as_json, render)


# ---- 改文档 ----


@word_app.command("insert")
def insert(
    ctx: typer.Context,
    citekeys: Annotated[list[str], typer.Argument(help="要引用的 citekey（1–20 个）")],
    doc: DocOpt = None,
    no_merge: Annotated[
        bool, typer.Option("--no-merge", help="光标紧邻已有引用时也另插一处，不合并")
    ] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """在光标处插入引用并刷新整份文档（Word 里一次 Ctrl+Z 可撤销）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        res: InsertResult = word.insert_citation(sc, doc, citekeys, not no_merge)

        def render() -> str:
            head = f"已{'合并进相邻引用' if res.merged else '插入'}：{res.rendered_text}"
            return "\n".join([head, *_refresh_lines(res.refresh)])

        _emit(res, as_json, render)


@word_app.command("refresh")
def refresh(
    ctx: typer.Context, doc: DocOpt = None, library: LibraryOpt = None, as_json: JsonOpt = False
) -> None:
    """刷新整份文档的引用与参考文献表。"""
    with _guard(as_json), _context(ctx, library) as sc:
        res = word.refresh_document(sc, doc)
        _emit(res, as_json, lambda: "\n".join(_refresh_lines(res)))


@word_app.command("style")
def style(
    ctx: typer.Context,
    style_id: Annotated[str, typer.Argument(metavar="ID", help="样式 id（见 `word styles`）")],
    doc: DocOpt = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """给文档换引用样式并刷新。"""
    with _guard(as_json), _context(ctx, library) as sc:
        res = word.set_style(sc, doc, style_id)
        _emit(res, as_json, lambda: "\n".join(_refresh_lines(res)))


@word_app.command("bibliography-here")
def bibliography_here(
    ctx: typer.Context, doc: DocOpt = None, library: LibraryOpt = None, as_json: JsonOpt = False
) -> None:
    """把参考文献表移到光标所在段落之后（没有表就在光标处新建）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        res = word.move_bibliography_here(sc, doc)
        _emit(res, as_json, lambda: "\n".join(_refresh_lines(res)))


# ---- 自动建议 ----


def _default_choices(res: AutociteResult) -> list[AutociteChoice]:
    """最保守的口径：只写已定位、尚无引用、且有默认引用的建议。"""
    return [
        AutociteChoice(sid=s.sid, citekeys=list(s.default_keys))
        for s in res.suggestions
        if s.needs_citation and s.located and not s.already_cited and s.default_keys
    ]


@word_app.command("autocite")
def autocite(
    ctx: typer.Context,
    doc: DocOpt = None,
    selection_only: Annotated[
        bool, typer.Option("--selection-only", help="只分析当前选中文字所在的段落")
    ] = False,
    max_candidates: Annotated[
        int, typer.Option("--max-candidates", min=1, max=200, help="每条论点送判的候选上限")
    ] = 30,
    yes: Annotated[bool, typer.Option("--yes", help="确认预计调用 LLM 超过 20 次的请求")] = False,
    estimate: Annotated[
        bool, typer.Option("--estimate", help="只估算段落数与调用次数，不调 LLM")
    ] = False,
    apply: Annotated[
        bool,
        typer.Option(
            "--apply",
            help="跑完后直接把每条建议的默认引用写进文档（已有引用、未定位、无默认的跳过）",
        ),
    ] = False,
    citekey: CitekeyOpt = None,
    tag: TagOpt = None,
    journal: JournalOpt = None,
    top_journals: TopJournalsOpt = False,
    title_regex: TitleRegexOpt = None,
    keyword_regex: KeywordRegexOpt = None,
    year_from: YearFromOpt = None,
    year_to: YearToOpt = None,
    status: StatusOpt = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """自动为文档里缺引用的句子找文献（调 LLM，只读文档）；加 --apply 才写入。"""
    with _guard(as_json), _context(ctx, library, "none" if estimate else "online") as sc:
        sel = build_selection(
            citekey,
            tag,
            journal,
            top_journals,
            title_regex,
            keyword_regex,
            year_from,
            year_to,
            status,
        )
        params = AutociteParams(
            doc=doc,
            scope="selection" if selection_only else "document",
            selection=sel,
            max_candidates=max_candidates,
            confirm=yes,
        )
        if estimate:
            est = word.estimate_autocite(sc, params)
            _emit(
                est,
                as_json,
                lambda: "\n".join(
                    [
                        f"文档：{est.document}",
                        f"分析 {est.paragraphs} 段、{est.characters} 字，分 {est.chunks} 块",
                        f"候选文献 {est.selected_papers} 篇，预计最多调用 LLM "
                        f"{est.estimated_calls_max} 次"
                        + (
                            f"（超过 {est.threshold} 次，实际运行须加 --yes）"
                            if est.needs_confirmation
                            else ""
                        ),
                    ]
                ),
            )
            return
        try:
            word.prepare_autocite(sc, params)
        except PaperNestError as e:
            if e.code == ErrorCode.CONFIRMATION_REQUIRED:
                raise PaperNestError(e.code, f"{e.message}；加 --yes 确认", e.details) from e
            raise
        rec = run_foreground(
            sc, "word_autocite", params.model_dump(mode="json"), console=not as_json
        )
        if rec.status != "succeeded" or rec.result is None:
            if as_json:
                typer.echo(_dump(_job_json(rec)))
            elif rec.status == "cancelled":
                typer.echo(f"任务已取消（{rec.id}）", err=True)
            else:
                typer.echo(f"错误：{(rec.error or {}).get('message', '任务失败')}", err=True)
            raise typer.Exit(130 if rec.status == "cancelled" else 1)
        result = AutociteResult.model_validate(rec.result)
        applied: AutociteApplyResult | None = None
        if apply:
            # 用任务读到的那份文档的 key，免得中途切换活动文档后写错地方
            applied = word.apply_autocite(sc, result.doc_key, rec.id, _default_choices(result))
        if as_json:
            payload = _job_json(rec)
            if applied is not None:
                payload["apply"] = applied.model_dump(mode="json")
            typer.echo(_dump(payload))
            return
        lines = _suggestions_lines(result)
        if applied is not None:
            lines += _autocite_apply_lines(applied)
        else:
            lines.append(f"任务 {rec.id}；确认后可加 --apply 重跑写入，或用 REST/界面逐条选择")
        typer.echo("\n".join(lines))


# ---- 选中文字引文献（10g） ----


def _target_lines(t: SelCiteTarget) -> list[str]:
    lines = [f"文档：{t.document}", f"第 {t.para_index} 段：{t.sentence}"]
    lines.append("句末已有引用，插入会合并进去" if t.already_cited else "句末还没有引用")
    if t.anchor is None:
        lines.append("没定位到句末：插入时会插在光标处")
    return lines


def _selcite_lines(res: SelCiteResult) -> list[str]:
    lines = _target_lines(res.target)
    lines.append(f"LLM 调用 {res.llm_calls} 次")
    if not res.claim.needs_citation:
        why = res.claim.reason_if_not or "未给理由"
        lines.append(f"这句不需要引用：{why}")
    lines += [f"  support  {j.citekey}：{j.reason}" for j in res.support]
    lines += [f"  contradict  {j.citekey}：{j.reason}" for j in res.contradict]
    if res.default_keys:
        lines.append(f"默认引用：{', '.join(res.default_keys)}")
    return lines


def _selcite_apply_lines(a: SelCiteApplyResult) -> list[str]:
    if a.not_located:
        lines = ["那句话改动过，找不到了，没有改文档，请重新选中"]
    elif a.at_caret:
        lines = [f"没找到句末，已插在光标处（文档：{a.document}）：{a.rendered_text}"]
    else:
        lines = [f"已插到句末（文档：{a.document}）：{a.rendered_text}，可在 Word 里撤销"]
    lines += [f"  [警告] {w}" for w in a.warnings]
    return lines


@word_app.command("cite-selection")
def cite_selection(
    ctx: typer.Context,
    doc: DocOpt = None,
    target: Annotated[
        bool, typer.Option("--target", help="只读 Word 里选中的一句（不调 LLM、不改文档）")
    ] = False,
    apply: Annotated[
        bool,
        typer.Option("--apply", help="跑完后把第一条 support 插到该句句末（没有 support 则不插）"),
    ] = False,
    keywords: Annotated[
        list[str] | None,
        typer.Option("--keywords", help="检索关键词（字面短语），可多次，也可逗号分隔"),
    ] = None,
    max_candidates: Annotated[
        int,
        typer.Option("--max-candidates", "--max", min=1, max=200, help="送判的候选上限"),
    ] = 30,
    yes: Annotated[bool, typer.Option("--yes", help="确认候选上限 > 190 的请求")] = False,
    citekey: CitekeyOpt = None,
    tag: TagOpt = None,
    journal: JournalOpt = None,
    top_journals: Annotated[
        bool, typer.Option("--top-journals", "--top", help="只选顶刊（与 --journal 互斥）")
    ] = False,
    title_regex: TitleRegexOpt = None,
    keyword_regex: KeywordRegexOpt = None,
    year_from: YearFromOpt = None,
    year_to: YearToOpt = None,
    status: StatusOpt = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """为 Word 里选中的一句（无选区取光标所在句）找支持文献；加 --apply 才写入句末。"""
    with _guard(as_json), _context(ctx, library, "none" if target else "online") as sc:
        if target:
            t = word.read_selection_target(sc, doc)
            _emit(t, as_json, lambda: "\n".join(_target_lines(t)))
            return
        params = SelCiteParams(
            doc=doc,
            selection=build_selection(
                citekey,
                tag,
                journal,
                top_journals,
                title_regex,
                keyword_regex,
                year_from,
                year_to,
                status,
            ),
            keywords=split_keywords(keywords),
            max_candidates=max_candidates,
            confirm=yes,
        )
        try:
            word.prepare_cite_selection(sc, params)
        except PaperNestError as e:
            if e.code == ErrorCode.CONFIRMATION_REQUIRED:
                raise PaperNestError(e.code, f"{e.message}；加 --yes 确认", e.details) from e
            raise
        rec = run_foreground(
            sc, "word_cite_selection", params.model_dump(mode="json"), console=not as_json
        )
        if rec.status != "succeeded" or rec.result is None:
            if as_json:
                typer.echo(_dump(_job_json(rec)))
            elif rec.status == "cancelled":
                typer.echo(f"任务已取消（{rec.id}）", err=True)
            else:
                typer.echo(f"错误：{(rec.error or {}).get('message', '任务失败')}", err=True)
            raise typer.Exit(130 if rec.status == "cancelled" else 1)
        result = SelCiteResult.model_validate(rec.result)
        applied: SelCiteApplyResult | None = None
        if apply and result.default_keys:
            applied = word.apply_cite_selection(sc, result.target, result.default_keys)
        if as_json:
            payload = _job_json(rec)
            if applied is not None:
                payload["apply"] = applied.model_dump(mode="json")
            typer.echo(_dump(payload))
            return
        lines = _selcite_lines(result)
        if applied is not None:
            lines += _selcite_apply_lines(applied)
        elif apply:
            lines.append("没有 support 文献，未插入")
        else:
            lines.append("确认后加 --apply 重跑，把第一条 support 插到句末")
        typer.echo("\n".join(lines))


# ---- 纯文本副本、旧文档升级 ----


@word_app.command("plain")
def plain(
    ctx: typer.Context,
    doc: DocOpt = None,
    apply: Annotated[bool, typer.Option("--apply", help="生成副本（缺省只预览）")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """转成纯文本副本（引用与参考文献变普通文字），原文档不改。"""
    with _guard(as_json), _context(ctx, library) as sc:
        plan = word.plan_plain_copy(sc, doc)
        if not apply:
            _emit(
                plan,
                as_json,
                lambda: "\n".join([*_plain_plan_lines(plan), "（预览；加 --apply 生成）"]),
            )
            return
        res: PlainCopyResult = word.apply_plain_copy(sc, plan)

        def render() -> str:
            lines = [f"已生成副本：{res.path}"]
            lines += [f"  [警告] {w}" for w in res.warnings]
            return "\n".join(lines)

        _emit(res, as_json, render)


@word_app.command("upgrade-legacy")
def upgrade_legacy(
    ctx: typer.Context,
    doc: DocOpt = None,
    apply: Annotated[bool, typer.Option("--apply", help="执行升级（缺省只预览）")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """把旧系统的 [n] 文字标记文档升级成本软件的引用（需要旁边的 <名>.citemap.json）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        plan = word.plan_upgrade_legacy(sc, doc)
        if not apply:
            _emit(
                plan,
                as_json,
                lambda: "\n".join([*_legacy_plan_lines(plan), "（预览；加 --apply 执行）"]),
            )
            return
        res: LegacyApplyResult = word.apply_upgrade_legacy(sc, plan)

        def render() -> str:
            lines = [f"已转换 {res.converted} 处标记，样式 {res.style}"]
            if res.references_replaced:
                lines.append("旧参考文献小节已换成参考文献表")
            lines += [f"  [未替换] {m.marker}（P{m.para_index}）" for m in res.not_replaced]
            if res.note:
                lines.append(f"说明：{res.note}")
            lines += [f"  [警告] {w}" for w in res.warnings]
            lines.append(res.hint)
            return "\n".join(lines)

        _emit(res, as_json, render)


def register(app: typer.Typer) -> None:
    app.add_typer(word_app, name="word")
