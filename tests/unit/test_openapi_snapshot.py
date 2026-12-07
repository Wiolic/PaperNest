"""web/openapi.json 与当前 REST 规格逐字节一致（规格 09 第 2.3 节）。

路由或模型变了就会失败：先 `uv run papernest debug openapi --out web/openapi.json`，
再 `cd web && npm run gen:api`，一并提交。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from papernest.interfaces.api.openapi import openapi_text

SNAPSHOT = Path(__file__).resolve().parents[2] / "web" / "openapi.json"
HINT = "运行 `uv run papernest debug openapi --out web/openapi.json` 后 `cd web && npm run gen:api`"


def test_snapshot_matches_current_openapi() -> None:
    assert SNAPSHOT.is_file(), f"缺 web/openapi.json：{HINT}"
    current = openapi_text().encode("utf-8")
    assert SNAPSHOT.read_bytes() == current, f"web/openapi.json 已过期：{HINT}"


def test_export_format_is_stable() -> None:
    text = openapi_text()
    assert text.endswith("}\n") and "\r" not in text
    assert text.startswith('{\n  "components"')  # 键排序、缩进 2
    assert text == openapi_text()  # 两次导出一致


def test_cli_writes_same_bytes(tmp_path: Path) -> None:
    out = tmp_path / "o.json"
    r = subprocess.run(
        [sys.executable, "-m", "papernest", "debug", "openapi", "--out", str(out)],
        capture_output=True,
        check=False,
    )
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert out.read_bytes() == openapi_text().encode("utf-8")
    r2 = subprocess.run(
        [sys.executable, "-m", "papernest", "debug", "openapi"], capture_output=True, check=False
    )
    assert r2.returncode == 0 and r2.stdout == out.read_bytes()
