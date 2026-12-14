"""acquire add / list / dismiss / reset / run / assist / status / login / logout / extension。

`run` 缺省只预览，`--apply` 前台跑下载任务，有新文件且有密钥时接着前台跑入库。
业务在 `services.acquire`，这里只做参数与输出。
"""

from __future__ import annotations

import contextlib
import getpass
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import WantedItem
from papernest.interfaces.cli.commands._common import (
    JsonOpt,
    LibraryOpt,
    _context,
    _dump,
    _emit,
    _guard,
)
from papernest.interfaces.cli.commands.ingest import _finish, _job_json, _render_report
from papernest.services import acquire as svc
from papernest.services import acquire_assist as assist_svc
from papernest.services import acquire_extension as ext_svc
from papernest.services import acquire_wanted as wanted_svc
from papernest.services import autologin as login_svc
from papernest.services.ingest import IngestParams, IngestReport
from papernest.services.jobs import run_foreground

acquire_app = typer.Typer(help="待下载清单与下载", no_args_is_help=True)

extension_app = typer.Typer(
    help=(
        "浏览器扩展（Edge，开发者模式加载）：在 acquire assist 打开的页面上自动取 PDF。\n\n"
        "安装：1) `acquire extension path` 记下目录；2) Edge 打开 edge://extensions，打开"
        "“开发人员模式”，“加载解压缩的扩展”选该目录；3) `acquire extension pair` 生成令牌"
        "（只显示一次）；4) 在扩展的“选项”页粘贴令牌、确认端口。"
    ),
    no_args_is_help=True,
)
acquire_app.add_typer(extension_app, name="extension")

autologin_app = typer.Typer(
    help=(
        "自动登录学校账号：assist 期间由扩展代你走一遍出版商的机构登录。\n\n"
        "账号密码只存系统凭据库（只写不读），用 `credentials` 子命令交互输入，不接受命令行参数。"
    ),
    no_args_is_help=True,
)
acquire_app.add_typer(autologin_app, name="autologin")

IdsArg = Annotated[list[str] | None, typer.Argument(help="待下载条目编号（acquire list 里看）")]


def _item_line(w: WantedItem) -> str:
    where = " ".join(p for p in (w.journal or "", str(w.year or "")) if p)
    extra = f"  [{w.failure_reason}]" if w.failure_reason and w.status != "ingested" else ""
    cite = f"  → {w.citekey}" if w.citekey else ""
    return f"{w.id}  [{w.status}]  {w.doi or '-'}  {w.title or ''} | {where}{extra}{cite}"


def add_lines(res: svc.WantedAddResult) -> list[str]:
    lines = [f"已加入清单 {len(res.added)} 条"]
    lines += [f"  + {_item_line(w)}" for w in res.added]
    lines += [f"  跳过 {s.key}：{s.detail}" for s in res.skipped]
    lines += [f"  不合法的 DOI：{x}" for x in res.invalid]
    lines += [f"警告：{w}" for w in res.warnings]
    return lines


def plan_lines(plan: svc.AcquirePlan) -> list[str]:
    names = {"oa": "开放获取", "institutional": "机构订阅", "manual": "手动", "skip": "跳过"}
    lines = [f"共 {len(plan.items)} 篇"]
    for i in plan.items:
        lines.append(f"  [{names[i.route]}] {i.title or i.doi or i.wanted_id}（{i.reason}）")
    lines.append(
        f"机构请求：今日已用 {plan.institutional_today}/{plan.daily_limit}；"
        f"预计耗时约 {plan.estimated_minutes} 分钟"
    )
    lines += [f"警告：{w}" for w in plan.warnings]
    return lines


