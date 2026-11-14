"""涉及适配器的 CLI：config 密钥管理、paper enrich、debug、usage（规格 04 第 9 节）。

入口层只做参数与输出；业务在 services 与 adapters。
"""

from __future__ import annotations

import sys
from datetime import datetime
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
from papernest.interfaces.cli.commands import (
    JsonOpt,
    LibraryOpt,
    _context,
    _emit,
    _guard,
)
from papernest.services import enrich as enrich_service
from papernest.services.jobs import ConsoleJob

config_app = typer.Typer(help="设置与密钥", no_args_is_help=True)
debug_app = typer.Typer(help="调试：单独试一个外部服务", no_args_is_help=True)


def _config_of(ctx: typer.Context, local: Path | None) -> LibraryConfig:
    """给了库就读库的配置，没给用默认值（debug 命令可不带库运行）。"""
    obj: dict[str, Any] = ctx.obj or {}
    root = local or obj.get("library")
    if root is None:
        import os

        root = os.environ.get("PAPERNEST_LIBRARY")
    return Library.open(Path(root)).config if root else LibraryConfig()


# ---- config ----


@config_app.command("set-key")
def config_set_key(as_json: JsonOpt = False) -> None:
    """设置 LLM 密钥：交互式隐藏输入，或从 stdin 读一行；不接受命令行参数。"""
    with _guard(as_json):
        if sys.stdin.isatty():
            value = typer.prompt("LLM API 密钥", hide_input=True)
        else:
            value = sys.stdin.readline()
        value = value.strip()
        if not value:
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "密钥不能为空")
        secrets.set_secret(secrets.LLM_KEY_NAME, value)
        _emit({"ok": True}, as_json, lambda: "密钥已保存到系统密钥库。")


@config_app.command("key-status")
def config_key_status(as_json: JsonOpt = False) -> None:
    """显示密钥来源（env | keyring | none），不输出密钥本身。"""
    with _guard(as_json):
        source = secrets.llm_key_source()
        _emit({"source": source}, as_json, lambda: f"LLM 密钥来源：{source}")


@config_app.command("delete-key")
def config_delete_key(as_json: JsonOpt = False) -> None:
    """从系统密钥库删除 LLM 密钥。"""
    with _guard(as_json):
        secrets.delete_secret(secrets.LLM_KEY_NAME)
        _emit({"ok": True}, as_json, lambda: "已删除系统密钥库中的 LLM 密钥。")


# ---- paper enrich ----


def paper_enrich(
    ctx: typer.Context,
    citekeys: Annotated[list[str] | None, typer.Argument(help="要补齐的 citekey")] = None,
    all_: Annotated[bool, typer.Option("--all", help="处理全库")] = False,
    find_doi: Annotated[
        bool, typer.Option("--find-doi", help="没有 DOI 的按标题查并补 DOI")
    ] = False,
    overwrite: Annotated[bool, typer.Option("--overwrite", help="覆盖已有的卷期页")] = False,
    apply: Annotated[bool, typer.Option("--apply", help="真正写入；缺省只输出预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """从 Crossref 补齐卷、期、页（先预览，--apply 才写）。"""
    with _guard(as_json):
        if bool(citekeys) == all_:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, "请给出 citekey，或使用 --all（二选一）"
            )
        with _context(ctx, library, "online") as sc, ConsoleJob(quiet=as_json) as job:
            plan = enrich_service.plan_enrich(
                sc, None if all_ else citekeys, find_doi=find_doi, overwrite=overwrite, job=job
            )
            result = enrich_service.apply_enrich(sc, plan) if apply and plan.changes else None

            def render() -> str:
                lines = [f"可补齐 {len(plan.changes)} 篇，跳过 {len(plan.skipped)} 篇"]
                for c in plan.changes:
                    items = "；".join(f"{k}: {a or '空'} → {b}" for k, (a, b) in c.fields.items())
                    lines.append(f"  {c.citekey}  {items}")
                for sk in plan.skipped:
                    lines.append(f"  [跳过] {sk.citekey}：{sk.reason} {sk.detail}".rstrip())
                if result is not None:
                    lines.append(f"已写入 {len(result.written)} 篇，失败 {len(result.failed)} 篇")
                    lines += [f"  [失败] {f.citekey}：{f.detail}" for f in result.failed]
                elif plan.changes:
                    lines.append("（预览；加 --apply 写入）")
                return "\n".join(lines)

            payload: dict[str, Any] = {"plan": plan.model_dump(mode="json")}
            if result is not None:
                payload["result"] = result.model_dump(mode="json")
            _emit(payload, as_json, render)


# ---- debug ----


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


# ---- usage ----


def usage(
    ctx: typer.Context,
    since: Annotated[str | None, typer.Option("--since", help="起始日期 YYYY-MM-DD")] = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """LLM 用量汇总。"""
    with _guard(as_json):
        since_dt: datetime | None = None
        if since:
            try:
                since_dt = datetime.strptime(since, "%Y-%m-%d")
            except ValueError as e:
                raise PaperNestError(
                    ErrorCode.INVALID_ARGUMENT, "--since 需要 YYYY-MM-DD 格式"
                ) from e
        with _context(ctx, library) as sc:
            rows = sc.state.usage_summary(since_dt)

        def render() -> str:
            if not rows:
                return "没有用量记录。"
            lines = ["档位\t模型\t次数\t输入 token\t输出 token"]
            lines += [
                f"{r.tier}\t{r.model}\t{r.calls}\t{r.prompt_tokens}\t{r.completion_tokens}"
                for r in rows
            ]
            return "\n".join(lines)

        _emit([r.model_dump(mode="json") for r in rows], as_json, render)


def register(app: typer.Typer) -> None:
    from papernest.interfaces.cli import commands

    app.add_typer(config_app, name="config")
    app.add_typer(debug_app, name="debug")
    commands.paper_app.command("enrich")(paper_enrich)
    app.command("usage")(usage)
