"""入库样例（规格 05 第 12.1 节）：从 YAML 描述生成实际文件，并提供脚本化 LLM 与 Crossref 回放。

描述文件在 `tests/fixtures/ingest/cases.yaml`；LLM 响应在 `tests/fixtures/ingest/llm/<id>.json`；
Crossref 回放在 `tests/fixtures/http/ingest_crossref.json`。全部虚构。
库内已有文献用 `library_small`，其 DOI 是 `10.1000/fix.*`；新文献的 DOI 是 `10.5555/fx.*`。

每个文件的预期结果写在 YAML 的 `expect` 里：`in_plan`（是否出现在计划里）、`ledger`（台账结果）、
`review`（审核 kind 与 reason）、`citekey`、`si_files`、`llm_calls` 等，
第 3 段的全流程测试据此断言。
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict

from papernest.adapters.base import M, Tier
from papernest.adapters.crossref import CrossrefApi
from papernest.adapters.http import HttpClient
from papernest.adapters.llm import LLMOutputError
from papernest.adapters.pdf_text import PdfiumExtractor
from papernest.core.library import Library
from papernest.services.context import ServiceContext
from tests.helpers.minipdf import write_pdf
from tests.helpers.replay import HTTP_FIXTURES, ReplayTransport

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "ingest"
MARKER_RE = re.compile(r"\[fx:([A-Za-z0-9_]+)\]")


class FixtureFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    cases: list[int]
    root: Literal["inbox", "external"]
    path: str  # 相对 root，正斜杠
    kind: Literal["pdf", "docx", "doc", "copy"]
    pages: list[str] = []
    paragraphs: list[str] = []
    raw_bytes: str | None = None
    copy_of: str | None = None
    marker: bool = False  # 是否在第 1 页（或第 1 段之后）末尾加 `[fx:<id>]`，供 FixtureLLM 识别
    llm: str | None = None  # 对应 llm/<名>.json
    expect: dict[str, Any]


class IngestFixture(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    description: str
    config: dict[str, Any]
    section_ids: list[str]
    totals: dict[str, int]
    files: list[FixtureFile]

    def by_id(self, file_id: str) -> FixtureFile:
        return next(f for f in self.files if f.id == file_id)


def load_fixture() -> IngestFixture:
    data = yaml.safe_load((FIXTURE_DIR / "cases.yaml").read_text(encoding="utf-8"))
    return IngestFixture.model_validate(data)


def load_llm_responses() -> dict[str, dict[str, Any]]:
    return {
        p.stem: json.loads(p.read_text(encoding="utf-8"))
        for p in sorted((FIXTURE_DIR / "llm").glob("*.json"))
    }


@dataclass
class BuiltSources:
    inbox_root: Path
    external_root: Path
    files: dict[str, Path] = field(default_factory=dict)  # 文件 id → 实际路径

    def path(self, file_id: str) -> Path:
        return self.files[file_id]


def _marked(pages: list[str], file_id: str, marker: bool) -> list[str]:
    if not marker or not pages:
        return pages
    return [pages[0] + f"\n[fx:{file_id}]", *pages[1:]]


def build_sources(fx: IngestFixture, library_root: Path, external_root: Path) -> BuiltSources:
    """在 `library_root/inbox` 与 `external_root` 下生成全部样例文件。"""
    import docx

    built = BuiltSources(inbox_root=library_root / "inbox", external_root=external_root)
    for f in fx.files:
        base = built.inbox_root if f.root == "inbox" else external_root
        dest = base / f.path
        dest.parent.mkdir(parents=True, exist_ok=True)
        if f.kind == "pdf":
            write_pdf(dest, _marked(f.pages, f.id, f.marker))
        elif f.kind == "docx":
            document = docx.Document()
            for para in f.paragraphs:
                document.add_paragraph(para)
            if f.marker:
                document.add_paragraph(f"[fx:{f.id}]")
            document.save(str(dest))
        elif f.kind == "doc":
            dest.write_bytes((f.raw_bytes or "").encode("utf-8"))
        else:  # copy：与另一个文件字节相同、文件名不同
            assert f.copy_of is not None
            dest.write_bytes(built.files[f.copy_of].read_bytes())
        built.files[f.id] = dest
    return built


def configure_library(fx: IngestFixture, library_root: Path) -> None:
    """把样例要求的库配置（如 exclude_folder_names）写进库的 papernest.toml。"""
    lib = Library.open(library_root)
    for section, values in fx.config.items():
        target = getattr(lib.config, section)
        for key, value in values.items():
            setattr(target, key, value)
    lib.save_config()


class FixtureLLM:
    """按首页文字里的 `[fx:<id>]` 标记查响应，因此并行执行时与调用顺序无关。

    响应文件里 `{"__error__": "llm_output"}` 表示抛 `LLMOutputError`；没有响应的标记
    （如不应调 LLM 的文件）一律断言失败。`calls` 记录 `(id, schema 名)`。
    """

    def __init__(self, responses: dict[str, dict[str, Any]] | None = None) -> None:
        self.responses = dict(load_llm_responses() if responses is None else responses)
        self.calls: list[tuple[str, str]] = []
        self._lock = threading.Lock()

    def count(self, file_id: str | None = None) -> int:
        with self._lock:
            return sum(1 for fid, _ in self.calls if file_id is None or fid == file_id)

    def complete_json(
        self,
        tier: Tier,
        system: str,
        user: str,
        schema: type[M],
        *,
        job_id: str | None = None,
        on_event: Callable[[str], None] | None = None,
        thinking: bool = True,
        timeout: float | None = None,
    ) -> M:
        m = MARKER_RE.search(user)
        assert m is not None, "FixtureLLM：消息里没有样例标记 [fx:<id>]"
        file_id = m.group(1)
        with self._lock:
            self.calls.append((file_id, schema.__name__))
        assert file_id in self.responses, f"FixtureLLM：{file_id} 没有预置响应（本不应调用 LLM）"
        data = self.responses[file_id]
        if data.get("__error__") == "llm_output":
            raise LLMOutputError("LLM 输出不符合要求的格式", {"errors": ["fixture"]})
        return schema.model_validate(data)

    def complete_text(
        self, tier: Tier, system: str, user: str, *, job_id: str | None = None
    ) -> str:
        raise AssertionError("入库流程不应调用 complete_text")


def make_crossref(name: str = "ingest_crossref") -> tuple[CrossrefApi, ReplayTransport]:
    transport = ReplayTransport(
        json.loads((HTTP_FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    )
    http = HttpClient(
        cache_dir=None,
        transport=transport,
        min_interval={"api.crossref.org": 0},
        sleep=lambda s: None,
    )
    return CrossrefApi(http), transport


def make_ctx(
    library_root: Path,
    *,
    llm: FixtureLLM | None = None,
    crossref: CrossrefApi | None = None,
) -> ServiceContext:
    """带真实 PDF 抽取、替身 LLM 与 Crossref 回放的服务上下文（不触网）。"""
    ctx = ServiceContext.open(library_root)
    ctx.pdf_text = PdfiumExtractor()
    ctx.llm = llm
    ctx.crossref = crossref
    return ctx


def tree_snapshot(root: Path) -> dict[str, tuple[int, int]]:
    """文件列表 + 大小 + mtime，用于断言"库外来源只读"。"""
    out: dict[str, tuple[int, int]] = {}
    for p in sorted(root.rglob("*")):
        st = p.stat()
        out[p.relative_to(root).as_posix()] = (0, 0) if p.is_dir() else (st.st_size, st.st_mtime_ns)
    return out
