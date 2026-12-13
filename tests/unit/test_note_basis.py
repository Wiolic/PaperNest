"""10e 第 0 段（甲）：note_basis、保留小节"摘要"、索引列与筛选、state 枚举。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.index import SearchQuery
from papernest.core.library import Library
from papernest.core.models import (
    ABSTRACT_HEADING,
    RESEARCH_NOTE_HEADING,
    LibraryConfig,
    Note,
    NoteCfg,
    Section,
    SectionCfg,
)
from papernest.core.note_io import (
    abstract_text,
    dump_note,
    order_new_sections,
    parse_note,
    read_note,
    write_note,
)
from papernest.core.state import State
from papernest.prompts import ingest_extract as P
from papernest.services.context import ServiceContext
from papernest.services.papers import PaperSelection, parse_note_basis, select_papers
from papernest.services.regenerate import merge_note
from tests.unit.test_models import make_paper

CFG = NoteCfg().sections
A = "2021-JACS-Ruthenium-Acid-Stability"
B = "2023-JACS-Nickel-Catalyst-Selective"


# ---- frontmatter 键 ----


def _fm_keys(text: str) -> list[str]:
    block = text.split("---\n")[1]
    return [ln.split(":")[0] for ln in block.splitlines() if ln and not ln.startswith(" ")]


def test_note_basis_default_not_written() -> None:
    text = dump_note(Note(paper=make_paper()))
    assert "note_basis" not in text
    assert parse_note(text, CFG).paper.note_basis is None


@pytest.mark.parametrize("basis", ["abstract", "metadata"])
def test_note_basis_roundtrip_after_added(basis: str) -> None:
    n = Note(paper=make_paper(note_basis=basis))
    text = dump_note(n)
    assert f"\nnote_basis: {basis}\n" in text
    keys = _fm_keys(text)
    assert keys[-1] == "note_basis" and keys[-2] == "added"
    again = parse_note(text, CFG)
    assert again.paper.note_basis == basis
    assert dump_note(again) == text


def test_fulltext_reads_as_default_and_is_not_written() -> None:
    text = dump_note(Note(paper=make_paper(note_basis="abstract"))).replace(
        "note_basis: abstract", "note_basis: fulltext"
    )
    n = parse_note(text, CFG)
    assert n.paper.note_basis is None
    assert "note_basis" not in dump_note(n)


def test_note_basis_rejects_unknown_value() -> None:
    with pytest.raises(ValidationError):
        make_paper(note_basis="whatever")


# ---- 保留小节"摘要" ----


def test_order_new_sections_puts_abstract_then_research_note_last() -> None:
    secs = [
        Section(id=None, heading=RESEARCH_NOTE_HEADING, content="r"),
        Section(id=None, heading=ABSTRACT_HEADING, content="a"),
        Section(id=None, heading="自定义", content="c"),
        Section(id="summary", heading=CFG[0].heading, content="s"),
        Section(id="caveats", heading=CFG[5].heading, content="x"),
    ]
    out = order_new_sections(secs)
    assert [s.heading for s in out] == [
        CFG[0].heading,
        CFG[5].heading,
        "自定义",
        ABSTRACT_HEADING,
        RESEARCH_NOTE_HEADING,
    ]


def test_existing_note_section_order_is_not_corrected() -> None:
    # 手写笔记里"摘要"在研究笔记之后：读写都不重排
    text = dump_note(
        Note(
            paper=make_paper(),
            sections=[
                Section(id=None, heading=RESEARCH_NOTE_HEADING, content="r"),
                Section(id=None, heading=ABSTRACT_HEADING, content="a"),
            ],
        )
    )
    n = parse_note(text, CFG)
    assert [s.heading for s in n.sections] == [RESEARCH_NOTE_HEADING, ABSTRACT_HEADING]
    assert dump_note(n) == text
    assert abstract_text(n) == "a"


def test_abstract_text_missing_is_empty() -> None:
    assert abstract_text(Note(paper=make_paper())) == ""


@pytest.mark.parametrize("heading", [ABSTRACT_HEADING, RESEARCH_NOTE_HEADING])
def test_note_sections_cfg_rejects_reserved_headings(heading: str) -> None:
    with pytest.raises(ValidationError):
        NoteCfg(sections=[SectionCfg(id="x", heading=heading)])


def test_default_config_and_library_cfg_unaffected() -> None:
    cfg = LibraryConfig()
    assert all(
        c.heading not in (ABSTRACT_HEADING, RESEARCH_NOTE_HEADING) for c in cfg.note.sections
    )


def test_library_open_with_reserved_heading_is_config_invalid(small_lib_path: Path) -> None:
    toml = small_lib_path / "papernest.toml"
    text = toml.read_text(encoding="utf-8")
    assert 'heading = "三句话总结"' in text
    toml.write_text(text.replace('heading = "三句话总结"', 'heading = "摘要"', 1), encoding="utf-8")
    with pytest.raises(PaperNestError) as ei:
        Library.open(small_lib_path)
    assert ei.value.code == ErrorCode.CONFIG_INVALID


def _extraction() -> P.IngestExtraction:
    return P.IngestExtraction(
        entry_type="article",
        title="T",
        condensed_title="Some-Title",
        tags=["x"],
        keywords=["k1", "k2", "k3", "k4", "k5"],
        sections={c.id: f"新-{c.id}" for c in CFG},
    )


def test_regenerate_merge_keeps_abstract_and_note_basis(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        old = read_note(ctx.library.note_path(A), ctx.library.config.note.sections)
        old = old.model_copy(
            update={
                "paper": old.paper.model_copy(update={"note_basis": "abstract"}),
                "sections": [
                    *old.sections,
                    Section(id=None, heading=ABSTRACT_HEADING, content="原文摘要"),
                    Section(id=None, heading=RESEARCH_NOTE_HEADING, content="我的想法"),
                ],
            }
        )
        from papernest.core.vocab import Vocab

        vocab = Vocab.load(small_lib_path / "vocab")
        new, _ = merge_note(ctx, vocab, old, _extraction())
        assert abstract_text(new) == "原文摘要"
        assert [s.heading for s in new.sections][-2:] == [ABSTRACT_HEADING, RESEARCH_NOTE_HEADING]
        assert new.paper.note_basis == "abstract"  # 合并本身不改它（由重生成流程决定）
    finally:
        ctx.close()


# ---- 索引 ----


def _keys(ctx: ServiceContext, **q: Any) -> set[str]:
    return {r.citekey for r in ctx.index.search(SearchQuery(limit=100, **q)).items}


def _set_basis(lib: Library, ck: str, basis: str | None, abstract: str | None = None) -> None:
    note = read_note(lib.note_path(ck), lib.config.note.sections)
    sections = list(note.sections)
    if abstract:
        sections.append(Section(id=None, heading=ABSTRACT_HEADING, content=abstract))
    write_note(
        lib.note_path(ck),
        note.model_copy(
            update={
                "paper": note.paper.model_copy(update={"note_basis": basis}),
                "sections": sections,
            }
        ),
    )


def test_index_note_basis_column_and_filter(small_lib_path: Path) -> None:
    lib = Library.open(small_lib_path)
    _set_basis(lib, A, "abstract", abstract="独特摘要词汇quokka")
    _set_basis(lib, B, "metadata")
    ctx = ServiceContext.open(small_lib_path)
    try:
        ctx.index.sync()
        row = ctx.index.get(A)
        assert row is not None and row.note_basis == "abstract"
        row_b = ctx.index.get(B)
        assert row_b is not None and row_b.note_basis == "metadata"
        total = set(ctx.library.list_citekeys())
        assert _keys(ctx, note_basis=["abstract"]) == {A}
        assert _keys(ctx, note_basis=["abstract", "metadata"]) == {A, B}
        assert _keys(ctx, note_basis=["fulltext"]) == total - {A, B}
        assert _keys(ctx, note_basis=["fulltext", "metadata"]) == total - {A}
        assert _keys(ctx) == total  # None 与空都不筛
        # "摘要"小节并入 notes_fts
        assert _keys(ctx, text="quokka") == {A}
        # 选择器同步
        sel = select_papers(ctx, PaperSelection(note_basis=["metadata"]))
        assert {r.citekey for r in sel} == {B}
        assert not PaperSelection(note_basis=["abstract"]).is_empty()
    finally:
        ctx.close()


def test_parse_note_basis_helper() -> None:
    assert parse_note_basis(None) is None and parse_note_basis(" ") is None
    assert parse_note_basis("abstract, metadata") == ["abstract", "metadata"]
    with pytest.raises(PaperNestError) as ei:
        parse_note_basis("abstract,bogus")
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


# ---- state 枚举（纯增量） ----


def test_state_accepts_new_enums_and_old_db_upgrades(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        st: State = ctx.state
        st.ledger_put("a" * 64, "x.pdf", "attached", "2021-JACS-Ruthenium-Acid-Stability", "d")
        entry = st.ledger_get("a" * 64)
        assert entry is not None and entry.outcome == "attached"
        for kind in ("meta_check", "fulltext_rewrite"):
            item = st.review_add(kind, {"citekey": A})  # type: ignore[arg-type]
            assert st.review_get(item.id) is not None
        assert {i.kind for i in st.review_list("open")} >= {"meta_check", "fulltext_rewrite"}
    finally:
        ctx.close()


def test_new_review_kinds_resolve_not_supported_yet(small_lib_path: Path) -> None:
    from papernest.services import review

    ctx = ServiceContext.open(small_lib_path)
    try:
        item = ctx.state.review_add("fulltext_rewrite", {"citekey": A})
        assert review.list_items(ctx, kind="fulltext_rewrite")[0].id == item.id
        assert review.ACTIONS["fulltext_rewrite"] == ["keep", "skip"]
        with pytest.raises(PaperNestError) as ei:
            review.resolve(ctx, item.id, {"action": "keep"}, "user:cli")
        assert ei.value.code == ErrorCode.NOT_SUPPORTED
    finally:
        ctx.close()


def test_ingest_meta_job_kind_registered() -> None:
    from papernest.interfaces.gui.text import JOB_KIND_LABELS
    from papernest.services.job_kinds import JOB_KIND_NAMES, ensure_registered
    from papernest.services.jobs import get_kind

    ensure_registered()
    assert "ingest_meta" in JOB_KIND_NAMES and get_kind("ingest_meta").name == "ingest_meta"
    assert JOB_KIND_LABELS["ingest_meta"] == "导入题录"
