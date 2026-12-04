"""任务种类注册（架构档裁决 3）：CLI、API、MCP 启动与 `job resume` 时四个新种类都已登记。"""

from __future__ import annotations

import subprocess
import sys

import pytest

from papernest.services.job_kinds import JOB_KIND_NAMES, ensure_registered
from papernest.services.jobs import get_kind

NEW_KINDS = ("cite", "topic_draft", "performance", "regenerate")


def test_all_four_new_job_kinds_are_registered() -> None:
    ensure_registered()
    for name in NEW_KINDS:
        assert get_kind(name).name == name
    assert set(NEW_KINDS) <= set(JOB_KIND_NAMES) and "ingest" in JOB_KIND_NAMES
    # 续跑支持：只有 regenerate 与 performance 带续跑标记（cite、topic_draft 重跑即可）
    assert get_kind("regenerate").resumable and get_kind("performance").resumable
    assert not get_kind("cite").resumable and not get_kind("topic_draft").resumable


@pytest.mark.parametrize(
    "module",
    [
        "papernest.interfaces.cli.main",
        "papernest.interfaces.api.app",
        "papernest.interfaces.mcp.server",
    ],
)
def test_kinds_registered_right_after_importing_each_entrance(module: str) -> None:
    """全新进程里只 import 入口模块，注册表里就有全部种类（不依赖测试进程里的 import 副作用）。"""
    code = (
        f"import {module}\n"
        "from papernest.services.jobs import get_kind\n"
        "for k in ('ingest','cite','topic_draft','performance','regenerate'):\n"
        "    get_kind(k)\n"
        "print('ok')\n"
    )
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout.strip() == "ok", out.stderr