def result_lines(r: svc.AcquireResult) -> list[str]:
    lines = [
        f"下载成功 {r.downloaded}，失败 {r.failed}，留在清单 {r.remaining}，需手动 {r.manual}；"
        f"今日机构请求 {r.institutional_today}/{r.daily_limit}"
    ]
    label = {
        "downloaded": "已下载",
        "failed": "失败",
        "remaining": "留在清单",
        "manual": "手动",
        "skipped": "跳过",
    }
    for i in r.items:
        tail = i.inbox_path or i.link or ""
        why = f"（{i.outcome}{'：' + i.detail if i.detail else ''}）" if i.outcome else ""
        lines.append(
            f"  [{label[i.status]}] {i.title or i.doi or i.wanted_id}{why} {tail}".rstrip()
        )
    if r.paused is not None:
        lines.append(f"整批暂停（{r.paused.reason}）：{r.paused.hint}")
    lines += [f"提示：{n}" for n in r.notes]
    if r.ingest_hint:
        lines.append(r.ingest_hint)
    return lines


@acquire_app.command("add")
def acquire_add(
    ctx: typer.Context,
    run: Annotated[str | None, typer.Option("--run", help="查新记录编号")] = None,
    key: Annotated[list[str] | None, typer.Option("--key", help="候选 key（可多次）")] = None,
    doi: Annotated[
        list[str] | None, typer.Option("--doi", help="DOI（可多次，或空格分隔）")
    ] = None,
    field: Annotated[str | None, typer.Option("--field", help="贴 DOI 时记下所属领域")] = None,
    citekey: Annotated[
        str | None,
        typer.Option(
            "--citekey", help="为库内没有 PDF 的条目找 PDF（下好后自动挂回，不能与其他来源同用）"
        ),
    ] = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """把查新候选（--run + --key）、一批 DOI（--doi）或库内条目（--citekey）加进待下载清单。"""
    with _guard(as_json):
        if citekey:
            if doi or run or key:
                raise PaperNestError(
                    ErrorCode.INVALID_ARGUMENT, "--citekey 不能与 --run、--key、--doi 同用"
                )
            with _context(ctx, library) as sc:
                res = wanted_svc.wanted_for_paper(sc, citekey)
            _emit(res, as_json, lambda: "\n".join(add_lines(res)))
            return
        if bool(doi) == bool(run or key):
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                "请三选一：`--run R --key K …`、`--doi D …` 或 `--citekey CK`",
            )
        if doi:
            with _context(ctx, library, "online") as sc:
                res = svc.wanted_from_dois(sc, doi, field=field)
        else:
            if not run or not key:
                raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "--run 与 --key 要一起给")
            with _context(ctx, library) as sc:
                res = svc.wanted_from_hits(sc, run, key)
        _emit(res, as_json, lambda: "\n".join(add_lines(res)))


