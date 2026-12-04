"""SI 正文参与抽取（规格 07 第 0.1 节）：user 消息、预算、缓存键、.doc 跳过。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from papernest.core.library import sha256_file
from papernest.prompts import ingest_extract as P
from papernest.services.context import ServiceContext
from papernest.services.ingest import (
    build_system_prompt,
    extract_with_cache,
    extraction_cache_key,
)
from papernest.services.ingest_commit import SiRef
from tests.helpers.ingest_fixture import load_llm_responses, make_ctx
from tests.helpers.minipdf import write_pdf


class RecLLM:
    def __init__(self) -> None:
        self.users: list[str] = []
        self.data = load_llm_responses()["c01"]

    def complete_json(
        self, tier: Any, system: str, user: str, schema: Any, *, job_id: Any = None, **kw: Any
    ) -> Any:
        self.users.append(user)
        return schema.model_validate(self.data)

    def complete_text(self, *a: Any, **k: Any) -> str:
        raise AssertionError


def make(lib: Path) -> tuple[ServiceContext, RecLLM]:
    llm = RecLLM()
    ctx = make_ctx(lib)
    ctx.llm = llm  # type: ignore[assignment]
    return ctx, llm


def run(
    ctx: ServiceContext, text: str, si: list[SiRef], sha: str = "m" * 64, job_id: str | None = None
) -> None:
    ids = [s.id for s in ctx.library.config.note.sections]
    extract_with_cache(ctx, sha, text, build_system_prompt(ctx), ids, job_id, si=si)


def si_ref(path: Path) -> SiRef:
    return SiRef(path, sha256_file(path))


def test_system_prompt_mentions_si_rule_and_version(small_lib_path: Path) -> None:
    ctx, _ = make(small_lib_path)
    assert P.PROMPT_VERSION == "ingest_extract/4"
    system = build_system_prompt(ctx)
    assert "（SI）" in system and "以正文为准" in system


def test_render_user_si_sections() -> None:
    out = P.render_user("main", 4, [("a.pdf", "xyz", 3), ("b.pdf", "ab", 10)])
    assert out.startswith("以下是论文的全文文字。")
    assert "===== 补充材料 1：a.pdf（共 3 字符，全部提供）=====\nxyz" in out
    assert "===== 补充材料 2：b.pdf（共 10 字符，提供前 2 字符，其余未提供）=====\nab" in out
    assert P.render_user("main", 4) == "以下是论文的全文文字。\n\nmain"


def test_si_text_appended_after_main(small_lib_path: Path, tmp_path: Path) -> None:
    ctx, llm = make(small_lib_path)
    si = write_pdf(tmp_path / "x_si.pdf", ["Computational details: ENCUT 520 eV"])
    run(ctx, "MAINTEXT", [si_ref(si)])
    user = llm.users[0]
    assert "MAINTEXT" in user and "===== 补充材料 1：x_si.pdf" in user
    assert "ENCUT 520 eV" in user
    assert user.index("MAINTEXT") < user.index("补充材料 1")


def test_si_budget_truncated_and_told(small_lib_path: Path, tmp_path: Path) -> None:
    ctx, llm = make(small_lib_path)
    ctx.library.config.llm.max_si_chars = 10
    si = write_pdf(tmp_path / "x_si.pdf", ["ABCDEFGHIJ" * 5])
    run(ctx, "MAIN", [si_ref(si)])
    user = llm.users[0]
    assert "提供前 10 字符" in user and "其余未提供" in user
    assert "ABCDEFGHIJ" in user and "ABCDEFGHIJABC" not in user


def test_total_budget_bounded_by_max_fulltext(small_lib_path: Path, tmp_path: Path) -> None:
    ctx, llm = make(small_lib_path)
    ctx.library.config.llm.max_fulltext_chars = 12
    ctx.library.config.llm.max_si_chars = 1000
    si = write_pdf(tmp_path / "x_si.pdf", ["S" * 50])
    run(ctx, "M" * 10, [si_ref(si)])
    user = llm.users[0]
    assert "提供前 2 字符" in user  # 12 - 10


def test_no_si_when_main_fills_budget(small_lib_path: Path, tmp_path: Path) -> None:
    ctx, llm = make(small_lib_path)
    ctx.library.config.llm.max_fulltext_chars = 10
    si = write_pdf(tmp_path / "x_si.pdf", ["SUPPLEMENT"])
    run(ctx, "M" * 30, [si_ref(si)])
    user = llm.users[0]
    assert "补充材料" not in user and "SUPPLEMENT" not in user
    assert "前 10 个字符" in user


def test_cache_keys_differ_with_si(small_lib_path: Path, tmp_path: Path) -> None:
    ctx, llm = make(small_lib_path)
    a = write_pdf(tmp_path / "a_si.pdf", ["alpha supplement"])
    b = write_pdf(tmp_path / "b_si.pdf", ["beta supplement"])
    sha = "m" * 64
    k0 = extraction_cache_key(sha)
    ka = extraction_cache_key(sha, [si_ref(a)])
    kab = extraction_cache_key(sha, [si_ref(a), si_ref(b)])
    assert k0 == sha and len({k0, ka, kab}) == 3
    assert kab == extraction_cache_key(sha, [si_ref(b), si_ref(a)])  # 与顺序无关
    run(ctx, "MAIN", [])
    run(ctx, "MAIN", [si_ref(a)])
    run(ctx, "MAIN", [si_ref(a)])  # 命中缓存
    assert len(llm.users) == 2
    model = ctx.library.config.llm.model_summarize
    assert ctx.state.extract_cache_get(k0, P.PROMPT_VERSION, model) is not None
    assert ctx.state.extract_cache_get(ka, P.PROMPT_VERSION, model) is not None


def test_doc_si_skipped_with_log(small_lib_path: Path, tmp_path: Path) -> None:
    ctx, llm = make(small_lib_path)
    doc = tmp_path / "x_si.doc"
    doc.write_bytes(b"legacy")
    job = ctx.state.job_create("ingest", {})
    run(ctx, "MAIN", [si_ref(doc)], job_id=job.id)
    assert "补充材料" not in llm.users[0]
    logs = [line.text for line in ctx.state.job_logs(job.id)]
    assert any(".doc" in t and "跳过" in t for t in logs)
    assert extraction_cache_key("s", [si_ref(doc)]) == "s"


@pytest.mark.parametrize("name", ["x_si.docx"])
def test_docx_si_supported(small_lib_path: Path, tmp_path: Path, name: str) -> None:
    import docx

    ctx, llm = make(small_lib_path)
    d = docx.Document()
    d.add_paragraph("k-points 4x4x1 from the docx SI")
    path = tmp_path / name
    d.save(str(path))
    run(ctx, "MAIN", [si_ref(path)])
    assert "k-points 4x4x1" in llm.users[0]
