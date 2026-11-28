"""全流程测试共用：把入库样例接到替身 LLM 与 Crossref 回放上，并提供样例文件的取用。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from papernest.services.context import ServiceContext
from tests.helpers.ingest_fixture import (
    FixtureLLM,
    build_sources,
    load_fixture,
    make_crossref,
    make_ctx,
)

# 三个样例文件：c01 正常入库；c14 缺年份 -> metadata_missing；c12 扫描件 -> needs_ocr
FLOW_FILES = ("c01", "c14", "c12")
FLOW_NAMES = {
    "c01": "cobalt-ketone-hydrogenation.pdf",
    "c14": "missing-year.pdf",
    "c12": "scanned-article.pdf",
}
C01_CITEKEY = "2024-JACS-Cobalt-Ketone-Transfer-Hydrogenation"


def flow_sources(scratch: Path) -> dict[str, Path]:
    """在 scratch 下生成全部样例文件，返回 {文件 id: 路径}；scratch 须在样例库之外。"""
    built = build_sources(load_fixture(), scratch / "lib_side", scratch / "external")
    return {fid: built.path(fid) for fid in FLOW_FILES}


def fixture_ctx_factory(root: Path, llm: FixtureLLM) -> Callable[[], ServiceContext]:
    """每次返回一个新的 ServiceContext（独立 SQLite 连接），共用同一个替身 LLM。"""

    def factory() -> ServiceContext:
        crossref, _ = make_crossref()
        return make_ctx(root, llm=llm, crossref=crossref)

    return factory
