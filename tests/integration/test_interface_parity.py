"""三入口对照：规格 06 第 2 节表格里的每个服务，CLI、REST、MCP 都要有入口。

阶段 7 新增服务时，往 PARITY 里加一行；反向断言会在忘了补表时失败。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import typer.main
from mcp.client import Client

from papernest.interfaces.api.app import create_app
from papernest.interfaces.cli.main import app as cli_app
from papernest.interfaces.mcp.server import build_server
from papernest.services.context import ServiceContext
from papernest.services.jobs import JobRunner

Route = tuple[str, str]

# 每行：(服务, CLI 命令路径 | None, REST 路由列表, MCP 工具名列表)
# 阶段 7 的服务出来后在此追加行；路径参数名按 OpenAPI 实际写法。
PARITY: list[tuple[str, tuple[str, ...] | None, list[Route], list[str]]] = [
    ("library.info", ("library", "info"), [("GET", "/api/v1/library")], ["library_info"]),
    ("Library.create", ("library", "init"), [("POST", "/api/v1/library/init")], ["library_init"]),
    ("library.init_plan", None, [("POST", "/api/v1/library/init/plan")], []),
    ("library.open", None, [("POST", "/api/v1/library/open")], []),
    # 阶段 9（规格 09 第 4 节）：前端补口；CLI 的 `config show` 已含最近使用列表，MCP 不提供
    ("library.recent", ("config", "show"), [("GET", "/api/v1/library/recent")], []),
    ("overview", None, [("GET", "/api/v1/overview")], []),
    ("paper.facets", None, [("GET", "/api/v1/papers/facets")], []),
    ("paper.open", ("paper", "open"), [("POST", "/api/v1/papers/{ck}/open")], []),
    ("paper.list", ("paper", "list"), [("GET", "/api/v1/papers")], ["paper_list"]),
    ("paper.show", ("paper", "show"), [("GET", "/api/v1/papers/{ck}")], ["paper_show"]),
    ("paper.file", ("paper", "open"), [("GET", "/api/v1/papers/{ck}/files/{name}")], []),
    # 快照只给界面新标签页用；CLI 用 paper open 打开主文件
    ("paper.snapshot", None, [("GET", "/api/v1/papers/{ck}/snapshot")], []),
    ("paper.search", ("paper", "search"), [("GET", "/api/v1/search")], ["paper_search"]),
    (
        "enrich",
        ("paper", "enrich"),
        [("POST", "/api/v1/papers/enrich/plan"), ("POST", "/api/v1/papers/enrich/apply")],
        ["paper_enrich"],
    ),
    (
        "export",
        ("export", "bib"),
        [("POST", "/api/v1/exports/{kind}"), ("GET", "/api/v1/exports/{path}")],
        ["export"],
    ),
    ("export.ris", ("export", "ris"), [], []),
    ("export.folder", ("export", "folder"), [], []),
    ("export.readable", ("export", "readable"), [], []),
    ("export.index", ("export", "index"), [], []),
    ("export.keywords", ("export", "keywords"), [], []),
    ("export.xlsx", ("export", "xlsx"), [], []),
    ("index.rebuild", ("index", "rebuild"), [("POST", "/api/v1/index/rebuild")], ["index_rebuild"]),
    ("doctor.check", ("doctor",), [("GET", "/api/v1/doctor")], ["doctor"]),
    (
        "ingest",
        ("ingest", "run"),
        [("POST", "/api/v1/ingest/plan"), ("POST", "/api/v1/ingest")],
        ["ingest"],
    ),
    (
        "ingest.url",
        ("ingest", "url"),
        [("POST", "/api/v1/ingest/urls/plan"), ("POST", "/api/v1/ingest/urls/apply")],
        ["ingest_urls_plan", "ingest_urls_apply"],
    ),
    (
        "ingest.meta",
        ("ingest", "meta"),
        [("POST", "/api/v1/ingest/meta/plan"), ("POST", "/api/v1/ingest/meta/apply")],
        ["ingest_meta_plan", "ingest_meta_apply"],
    ),
    (
        "paper.attach",
        ("paper", "attach"),
        [
            ("POST", "/api/v1/papers/{ck}/attach/plan"),
            ("POST", "/api/v1/papers/{ck}/attach/apply"),
        ],
        ["paper_attach_plan", "paper_attach_apply"],
    ),
    (
        "paper.clear_basis",
        ("paper", "edit"),
        [("POST", "/api/v1/papers/{ck}/clear-basis")],
        ["paper_clear_basis"],
    ),
    (
        "acquire.add_paper",
        ("acquire", "add"),
        [("POST", "/api/v1/papers/{ck}/wanted")],
        [],
    ),
    (
        "discover.export_refs",
        ("discover", "export"),
        [("POST", "/api/v1/discovery/runs/{run_id}/export-refs")],
        ["discover_export_refs"],
    ),
    ("inbox.add", ("inbox", "add"), [("POST", "/api/v1/inbox")], ["inbox_add"]),
    ("inbox.list", ("inbox", "list"), [("GET", "/api/v1/inbox")], ["inbox_list"]),
    (
        "review.read",
        ("review", "list"),
        [("GET", "/api/v1/reviews"), ("GET", "/api/v1/reviews/{item_id}")],
        ["review_list", "review_show"],
    ),
    ("review.show", ("review", "show"), [], []),
    (
        "review.resolve",
        ("review", "resolve"),
        [("POST", "/api/v1/reviews/{item_id}/resolve")],
        ["review_resolve"],
    ),
    ("job.list", ("job", "list"), [("GET", "/api/v1/jobs")], ["job_list"]),
    ("job.show", ("job", "show"), [("GET", "/api/v1/jobs/{job_id}")], ["job_show"]),
    ("job.cancel", ("job", "cancel"), [("POST", "/api/v1/jobs/{job_id}/cancel")], ["job_cancel"]),
    ("job.resume", ("job", "resume"), [("POST", "/api/v1/jobs/{job_id}/resume")], ["job_resume"]),
    ("job.logs", ("job", "show"), [("GET", "/api/v1/jobs/{job_id}/logs")], []),  # MCP 走 job_show
    ("job.events", None, [("GET", "/api/v1/jobs/{job_id}/events")], ["job_wait"]),  # CLI 是前台进度
    (
        "key",
        ("config", "key-status"),
        [
            ("GET", "/api/v1/config/key"),
            ("PUT", "/api/v1/config/key"),
            ("DELETE", "/api/v1/config/key"),
        ],
        [],
    ),
    ("key.set", ("config", "set-key"), [], []),
    ("key.delete", ("config", "delete-key"), [], []),
    (
        "config.library",
        ("config", "library-show"),
        [("GET", "/api/v1/config/library"), ("PATCH", "/api/v1/config/library")],
        ["config_library_show"],
    ),
    ("config.library.set", ("config", "library-set"), [], []),
    (
        "profile",
        ("config", "profile"),
        [("GET", "/api/v1/config/profile"), ("PUT", "/api/v1/config/profile")],
        ["profile_show"],
    ),
    (
        "vocab.show",
        ("vocab", "show"),
        [("GET", "/api/v1/vocab/{name}"), ("PUT", "/api/v1/vocab/{name}")],
        ["vocab_show"],
    ),
    ("vocab.set", ("vocab", "set"), [], []),
    ("usage", ("usage",), [("GET", "/api/v1/usage")], ["usage"]),
    (
        "maintenance.delete",
        ("paper", "delete"),
        [("POST", "/api/v1/maintenance/delete/plan"), ("POST", "/api/v1/maintenance/delete/apply")],
        ["paper_delete"],
    ),
    (
        "maintenance.rename",
        ("paper", "rename"),
        [("POST", "/api/v1/maintenance/rename/plan"), ("POST", "/api/v1/maintenance/rename/apply")],
        ["paper_rename"],
    ),
    (
        "maintenance.merge",
        ("paper", "merge"),
        [("POST", "/api/v1/maintenance/merge/plan"), ("POST", "/api/v1/maintenance/merge/apply")],
        ["paper_merge"],
    ),
    (
        "maintenance.rename_journal_abbr",
        ("vocab", "rename-journal-abbr"),
        [
            ("POST", "/api/v1/maintenance/rename-journal-abbr/plan"),
            ("POST", "/api/v1/maintenance/rename-journal-abbr/apply"),
        ],
        [],
    ),
    (
        "maintenance.normalize_characterization",
        ("vocab", "normalize-characterization"),
        [
            ("POST", "/api/v1/maintenance/normalize-characterization/plan"),
            ("POST", "/api/v1/maintenance/normalize-characterization/apply"),
        ],
        [],
    ),
    (
        "maintenance.clear_inbox",
        ("inbox", "clear"),
        [
            ("POST", "/api/v1/maintenance/clear-inbox/plan"),
            ("POST", "/api/v1/maintenance/clear-inbox/apply"),
        ],
        [],
    ),
    ("trash.list", ("trash", "list"), [("GET", "/api/v1/maintenance/trash")], ["trash_list"]),
    (
        "trash.restore",
        ("trash", "restore"),
        [
            ("POST", "/api/v1/maintenance/restore/plan"),
            ("POST", "/api/v1/maintenance/restore/apply"),
        ],
        [],
    ),
    ("cite", ("cite",), [("POST", "/api/v1/cite")], ["cite"]),
    ("topic.digest", ("topic", "digest"), [("POST", "/api/v1/topics/digest")], ["topic_digest"]),
    (
        "topic.draft",
        ("topic", "draft"),
        [("POST", "/api/v1/topics/{name}/draft")],
        ["topic_draft"],
    ),
    ("topic.list", ("topic", "list"), [("GET", "/api/v1/topics")], ["topic_list"]),
    ("topic.show", ("topic", "show"), [("GET", "/api/v1/topics/{name}")], ["topic_show"]),
    ("topic.check", ("topic", "check"), [("POST", "/api/v1/topics/check")], ["topic_check"]),
    ("topic.save", ("topic", "save"), [("PUT", "/api/v1/topics/{name}")], ["topic_save"]),
    ("topic.docx", ("topic", "docx"), [("POST", "/api/v1/topics/{name}/docx")], ["topic_docx"]),
    (
        "regenerate",
        ("paper", "regenerate"),
        [("POST", "/api/v1/regenerate/plan"), ("POST", "/api/v1/regenerate")],
        ["paper_regenerate"],
    ),
    (
        "performance.extract",
        ("perf", "extract"),
        [("POST", "/api/v1/performance/plan"), ("POST", "/api/v1/performance")],
        ["perf_extract"],
    ),
    ("performance.query", ("perf", "query"), [("GET", "/api/v1/performance")], ["perf_query"]),
    # 阶段 8（规格 08 第 9 节）：三入口齐全；login/logout 无 MCP（机构下载要用户在场）
    (
        "discover.fields",
        ("discover", "fields"),
        [("GET", "/api/v1/discovery/fields")],
        ["discover_fields"],
    ),
    # discovery.yaml 的读写复用上面的 vocab.show 行（GET/PUT /vocab/{name}，name=discovery）
    ("discover.plan", ("discover", "run"), [("POST", "/api/v1/discovery/plan")], ["discover"]),
    ("discover.run", ("discover", "run"), [("POST", "/api/v1/discovery/runs")], ["discover"]),
    (
        "discover.runs",
        ("discover", "runs"),
        [("GET", "/api/v1/discovery/runs"), ("GET", "/api/v1/discovery/runs/{run_id}")],
        ["discover_runs"],
    ),
    (
        "discover.show",
        ("discover", "show"),
        [("GET", "/api/v1/discovery/runs/{run_id}/hits")],
        ["discover_show"],
    ),
    (
        "discover.export",
        ("discover", "export"),
        [("POST", "/api/v1/discovery/runs/{run_id}/export")],
        ["discover_export"],
    ),
    (
        "discover.watermark",
        ("discover", "watermark"),
        [
            ("GET", "/api/v1/discovery/watermarks"),
            ("PUT", "/api/v1/discovery/watermarks/{field}"),
        ],
        ["discover_watermarks"],
    ),
    ("acquire.add", ("acquire", "add"), [("POST", "/api/v1/wanted")], ["wanted_add"]),
    ("acquire.list", ("acquire", "list"), [("GET", "/api/v1/wanted")], ["wanted_list"]),
    (
        "acquire.dismiss",
        ("acquire", "dismiss"),
        [("POST", "/api/v1/wanted/dismiss")],
        ["wanted_dismiss"],
    ),
    ("acquire.reset", ("acquire", "reset"), [("POST", "/api/v1/wanted/reset")], ["wanted_reset"]),
    ("acquire.plan", ("acquire", "run"), [("POST", "/api/v1/acquire/plan")], ["acquire"]),
    ("acquire.run", ("acquire", "run"), [("POST", "/api/v1/acquire")], ["acquire"]),
    (
        "acquire.assist.plan",
        ("acquire", "assist"),
        [("POST", "/api/v1/acquire/assist/plan")],
        [],
    ),
    (
        "acquire.assist",
        ("acquire", "assist"),
        [("POST", "/api/v1/acquire/assist")],
        [],
    ),
    (
        "acquire.status",
        ("acquire", "status"),
        [("GET", "/api/v1/acquire/status")],
        ["acquire_status"],
    ),
    ("acquire.login", ("acquire", "login"), [("POST", "/api/v1/acquire/login")], []),
    ("acquire.logout", ("acquire", "logout"), [("DELETE", "/api/v1/acquire/session")], []),
    # 扩展配对令牌只给用户本人看一次：CLI 在终端显示；阶段 9 起界面经 REST 的 pair/apply 在对话框
    # 里显示（规格 09 第 7 节，唯一含令牌的响应）。MCP 仍没有配对工具，agent 不经手凭据。
    (
        "acquire.extension.pair",
        ("acquire", "extension", "pair"),
        [
            ("POST", "/api/v1/acquire/extension/pair/plan"),
            ("POST", "/api/v1/acquire/extension/pair/apply"),
        ],
        [],
    ),
    ("acquire.extension.reveal", None, [("POST", "/api/v1/acquire/extension/reveal")], []),
    ("acquire.extension.status", ("acquire", "extension", "status"), [], []),
    ("acquire.extension.path", ("acquire", "extension", "path"), [], []),
    # 阶段 10d（规格 08c 第 6 节）：自动登录。账号密码只经 CLI 交互输入，REST 与 MCP 都没有凭据入口
    (
        "autologin.status",
        ("acquire", "autologin", "status"),
        [("GET", "/api/v1/acquire/autologin")],
        [],
    ),
    (
        "autologin.config",
        ("acquire", "autologin", "set"),
        [("POST", "/api/v1/acquire/autologin/plan"), ("POST", "/api/v1/acquire/autologin")],
        [],
    ),
    ("autologin.credentials", ("acquire", "autologin", "credentials"), [], []),
    # 阶段 10（规格 10 第 10 节）：Word 引用；表移到光标处无 MCP（光标是用户在 Word 里的操作）
    (
        "word.status",
        ("word", "status"),
        [("GET", "/api/v1/word/status"), ("GET", "/api/v1/word/document")],
        ["word_status"],
    ),
    ("word.styles", ("word", "styles"), [("GET", "/api/v1/word/styles")], ["word_styles"]),
    ("word.insert", ("word", "insert"), [("POST", "/api/v1/word/insert")], ["word_insert"]),
    ("word.refresh", ("word", "refresh"), [("POST", "/api/v1/word/refresh")], ["word_refresh"]),
    ("word.style", ("word", "style"), [("POST", "/api/v1/word/style")], ["word_set_style"]),
    (
        "word.bibliography_here",
        ("word", "bibliography-here"),
        [("POST", "/api/v1/word/bibliography/here")],
        [],
    ),
    (
        "word.autocite.estimate",
        ("word", "autocite"),
        [("POST", "/api/v1/word/autocite/estimate")],
        ["word_autocite"],
    ),
    (
        "word.autocite",
        ("word", "autocite"),
        [("POST", "/api/v1/word/autocite")],
        ["word_autocite"],
    ),
    (
        "word.autocite.apply",
        ("word", "autocite"),
        [("POST", "/api/v1/word/autocite/apply")],
        ["word_autocite_apply"],
    ),
    # 阶段 10g：选中文字引文献（读目标、找文献、写句末）
    (
        "word.selection_target",
        ("word", "cite-selection"),
        [("GET", "/api/v1/word/selection-target")],
        ["word_selection_target"],
    ),
    (
        "word.cite_selection",
        ("word", "cite-selection"),
        [("POST", "/api/v1/word/cite-selection")],
        ["word_cite_selection"],
    ),
    (
        "word.cite_selection.apply",
        ("word", "cite-selection"),
        [("POST", "/api/v1/word/cite-selection/apply")],
        ["word_cite_selection_apply"],
    ),
    (
        "word.plain",
        ("word", "plain"),
        [("POST", "/api/v1/word/plain/plan"), ("POST", "/api/v1/word/plain/apply")],
        ["word_plain"],
    ),
    # 打开文档所在文件夹只在 REST（界面按钮）；CLI、MCP 不提供
    ("word.reveal", None, [("POST", "/api/v1/word/reveal")], []),
    (
        "word.upgrade_legacy",
        ("word", "upgrade-legacy"),
        [("POST", "/api/v1/word/legacy/plan"), ("POST", "/api/v1/word/legacy/apply")],
        ["word_upgrade_legacy"],
    ),
]

# 不在表里、但合法存在的 REST 路由。
EXTRA_ROUTES: set[Route] = {
    # 免令牌的存活探针，不是业务服务
    ("GET", "/api/v1/health"),
}
# 说明：/api/v1/openapi.json 由 FastAPI 自带、不进 openapi 的 paths，故无需列入。

HTTP_METHODS = {"GET", "PUT", "POST", "DELETE", "PATCH"}


def _cli_commands() -> set[tuple[str, ...]]:
    """遍历 click 命令树，返回所有叶子命令的路径。"""
    out: set[tuple[str, ...]] = set()

    def walk(cmd: Any, prefix: tuple[str, ...]) -> None:
        # 不用 isinstance：新版 typer 可能自带 click，类型不一致
        subs = getattr(cmd, "commands", None)
        if subs is not None:
            for name, sub in subs.items():
                walk(sub, (*prefix, name))
        else:
            out.add(prefix)

    walk(typer.main.get_command(cli_app), ())
    return out


@pytest.fixture
def openapi_routes(small_lib_path: Path) -> set[Route]:
    app = create_app(small_lib_path, token="t", port=8765, adapters="none")
    paths = app.openapi()["paths"]
    return {(m.upper(), p) for p, ops in paths.items() for m in ops if m.upper() in HTTP_METHODS}


@pytest.fixture
def mcp_tools(small_lib_path: Path) -> set[str]:
    ctx = ServiceContext.open(small_lib_path, adapters="offline")
    runner = JobRunner(lambda: ServiceContext.open(small_lib_path, adapters="offline"))
    server = build_server(ctx, runner)

    async def names() -> set[str]:
        async with Client(server) as client:
            return {t.name for t in (await client.list_tools()).tools}

    try:
        return asyncio.run(names())
    finally:
        runner.shutdown(wait=False)
        ctx.close()


@pytest.mark.parametrize("row", PARITY, ids=[r[0] for r in PARITY])
def test_row_present_in_all_entrances(
    row: tuple[str, tuple[str, ...] | None, list[Route], list[str]],
    openapi_routes: set[Route],
    mcp_tools: set[str],
) -> None:
    _, cli, rest, mcp = row
    if cli is not None:
        assert cli in _cli_commands(), f"CLI 缺命令 {cli}"
    for route in rest:
        assert route in openapi_routes, f"REST 缺路由 {route}"
    for tool in mcp:
        assert tool in mcp_tools, f"MCP 缺工具 {tool}"


def test_mcp_tools_equal_table(mcp_tools: set[str]) -> None:
    table = {t for _, _, _, tools in PARITY for t in tools}
    assert mcp_tools == table


def test_rest_routes_equal_table_plus_extras(openapi_routes: set[Route]) -> None:
    table = {r for _, _, routes, _ in PARITY for r in routes}
    assert not table & EXTRA_ROUTES, "EXTRA_ROUTES 不应与表重复"
    assert openapi_routes == table | EXTRA_ROUTES
