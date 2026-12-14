"""API 回归用例（规格 06 第 6 节）。"""

from __future__ import annotations

import re

from fastapi import FastAPI
from fastapi.testclient import TestClient

# 规格 06 第 2 节的 REST 列 + health + openapi.json；路径参数名统一写成 {}。
# 新增端点必须先改规格，再改这张表。
ALLOWED: set[tuple[str, str]] = {
    ("GET", "/api/v1/health"),
    ("GET", "/api/v1/openapi.json"),
    ("GET", "/api/v1/library"),
    ("POST", "/api/v1/library/init"),
    ("POST", "/api/v1/library/init/plan"),
    ("POST", "/api/v1/library/open"),
    # 阶段 9 补口（规格 09 第 4、7 节）
    ("GET", "/api/v1/library/recent"),
    ("GET", "/api/v1/overview"),
    ("GET", "/api/v1/papers/facets"),
    ("POST", "/api/v1/papers/{}/open"),
    ("POST", "/api/v1/acquire/extension/pair/plan"),
    ("POST", "/api/v1/acquire/extension/pair/apply"),
    ("POST", "/api/v1/acquire/extension/reveal"),
    ("GET", "/api/v1/acquire/autologin"),
    ("POST", "/api/v1/acquire/autologin/plan"),
    ("POST", "/api/v1/acquire/autologin"),
    ("GET", "/api/v1/papers"),
    ("GET", "/api/v1/papers/{}"),
    ("GET", "/api/v1/papers/{}/files/{}"),
    ("GET", "/api/v1/search"),
    ("POST", "/api/v1/papers/enrich/plan"),
    ("POST", "/api/v1/papers/enrich/apply"),
    ("POST", "/api/v1/index/rebuild"),
    ("GET", "/api/v1/doctor"),
    ("POST", "/api/v1/ingest/plan"),
    ("POST", "/api/v1/ingest"),
    # 阶段 10b：网址入库与网页快照（规格 10b 第 6 节）
    ("POST", "/api/v1/ingest/urls/plan"),
    ("POST", "/api/v1/ingest/urls/apply"),
    ("GET", "/api/v1/papers/{}/snapshot"),
    # 阶段 10e：只有题录的条目（规格 10e 第 9 节）
    ("POST", "/api/v1/ingest/meta/plan"),
    ("POST", "/api/v1/ingest/meta/apply"),
    ("POST", "/api/v1/papers/{}/attach/plan"),
    ("POST", "/api/v1/papers/{}/attach/apply"),
    ("POST", "/api/v1/papers/{}/clear-basis"),
    ("POST", "/api/v1/papers/{}/wanted"),
    ("POST", "/api/v1/discovery/runs/{}/export-refs"),
    ("POST", "/api/v1/inbox"),
    ("GET", "/api/v1/inbox"),
    ("GET", "/api/v1/reviews"),
    ("GET", "/api/v1/reviews/{}"),
    ("POST", "/api/v1/reviews/{}/resolve"),
    ("GET", "/api/v1/jobs"),
    ("GET", "/api/v1/jobs/{}"),
    ("POST", "/api/v1/jobs/{}/cancel"),
    ("POST", "/api/v1/jobs/{}/resume"),
    ("GET", "/api/v1/jobs/{}/logs"),
    ("GET", "/api/v1/jobs/{}/events"),
    ("GET", "/api/v1/config/key"),
    ("PUT", "/api/v1/config/key"),
    ("DELETE", "/api/v1/config/key"),
    ("GET", "/api/v1/config/library"),
    ("PATCH", "/api/v1/config/library"),
    ("GET", "/api/v1/config/profile"),
    ("PUT", "/api/v1/config/profile"),
    ("GET", "/api/v1/vocab/{}"),
    ("PUT", "/api/v1/vocab/{}"),
    ("GET", "/api/v1/usage"),
    # 阶段 8：查新与下载
    ("GET", "/api/v1/discovery/fields"),
    ("POST", "/api/v1/discovery/plan"),
    ("POST", "/api/v1/discovery/runs"),
    ("GET", "/api/v1/discovery/runs"),
    ("GET", "/api/v1/discovery/runs/{}"),
    ("GET", "/api/v1/discovery/runs/{}/hits"),
    ("POST", "/api/v1/discovery/runs/{}/export"),
    ("GET", "/api/v1/discovery/watermarks"),
    ("PUT", "/api/v1/discovery/watermarks/{}"),
    ("POST", "/api/v1/wanted"),
    ("GET", "/api/v1/wanted"),
    ("POST", "/api/v1/wanted/dismiss"),
    ("POST", "/api/v1/wanted/reset"),
    ("POST", "/api/v1/acquire/plan"),
    ("POST", "/api/v1/acquire"),
    ("POST", "/api/v1/acquire/assist/plan"),
    ("POST", "/api/v1/acquire/assist"),
    ("GET", "/api/v1/acquire/status"),
    ("POST", "/api/v1/acquire/login"),
    ("DELETE", "/api/v1/acquire/session"),
    # 阶段 7：导出与维护
    ("POST", "/api/v1/exports/{}"),
    ("GET", "/api/v1/exports/{}"),
    ("GET", "/api/v1/maintenance/trash"),
    ("POST", "/api/v1/maintenance/delete/plan"),
    ("POST", "/api/v1/maintenance/delete/apply"),
    ("POST", "/api/v1/maintenance/rename/plan"),
    ("POST", "/api/v1/maintenance/rename/apply"),
    ("POST", "/api/v1/maintenance/merge/plan"),
    ("POST", "/api/v1/maintenance/merge/apply"),
    ("POST", "/api/v1/maintenance/rename-journal-abbr/plan"),
    ("POST", "/api/v1/maintenance/rename-journal-abbr/apply"),
    ("POST", "/api/v1/maintenance/normalize-characterization/plan"),
    ("POST", "/api/v1/maintenance/normalize-characterization/apply"),
    ("POST", "/api/v1/maintenance/clear-inbox/plan"),
    ("POST", "/api/v1/maintenance/clear-inbox/apply"),
    ("POST", "/api/v1/maintenance/restore/plan"),
    ("POST", "/api/v1/maintenance/restore/apply"),
    # 阶段 7：引文献、主题综述、重生成、性能数据
    ("POST", "/api/v1/cite"),
    ("POST", "/api/v1/topics/digest"),
    ("POST", "/api/v1/topics/check"),
    ("GET", "/api/v1/topics"),
    ("GET", "/api/v1/topics/{}"),
    ("PUT", "/api/v1/topics/{}"),
    ("POST", "/api/v1/topics/{}/draft"),
    ("POST", "/api/v1/topics/{}/docx"),
    ("POST", "/api/v1/regenerate/plan"),
    ("POST", "/api/v1/regenerate"),
    ("POST", "/api/v1/performance/plan"),
    ("POST", "/api/v1/performance"),
    ("GET", "/api/v1/performance"),
    # 阶段 10：Word 引用
    ("GET", "/api/v1/word/status"),
    ("GET", "/api/v1/word/document"),
    ("GET", "/api/v1/word/styles"),
    ("POST", "/api/v1/word/insert"),
    ("POST", "/api/v1/word/refresh"),
    ("POST", "/api/v1/word/style"),
    ("POST", "/api/v1/word/bibliography/here"),
    ("POST", "/api/v1/word/autocite/estimate"),
    ("POST", "/api/v1/word/autocite"),
    ("POST", "/api/v1/word/autocite/apply"),
    ("GET", "/api/v1/word/selection-target"),
    ("POST", "/api/v1/word/cite-selection"),
    ("POST", "/api/v1/word/cite-selection/apply"),
    ("POST", "/api/v1/word/plain/plan"),
    ("POST", "/api/v1/word/plain/apply"),
    ("POST", "/api/v1/word/legacy/plan"),
    ("POST", "/api/v1/word/legacy/apply"),
    ("POST", "/api/v1/word/reveal"),
}
FORBIDDEN_WORDS = ("exec", "shell", "command", "run")
IGNORED_METHODS = {"HEAD", "OPTIONS"}


