"""入库测试共用的环境：样例库副本、生成好的来源文件、替身 LLM 与 Crossref 回放。"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from papernest.services.context import ServiceContext
from papernest.services.ingest import IngestParams
from tests.helpers.ingest_fixture import (
    BuiltSources,
    FixtureLLM,
    IngestFixture,
    build_sources,
    configure_library,
    load_fixture,
    make_crossref,
    make_ctx,
)

FX: IngestFixture = load_fixture()


@dataclass
class Env:
    lib: Path
    src: BuiltSources
    llm: FixtureLLM
    ctx: ServiceContext
    work: Path  # 临时工作目录，放"只含一两个样例文件"的来源文件夹

    @property
    def params(self) -> IngestParams:
        return IngestParams(sources=[self.lib / "inbox", self.src.external_root])

    def solo(self, *file_ids: str, name: str = "solo", inbox: bool = False) -> IngestParams:
        """把指定样例文件复制到一个新文件夹（保留文件名），返回只扫描该文件夹的参数。"""
        base = (self.lib / "inbox") if inbox else self.work
        folder = base / name
        folder.mkdir(parents=True, exist_ok=True)
        for fid in file_ids:
            shutil.copy(self.src.path(fid), folder / self.src.path(fid).name)
        return IngestParams(sources=[folder])


def make_env(library: Path, tmp_path: Path) -> Env:
    configure_library(FX, library)
    src = build_sources(FX, library, tmp_path / "external")
    llm = FixtureLLM()
    cr, _ = make_crossref()
    ctx = make_ctx(library, llm=llm, crossref=cr)
    work = tmp_path / "work"
    work.mkdir()
    return Env(library, src, llm, ctx, work)
