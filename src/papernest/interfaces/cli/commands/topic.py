"""topic digest / draft / list / show / check / save / docx（规格 07 第 3、8 节）。

digest、list、show、check、docx 不改笔记也不调 LLM；draft 调 1 次总结档 LLM，只写 exports/；
save 是唯一写 `topics/` 的命令，缺省只预览，`--apply` 才写。
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.cli.commands._common import (
    JsonOpt,
    LibraryOpt,
    _context,
    _emit,
    _guard,
    _read_input_file,
)
from papernest.interfaces.cli.commands._knowledge import (
    check_lines,
    draft_lines,
    save_lines,
    topic_info_line,
)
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
from papernest.interfaces.cli.commands.ingest import _finish
from papernest.services import topics
from papernest.services.jobs import run_foreground
from papernest.services.knowledge_ops import save_topic_request, topic_docx_request
from papernest.services.topics import DraftParams, DraftResult

topic_app = typer.Typer(help="主题综述", no_args_is_help=True)

NameArg = Annotated[str, typer.Argument(help="综述名（会转成安全的文件名）")]


@topic_app.command("digest")
def topic_digest(
    ctx: typer.Context,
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
    """列出选中文献的综述素材（体系、方法要点、关键结果），不调 LLM。"""
    with _guard(as_json), _context(ctx, library) as sc:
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
        digest = topics.build_digest(sc, sel)

        def render() -> str:
            lines = [f"共 {len(digest.papers)} 篇"]
            for p in digest.papers:
                venue = f"{p.journal or '未知期刊'}, {p.year if p.year is not None else '年份未知'}"
                lines.append(f"  {p.citekey} — 《{p.title}》({venue})")
            lines += [
                f"  [疑似重复] {d.a} ~ {d.b}（{d.similarity:.2f}）" for d in digest.duplicates
            ]
            lines += [f"  [警告] {w}" for w in digest.warnings]
            return "\n".join(lines)

        _emit(digest, as_json, render)


@topic_app.command("draft")
def topic_draft(
    ctx: typer.Context,
    name: NameArg,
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
    """让 LLM 起草综述（1 次总结档调用），草稿写到 exports/topics/<名>.draft.md。"""
    with _guard(as_json), _context(ctx, library, "online") as sc:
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
        params = DraftParams(name=name, selection=sel)
        rec = run_foreground(sc, "topic_draft", params.model_dump(mode="json"), console=not as_json)
        out = "\n".join(draft_lines(DraftResult.model_validate(rec.result))) if rec.result else ""
        _finish(rec, as_json, out)


@topic_app.command("list")
def topic_list(ctx: typer.Context, library: LibraryOpt = None, as_json: JsonOpt = False) -> None:
    """列出 topics/ 下的综述。"""
    with _guard(as_json), _context(ctx, library) as sc:
        infos = topics.list_topics(sc)
        _emit(
            [i.model_dump(mode="json") for i in infos],
            as_json,
            lambda: "\n".join(topic_info_line(i) for i in infos) or "还没有主题综述。",
        )


@topic_app.command("show")
def topic_show(
    ctx: typer.Context, name: NameArg, library: LibraryOpt = None, as_json: JsonOpt = False
) -> None:
    """输出一篇综述的 Markdown 原文。"""
    with _guard(as_json), _context(ctx, library) as sc:
        md = topics.read_topic(sc, name)
        _emit({"name": name, "slug": topics.topic_slug(name), "markdown": md}, as_json, lambda: md)


@topic_app.command("check")
def topic_check(
    ctx: typer.Context,
    name: Annotated[str | None, typer.Argument(help="已保存的综述名")] = None,
    file: Annotated[Path | None, typer.Option("--file", help="改为检查这个 Markdown 文件")] = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """检查综述里的双括号引用（citekey）是否都在库里（给综述名，或用 --file 给文件）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        if (name is None) == (file is None):
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "请二选一：给综述名，或用 --file")
        md = topics.read_topic(sc, name) if name is not None else _read_input_file(file)  # type: ignore[arg-type]
        check = topics.check_topic(sc, md)
        _emit(check, as_json, lambda: "\n".join(check_lines(check)))


@topic_app.command("save")
def topic_save(
    ctx: typer.Context,
    name: NameArg,
    file: Annotated[Path, typer.Option("--file", help="要保存的 Markdown 文件（UTF-8）")],
    apply: Annotated[bool, typer.Option("--apply", help="真正写入 topics/；缺省只预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """把 Markdown 保存为 topics/<名>.md（新建或覆盖；缺省只预览，--apply 才写）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        out = save_topic_request(sc, name, _read_input_file(file), apply)
        _emit(out, as_json, lambda: "\n".join(save_lines(out)))


@topic_app.command("docx")
def topic_docx(
    ctx: typer.Context, name: NameArg, library: LibraryOpt = None, as_json: JsonOpt = False
) -> None:
    """把综述转成 Word 文档，写到 exports/topics/<名>.docx。"""
    with _guard(as_json), _context(ctx, library) as sc:
        res = topic_docx_request(sc, name)

        def render() -> str:
            lines = [f"已生成：{res.path}", f"段落 {res.paragraphs}，表格 {res.tables}"]
            lines += [f"  [缺失引用] {c}" for c in res.missing_citekeys]
            lines += [f"  [警告] {w}" for w in res.warnings]
            return "\n".join(lines)

        _emit(res, as_json, render)


def register(app: typer.Typer) -> None:
    app.add_typer(topic_app, name="topic")