@acquire_app.command("list")
def acquire_list(
    ctx: typer.Context,
    status: Annotated[
        list[str] | None,
        typer.Option(
            "--status", help="wanted / downloading / downloaded / ingested / failed / dismissed"
        ),
    ] = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """列出待下载清单（先把已入库的回写成 ingested）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        rows = svc.list_wanted(sc, status or None)  # type: ignore[arg-type]  # State 校验取值
        _emit(
            [r.model_dump(mode="json") for r in rows],
            as_json,
            lambda: "\n".join(_item_line(r) for r in rows) or "待下载清单是空的。",
        )


@acquire_app.command("dismiss")
def acquire_dismiss(
    ctx: typer.Context,
    ids: IdsArg = None,
    run: Annotated[str | None, typer.Option("--run", help="查新记录编号")] = None,
    key: Annotated[list[str] | None, typer.Option("--key", help="候选 key（可多次）")] = None,
    reason: Annotated[str, typer.Option("--reason", help="原因")] = "",
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """标"不要"：给清单编号，或用 --run + --key 直接对查新候选标记。"""
    with _guard(as_json), _context(ctx, library) as sc:
        if bool(ids) == bool(run or key):
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, "请二选一：清单编号，或 `--run R --key K …`"
            )
        if ids:
            rows = svc.dismiss(sc, ids, reason)
        else:
            if not run or not key:
                raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "--run 与 --key 要一起给")
            rows = svc.dismiss_hits(sc, run, key, reason)
        _emit(
            [r.model_dump(mode="json") for r in rows],
            as_json,
            lambda: "\n".join(
                [f"已标为不要 {len(rows)} 条", *(f"  {_item_line(r)}" for r in rows)]
            ),
        )


@acquire_app.command("reset")
def acquire_reset(
    ctx: typer.Context, ids: IdsArg = None, library: LibraryOpt = None, as_json: JsonOpt = False
) -> None:
    """把失败或不要的条目放回待下载。"""
    with _guard(as_json), _context(ctx, library) as sc:
        rows = svc.reset(sc, ids or [])
        _emit(
            [r.model_dump(mode="json") for r in rows],
            as_json,
            lambda: "\n".join(
                [f"已放回待下载 {len(rows)} 条", *(f"  {_item_line(r)}" for r in rows)]
            ),
        )


def _ingest_after(
    sc: Any, rec_result: svc.AcquireResult | assist_svc.AssistResult, as_json: bool
) -> Any:
    params = IngestParams(sources=[Path(p) for p in rec_result.ingest_sources])
    return run_foreground(sc, "ingest", params.model_dump(mode="json"), console=not as_json)


@acquire_app.command("run")
def acquire_run(
    ctx: typer.Context,
    ids: IdsArg = None,
    route: Annotated[
        list[str] | None, typer.Option("--route", help="只用这些路线：oa / institutional（可多次）")
    ] = None,
    no_ingest: Annotated[bool, typer.Option("--no-ingest", help="下完不自动入库")] = False,
    apply: Annotated[bool, typer.Option("--apply", help="真正下载；缺省只输出预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """下载待下载清单（缺省只预览，`--apply` 前台执行）。"""
    with _guard(as_json), _context(ctx, library, "online") as sc:
        routes = route or ["oa", "institutional"]
        bad = [r for r in routes if r not in ("oa", "institutional")]
        if bad:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, "--route 只能是 oa 或 institutional", {"route": bad}
            )
        params = svc.AcquireParams(
            wanted_ids=ids or [],
            routes=routes,  # type: ignore[arg-type]
            ingest_after=not no_ingest,
        )
        if not apply:
            plan = svc.plan_acquire(sc, params)
            _emit(
                plan,
                as_json,
                lambda: "\n".join([*plan_lines(plan), "（预览；加 --apply 开始下载）"]),
            )
            return
        rec = run_foreground(sc, "acquire", params.model_dump(mode="json"), console=not as_json)
        if rec.status != "succeeded" or not rec.result:
            _finish(rec, as_json, "")
            return
        result = svc.AcquireResult.model_validate(rec.result)
        _finish_with_ingest(sc, rec, result, result_lines(result), as_json)


def _finish_with_ingest(
    sc: Any,
    rec: Any,
    result: svc.AcquireResult | assist_svc.AssistResult,
    lines: list[str],
    as_json: bool,
) -> None:
    """输出任务结果；有新文件且有密钥时接着前台跑入库（acquire run 与 acquire assist 共用）。"""
    text = "\n".join(lines)
    ing = _ingest_after(sc, result, as_json) if result.ingest_ready else None
    if as_json:
        doc = _job_json(rec)
        doc["ingest"] = _job_json(ing) if ing is not None else None
        typer.echo(_dump(doc))
    else:
        typer.echo(text)
        if ing is not None and ing.result:
            typer.echo(_render_report(IngestReport.model_validate(ing.result)))
    if ing is not None and ing.status != "succeeded":
        if not as_json:
            msg = (ing.error or {}).get("message", "入库任务未完成")
            typer.echo(f"错误：{msg}", err=True)
        raise typer.Exit(1)


_EXT_PLAN_TEXT = {
    "ready": "已配对，将在任务期间接收扩展交来的 PDF",
    "unpaired": "未配对（运行 `acquire extension pair`）",
    "disabled": "已关闭（--no-extension）",
}


_AUTOLOGIN_PLAN_TEXT = {
    "ready": "已就绪，需要登录时由扩展代走机构登录",
    "off": "未启用",
    "incomplete": "未配置完整（见警告）",
}


def assist_plan_lines(plan: assist_svc.AssistPlan) -> list[str]:
    lines = [f"共 {len(plan.items)} 篇；监视目录：{plan.watch_dir}"]
    lines += [f"  {i.title or i.doi}  {i.landing_url}" for i in plan.items]
    lines += [f"  跳过 {x}" for x in plan.skipped]
    lines += [f"警告：{w}" for w in plan.warnings]
    lines.append(f"扩展：{_EXT_PLAN_TEXT[plan.extension]}")
    lines.append(f"自动登录：{_AUTOLOGIN_PLAN_TEXT[plan.autologin]}")
    return lines


def assist_result_lines(r: assist_svc.AssistResult) -> list[str]:
    lines = [f"接住 {r.caught} 篇，没接住 {r.left} 篇；监视目录：{r.watch_dir}"]
    for i in r.items:
        if i.status == "caught":
            src = i.file or "浏览器扩展"
            lines.append(f"  [已接住] {i.wanted_id}  {src}（{i.via or '-'}）→ {i.inbox_path}")
        else:
            lines.append(f"  [没接住] {i.wanted_id}")
    if r.unmatched_files:
        lines.append("下载目录里对不上清单的 PDF（原样未动）：")
        lines += [f"  {f}" for f in r.unmatched_files]
    lines += [f"警告：{w}" for w in r.warnings]
    if r.paused is not None:
        lines.append(f"扩展已暂停（{r.paused.reason}）：{r.paused.hint}")
    if r.autologin != "unused":
        lines.append(f"自动登录：{_AUTOLOGIN_RESULT_TEXT[r.autologin]}")
    if r.ingest_hint:
        lines.append(r.ingest_hint)
    return lines


_AUTOLOGIN_RESULT_TEXT = {
    "unused": "未使用",
    "ok": "成功",
    "failed": "失败",
    "second_factor": "需要验证码或二次验证，等你在页面上完成",
    "timeout": "超时或缺少授权",
}


@acquire_app.command("assist")
def acquire_assist(
    ctx: typer.Context,
    ids: IdsArg = None,
    watch_dir: Annotated[
        str | None,
        typer.Option(
            "--watch-dir", help="监视的下载目录；缺省读配置 watch_dir，再缺省 ~/Downloads"
        ),
    ] = None,
    tabs: Annotated[int, typer.Option("--tabs", help="同时打开的落地页数（1-10）")] = 3,
    timeout: Annotated[int, typer.Option("--timeout", help="最长等待分钟数（1-240）")] = 30,
    no_ingest: Annotated[bool, typer.Option("--no-ingest", help="接住后不自动入库")] = False,
    no_extension: Annotated[
        bool, typer.Option("--no-extension", help="不启动扩展接收端，只监视下载目录")
    ] = False,
    no_autologin: Annotated[
        bool, typer.Option("--no-autologin", help="本次不让扩展自动登录学校账号")
    ] = False,
    apply: Annotated[bool, typer.Option("--apply", help="开始协助；缺省只输出预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """在你自己的浏览器里下载，软件按 DOI 接住（缺省只预览；`--apply` 前台运行，Ctrl-C 结束）。"""
    with _guard(as_json), _context(ctx, library, "online") as sc:
        try:
            params = assist_svc.AssistParams(
                wanted_ids=ids or [],
                watch_dir=watch_dir,
                tabs=tabs,
                timeout_minutes=timeout,
                ingest_after=not no_ingest,
                extension=not no_extension,
                autologin=not no_autologin,
            )
        except ValueError as e:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, "--tabs 须在 1-10，--timeout 须在 1-240"
            ) from e
        if not apply:
            plan = assist_svc.plan_assist(sc, params)
            _emit(
                plan,
                as_json,
                lambda: "\n".join([*assist_plan_lines(plan), "（预览；加 --apply 开始）"]),
            )
            return
        rec = run_foreground(
            sc, "acquire_assist", params.model_dump(mode="json"), console=not as_json
        )
        if rec.status != "succeeded" or not rec.result:
            _finish(rec, as_json, "")
            return
        result = assist_svc.AssistResult.model_validate(rec.result)
        _finish_with_ingest(sc, rec, result, assist_result_lines(result), as_json)


def _autologin_line(s: login_svc.AutologinSummary | None) -> str:
    if s is None or s.state == "unconfigured":
        return "未配置"
    if s.state == "last_failed":
        return f"上次失败（{s.last_at or '-'}）"
    return "已就绪"


@acquire_app.command("status")
def acquire_status(
    ctx: typer.Context, library: LibraryOpt = None, as_json: JsonOpt = False
) -> None:
    """机构下载是否可用、今日已用额度、清单各状态数量。"""
    with _guard(as_json), _context(ctx, library, "online") as sc:
        st = svc.acquire_status(sc)

        def text() -> str:
            lines = [
                f"机构下载：{'已开启' if st.institutional_enabled else '未开启'}；"
                f"浏览器会话：{'可用' if st.browser_available else '不可用'}",
                f"playwright：{'已安装' if st.playwright_installed else '未安装'}；"
                f"Edge：{st.edge_path or '未找到'}",
                f"今日机构请求 {st.today_institutional}/{st.daily_limit}；"
                f"开放获取下载 {st.today_oa}",
                f"watch_dir：{st.watch_dir}（{'存在' if st.watch_dir_exists else '不存在'}）",
                f"最近一次机构请求：{st.last_institutional_at or '无'}",
                f"扩展：{'已配对' if st.extension_paired else '未配对'}"
                f"（端口 {st.extension_port}）",
                f"自动登录：{_autologin_line(st.autologin)}",
                "清单："
                + ("、".join(f"{k} {v}" for k, v in sorted(st.wanted_counts.items())) or "空"),
            ]
            return "\n".join([*lines, *(f"提示：{h}" for h in st.hints)])

        _emit(st, as_json, text)


@extension_app.command("pair")
def extension_pair(
    ctx: typer.Context,
    reset: Annotated[bool, typer.Option("--reset", help="换新令牌（旧令牌立即作废）")] = False,
    apply: Annotated[bool, typer.Option("--apply", help="与 --reset 合用：真正换新令牌")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """生成配对令牌并显示一次（令牌只在你的终端出现，不进库、不进日志）。

    已配对时只显示"已配对"；`--reset` 预览，`--reset --apply` 换新令牌。
    """
    with _guard(as_json), _context(ctx, library) as sc:
        plan = ext_svc.plan_pair(sc, reset=reset)
        if plan.action == "keep" or (plan.action == "reset" and not apply):
            tail = "" if plan.action == "keep" else "（预览；加 --apply 执行）"
            _emit(plan, as_json, lambda: f"{plan.message}；端口 {plan.port}{tail}")
            return
        token = ext_svc.apply_pair(sc, reset=reset)
        port = plan.port
        if as_json:
            typer.echo(_dump({"paired": True, "port": port}))
            typer.echo(f"token: {token}", err=True)  # 令牌只给终端，不进 stdout 的 JSON
        else:
            typer.echo(f"配对令牌（只显示这一次，请粘贴到扩展的选项页）：{token}")
            typer.echo(f"端口：{port}")


@extension_app.command("status")
def extension_status(
    ctx: typer.Context, library: LibraryOpt = None, as_json: JsonOpt = False
) -> None:
    """是否已配对、端口、扩展目录。"""
    with _guard(as_json), _context(ctx, library) as sc:
        st = ext_svc.extension_status(sc)
        _emit(
            st,
            as_json,
            lambda: "\n".join(
                [
                    f"扩展：{'已配对' if st.paired else '未配对'}",
                    f"端口：{st.port}",
                    f"扩展目录：{st.path or '未找到'}",
                ]
            ),
        )


@extension_app.command("path")
def extension_path(as_json: JsonOpt = False) -> None:
    """打印扩展目录（Edge 的“加载解压缩的扩展”选它）。"""
    with _guard(as_json):
        d = ext_svc.extension_dir()
        if d is None:
            raise PaperNestError(ErrorCode.NOT_FOUND, "找不到扩展目录（安装包里没有 extension/）")
        if as_json:
            typer.echo(_dump({"path": str(d)}))
        else:
            typer.echo(str(d))


def _autologin_status_lines(st: login_svc.AutologinStatus) -> list[str]:
    lines = [
        f"自动登录：{'已启用' if st.enabled else '未启用'}；{'已就绪' if st.ready else '未就绪'}",
        f"认证主机：{st.auth_host or '未设置'}",
        f"IdP entityID：{st.idp_entity_id or '未设置'}",
        f"学校账号：{'已设置' if st.username_set else '未设置'}；"
        f"学校密码：{'已设置' if st.password_set else '未设置'}",
    ]
    if st.missing:
        lines.append(f"还缺：{'、'.join(st.missing)}")
    if st.last is not None:
        lines.append(
            f"上次自动登录：{st.last.at} {st.last.outcome}"
            f"（{st.last.publisher or '-'}，{st.last.auth_host}）"
        )
    return lines


@autologin_app.command("status")
def autologin_status_cmd(as_json: JsonOpt = False) -> None:
    """自动登录的配置、账号密码是否已设置（只显示"已设置/未设置"）、上次结果。"""
    with _guard(as_json):
        st = login_svc.autologin_status()
        _emit(st, as_json, lambda: "\n".join(_autologin_status_lines(st)))


@autologin_app.command("set")
def autologin_set(
    auth_host: Annotated[
        str | None,
        typer.Option("--auth-host", help="学校统一认证页主机名，如 authserver.example.edu.cn"),
    ] = None,
    idp: Annotated[str | None, typer.Option("--idp", help="学校 IdP 的 entityID")] = None,
    enable: Annotated[
        bool | None, typer.Option("--enable/--disable", help="总开关；缺省不改")
    ] = None,
    username_selector: Annotated[
        str | None, typer.Option("--username-selector", help="账号框选择器；空串 = 自动找")
    ] = None,
    password_selector: Annotated[
        str | None, typer.Option("--password-selector", help="密码框选择器；空串 = 自动找")
    ] = None,
    submit_mode: Annotated[
        str | None, typer.Option("--submit-mode", help="auto / form / click")
    ] = None,
    submit_selector: Annotated[
        str | None, typer.Option("--submit-selector", help="登录按钮选择器；click 模式必填")
    ] = None,
    submit_text: Annotated[
        list[str] | None,
        typer.Option("--submit-text", help="auto 模式认按钮的文字（可多次，整体替换）"),
    ] = None,
    error_marker: Annotated[
        list[str] | None,
        typer.Option("--error-marker", help="密码错误提示的文字片段（可多次，整体替换）"),
    ] = None,
    second_factor_marker: Annotated[
        list[str] | None,
        typer.Option("--second-factor-marker", help="二次验证文字（可多次，整体替换）"),
    ] = None,
    login_wait: Annotated[
        int | None, typer.Option("--login-wait", help="从导去登录入口到回到出版商页面的最长秒数")
    ] = None,
    form_wait: Annotated[
        int | None, typer.Option("--form-wait", help="等认证页登录框渲染出来的最长秒数")
    ] = None,
    submit_settle: Annotated[
        int | None, typer.Option("--submit-settle", help="提交后不跳转时，过多少秒再检查页面")
    ] = None,
    apply: Annotated[bool, typer.Option("--apply", help="真正保存；缺省只预览")] = False,
    as_json: JsonOpt = False,
) -> None:
    """改自动登录的非秘密配置（缺省只预览，`--apply` 保存到用户级配置）。"""
    with _guard(as_json):
        try:
            patch = login_svc.AutologinConfigPatch(
                enabled=enable,
                auth_host=auth_host,
                idp_entity_id=idp,
                username_selector=username_selector,
                password_selector=password_selector,
                submit_mode=submit_mode,  # type: ignore[arg-type]  # 模型校验取值
                submit_selector=submit_selector,
                submit_texts=submit_text,
                error_markers=error_marker,
                second_factor_markers=second_factor_marker,
                login_wait_seconds=login_wait,
                form_wait_seconds=form_wait,
                submit_settle_seconds=submit_settle,
            )
        except ValueError as e:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, "--submit-mode 须是 auto/form/click"
            ) from e
        plan = login_svc.plan_autologin_config(patch)
        if not apply:
            _emit(
                plan,
                as_json,
                lambda: "\n".join(
                    [
                        f"将改：{'、'.join(plan.changed) or '无变化'}",
                        *(f"警告：{w}" for w in plan.warnings),
                        "（预览；加 --apply 保存）",
                    ]
                ),
            )
            return
        st = login_svc.apply_autologin_config(patch)
        _emit(
            st,
            as_json,
            lambda: "\n".join(
                [f"已保存：{'、'.join(plan.changed) or '无变化'}", *_autologin_status_lines(st)]
            ),
        )


def _read_username() -> str:
    return input("学校账号：")


def _read_password() -> str:
    return getpass.getpass("学校密码（输入不回显）：")


@autologin_app.command(
    "credentials", context_settings={"allow_extra_args": True, "ignore_unknown_options": True}
)
def autologin_credentials(
    ctx: typer.Context,
    delete: Annotated[bool, typer.Option("--delete", help="删除已保存的账号密码")] = False,
    yes: Annotated[bool, typer.Option("--yes", help="与 --delete 合用：不再确认")] = False,
    as_json: JsonOpt = False,
) -> None:
    """交互输入学校账号密码并存入系统凭据库（只写不读，不接受命令行参数）。"""
    with _guard(as_json):
        if ctx.args:
            # 不回显多出来的参数：它很可能就是被误写在命令行上的密码
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                "credentials 不接受命令行参数；请直接运行本命令，按提示输入账号与密码",
            )
        if delete:
            if not yes and not typer.confirm("确定删除系统凭据库里的学校账号密码？"):
                raise typer.Exit(1)
            login_svc.delete_institution_credentials()
            _emit({"deleted": True}, as_json, lambda: "已删除学校账号密码。")
            return
        username = _read_username()
        password = _read_password()
        login_svc.set_institution_credentials(username, password)
        _emit({"saved": True}, as_json, lambda: "已保存到系统凭据库（之后只显示“已设置”）。")


def _stdin_is_tty() -> bool:
    return sys.stdin is not None and sys.stdin.isatty()


@acquire_app.command("login")
def acquire_login(
    ctx: typer.Context,
    url: Annotated[
        str | None, typer.Option("--url", help="登录入口页；缺省用配置 login_url")
    ] = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """打开 Edge 窗口，由你自己登录学校统一认证（实验性，对 Cloudflare 站点无效）。"""
    with _guard(as_json), _context(ctx, library, "online") as sc:
        svc.open_login(sc, url)
        if as_json:
            typer.echo(_dump({"opened": True, "waited": False}))
            return
        typer.echo(
            "已打开 Edge 窗口，请在窗口里自己登录学校统一认证；完成后回到这里按回车（关闭窗口也可）"
        )
        if not _stdin_is_tty():
            typer.echo("（当前不是交互终端，不等待；窗口会随本进程结束而关闭）")
            return
        with contextlib.suppress(EOFError):
            input()
        # 退出上下文时 ServiceContext.close() 会关闭浏览器


@acquire_app.command("logout")
def acquire_logout(
    ctx: typer.Context,
    apply: Annotated[bool, typer.Option("--apply", help="真正清除；缺省只预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """清除浏览器登录会话（直接删除，不进回收区）（实验性，对 Cloudflare 站点无效）。"""
    with _guard(as_json), _context(ctx, library, "online") as sc:
        plan = svc.plan_logout(sc)
        if not apply:
            _emit(
                plan,
                as_json,
                lambda: "\n".join(
                    [
                        f"{plan.message}：{plan.path}（{plan.files} 个文件）",
                        "（预览；加 --apply 执行）",
                    ]
                ),
            )
            return
        res = svc.apply_logout(sc)
        _emit(res, as_json, lambda: res.message)


def register(app: typer.Typer) -> None:
    app.add_typer(acquire_app, name="acquire")
