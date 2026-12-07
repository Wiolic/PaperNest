"""导出 OpenAPI 规格（规格 09 第 2.3 节）：不起服务，供前端类型生成与快照测试用。"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from papernest.core.library import Library
from papernest.interfaces.api.app import create_app


def openapi_text() -> str:
    """键排序、缩进 2、LF 结尾的 JSON 文本；规格与具体的库无关，所以用一个临时空库建应用。"""
    with tempfile.TemporaryDirectory(prefix="papernest-openapi-") as tmp:
        root = Path(tmp) / "lib"
        Library.create(root, "openapi")
        app = create_app(root, token="openapi", port=None, adapters="none")
        try:
            spec = app.openapi()
        finally:
            app.state.runner.shutdown(wait=False)
            app.state.ctx.close()
    return json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
