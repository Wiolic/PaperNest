"""debug：单独试一个外部服务。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated, Any, Literal

import typer

from papernest.adapters import secrets
from papernest.adapters.base import UsageRecord
from papernest.adapters.crossref import CrossrefApi
from papernest.adapters.http import HttpClient
from papernest.adapters.llm import OpenAICompatLLM
from papernest.adapters.pdf_text import PdfiumExtractor
from papernest.adapters.unpaywall import UnpaywallApi
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import Library
from papernest.core.models import LibraryConfig
from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard

debug_app = typer.Typer(help="调试：单独试一个外部服务", no_args_is_help=True)


def _config_of(ctx: typer.Context, local: Path | None) -> LibraryConfig:
    """给了库就读库的配置，没给用默认值（debug 命令可不带库运行）。"""
    obj: dict[str, Any] = ctx.obj or {}
    root = local or obj.get("library")
    if root is None:
        import os

        root = os.environ.get("PAPERNEST_LIBRARY")
    return Library.open(Path(root)).config if root else LibraryConfig()


@debug_app.command("llm")
def debug_llm(
    ctx: typer.Context,
    text: Annotated[str, typer.Argument(help="发给模型的文字")],
    tier: Annotated[str, typer.Option("--tier", help="extract | summarize")] = "extract",
    system: Annotated[str, typer.Option("--system", help="系统提示")] = "",
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """用当前密钥发一次请求并显示回复。"""
    with _guard(as_json):
        if tier not in ("extract", "summarize"):
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "--tier 只能是 extract 或 summarize")
        tier_v: Literal["extract", "summarize"] = "extract" if tier == "extract" else "summarize"
        cfg = _config_of(ctx, library)
        key = secrets.get_llm_api_key()
        if not key:
            raise PaperNestError(
                ErrorCode.CREDENTIALS_MISSING,
                "未设置 LLM 密钥：运行 `papernest config set-key` 或设置环境变量 "
                "PAPERNEST_LLM_API_KEY",
            )
        usage: list[UsageRecord] = []
        llm = OpenAICompatLLM(cfg.llm, key, usage_sink=usage.append)
        reply = llm.complete_text(tier_v, system, text)
        # 有库时把用量记进库的 state，供 `papernest usage` 查看
        obj: dict[str, Any] = ctx.obj or {}
        if usage and (library or obj.get("library")):
            with _context(ctx, library) as sc:
                for r in usage:
                    sc.state.usage_add(**r.model_dump())
        info = {"tier": tier, "reply": reply, "usage": [u.model_dump(mode="json") for u in usage]}
        _emit(info, as_json, lambda: reply)


@debug_app.command("pdf-text")
def debug_pdf_text(
    file: Annotated[Path, typer.Argument(help="PDF 或 docx 文件")],
    max_chars: Annotated[int | None, typer.Option("--max-chars", min=1)] = None,
    pages: Annotated[int | None, typer.Option("--pages", min=1, help="最多读几页")] = None,
    as_json: JsonOpt = False,
) -> None:
    """抽取文字：输出页数、字符数、是否扫描件、前 500 字。"""
    with _guard(as_json):
        r = PdfiumExtractor().extract(file, max_chars=max_chars, max_pages=pages)
        info = {
            "page_count": r.page_count,
            "char_count": r.char_count,
            "is_scanned": r.is_scanned,
            "truncated": r.truncated,
            "head": r.text()[:500],
        }

        def render() -> str:
            return "\n".join(
                [
                    f"页数：{r.page_count}　字符数：{r.char_count}　"
                    f"扫描件：{'是' if r.is_scanned else '否'}"
                    f"{'　（已截断）' if r.truncated else ''}",
                    "---",
                    str(info["head"]),
                ]
            )

        _emit(info, as_json, render)


@debug_app.command("crossref")
def debug_crossref(
    ctx: typer.Context,
    doi: Annotated[str | None, typer.Option("--doi")] = None,
    title: Annotated[str | None, typer.Option("--title")] = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """按 DOI 或标题查 Crossref。"""
    with _guard(as_json):
        if bool(doi) == bool(title):
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "--doi 与 --title 二选一")
        cfg = _config_of(ctx, library)
        http = HttpClient(cache_dir=None, contact_email=cfg.network.contact_email)
        try:
            api = CrossrefApi(http)
            if doi:
                work = api.by_doi(doi)
                sim = None
            else:
                assert title is not None
                m = api.search_title(title, threshold=cfg.ingest.crossref_title_threshold)
                work, sim = (m.work, m.similarity) if m else (None, None)
        finally:
            http.close()
        info = {
            "found": work is not None,
            "similarity": sim,
            "work": work.model_dump(mode="json") if work else None,
        }

        def render() -> str:
            if work is None:
                return "没有查到。"
            return "\n".join(
                [
                    f"标题：{work.title}",
                    f"作者：{'; '.join(a.display() for a in work.authors)}",
                    f"期刊：{work.journal or '（无）'}　年份：{work.year or '（无）'}",
                    f"卷/期/页：{work.volume or '-'} / {work.issue or '-'} / {work.pages or '-'}",
                    f"DOI：{work.doi or '（无）'}　类型：{work.work_type}",
                ]
                + ([f"相似度：{sim:.2f}"] if sim is not None else [])
            )

        _emit(info, as_json, render)


@debug_app.command("unpaywall")
def debug_unpaywall(
    ctx: typer.Context,
    doi: Annotated[str, typer.Argument(help="DOI")],
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """查开放获取（需要库配置里的联系邮箱）。"""
    with _guard(as_json):
        cfg = _config_of(ctx, library)
        http = HttpClient(cache_dir=None, contact_email=cfg.network.contact_email)
        try:
            res = UnpaywallApi(http, cfg.network.contact_email).lookup(doi)
        finally:
            http.close()
        info = {"found": res is not None, "result": res.model_dump(mode="json") if res else None}

        def render() -> str:
            if res is None:
                return "没有查到。"
            return f"开放获取：{'是' if res.is_oa else '否'}　PDF：{res.pdf_url or '（无）'}"

        _emit(info, as_json, render)


@debug_app.command("openapi")
def debug_openapi(
    out: Annotated[Path | None, typer.Option("--out", help="写到文件；缺省输出到标准输出")] = None,
) -> None:
    """导出 REST 的 OpenAPI 规格（JSON，键排序、缩进 2、LF；不需要库、不起服务）。"""
    with _guard(False):
        from papernest.interfaces.api.openapi import openapi_text

        data = openapi_text().encode("utf-8")
        if out is None:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            typer.echo(f"已写入 {out}", err=True)


def register(app: typer.Typer) -> None:
    app.add_typer(debug_app, name="debug")