def _norm(path: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", path)


def _app_routes(app: FastAPI) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for route in app.routes:
        path = getattr(route, "path", "")
        methods: set[str] = getattr(route, "methods", None) or set()
        if not path.startswith("/api/v1"):
            continue
        for m in methods - IGNORED_METHODS:
            found.add((m, _norm(path)))
    return found


def test_no_arbitrary_shell_execution_endpoint(app: FastAPI, client: TestClient) -> None:
    actual = _app_routes(app)
    assert actual, "没有收集到任何路由"
    extra = actual - ALLOWED
    assert not extra, f"白名单之外的路由：{sorted(extra)}"

    spec = client.get("/api/v1/openapi.json").json()
    from_openapi = {
        (m.upper(), _norm(p))
        for p, item in spec["paths"].items()
        for m in item
        if m.upper() not in IGNORED_METHODS
    }
    assert from_openapi <= ALLOWED, sorted(from_openapi - ALLOWED)

    for _method, path in actual | from_openapi:
        for word in FORBIDDEN_WORDS:
            # "run" 只按整段匹配：/discovery/runs 是查新记录，不是执行命令
            segments = re.split(r"[/_-]", path.lower())
            hit = word in segments if word == "run" else word in path.lower()
            assert not hit, f"{path} 含 {word}"
