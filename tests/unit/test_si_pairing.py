"""services/si_pairing.py（规格 05 第 5 节，R02、P04）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import docx
import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import IngestCfg
from papernest.core.note_io import read_note
from papernest.core.textsim import has_si_marker
from papernest.prompts.si_identify import PROMPT_VERSION, SiIdentification
from papernest.services import si_pairing as sp
from papernest.services.context import ServiceContext
from tests.helpers.ingest_fixture import make_ctx
from tests.helpers.minipdf import write_pdf

CFG = IngestCfg()
QD = "2024-ACSNano-Quantum-Dot-Array"  # 样例库里已有 _SI.pdf 与 _SI2.docx


def P(*names: str) -> list[Path]:
    return [Path("/folder") / n for n in names]


# ---- has_si_marker ----


@pytest.mark.parametrize(
    "stem, expected",
    [
        ("Paper SI", True),
        ("paper_si_1", True),
        ("Paper-Supplementary-Information", True),
        ("mmc1", True),
        ("1-s2.0-S0001-mmc2", True),
        ("41467_2024_12345_MOESM1_ESM", True),
        ("Paper", False),
        ("silicon anode", False),  # `silicon` 不是标记词
        ("Basic Information", False),
    ],
)
def test_has_si_marker(stem: str, expected: bool) -> None:
    assert has_si_marker(stem) is expected


# ---- classify_folder ----


def test_strong_pairing_with_uppercase_extension_and_sorted_si() -> None:
    files = P(
        "Zinc Anode Dendrite Suppression.pdf",
        "Zinc Anode Dendrite Suppression SI-2.PDF",
        "Zinc Anode Dendrite Suppression SI-1.PDF",
        "Zinc Anode Dendrite Suppression supplementary.docx",
    )
    r = sp.classify_folder(files, CFG)
    main = files[0]
    assert r.mains == [main]
    assert [p.name for p in r.pairs[main]] == [
        "Zinc Anode Dendrite Suppression SI-1.PDF",
        "Zinc Anode Dendrite Suppression SI-2.PDF",
        "Zinc Anode Dendrite Suppression supplementary.docx",
    ]
    assert r.weak == {} and r.unpaired_si == []


def test_pdf_without_marker_is_main_but_docx_always_si_candidate() -> None:
    files = P("Alpha Beta Gamma Delta.pdf", "Some Other Words Here.pdf", "notes.docx", "old.doc")
    r = sp.classify_folder(files, CFG)
    assert [p.name for p in r.mains] == ["Alpha Beta Gamma Delta.pdf", "Some Other Words Here.pdf"]
    assert [p.name for p in r.unpaired_si] == ["notes.docx", "old.doc"]
    assert r.pairs == {}


def test_extension_filter_ignores_other_files() -> None:
    r = sp.classify_folder(P("a long enough name.pdf", "readme.txt", "image.png"), CFG)
    assert [p.name for p in r.mains] == ["a long enough name.pdf"]


def test_si_goes_to_most_similar_main_only() -> None:
    files = P(
        "Electrocatalytic Water Splitting Mechanism.pdf",
        "Electrocatalytic Water Splitting Mechanisms.pdf",
        "Electrocatalytic Water Splitting Mechanisms SI.pdf",
    )
    r = sp.classify_folder(files, CFG)
    assert list(r.pairs) == [files[1]]
    assert r.pairs[files[1]] == [files[2]]


def test_tie_goes_to_earlier_filename() -> None:
    files = P("Abcdefghij Klmnop.pdf", "Abcdefghij Klmnop.PDF.pdf", "Abcdefghij Klmnop SI.pdf")
    r = sp.classify_folder(files, CFG)
    # 两个主文献归一化后完全相同时，SI 只配给排在前面的那个
    assert len(r.pairs) == 1


def test_short_names_and_numeric_names_do_not_strongly_pair() -> None:
    short = P("Paper.pdf", "Paper SI.pdf", "Third Unrelated Document Name.pdf")
    r = sp.classify_folder(short, CFG)
    assert r.pairs == {}
    assert r.unpaired_si == [short[1]]

    numeric = P("1234567890123.pdf", "1234567890123 SI.pdf", "Another Unrelated Long Name.pdf")
    r2 = sp.classify_folder(numeric, CFG)
    assert r2.pairs == {}
    assert r2.unpaired_si == [numeric[1]]


def test_threshold_and_min_chars_come_from_config() -> None:
    files = P(
        "Zinc Anode Dendrites.pdf", "Zinc Anode Dendrite SI.pdf", "Unrelated Long Filename.pdf"
    )
    assert sp.classify_folder(files, CFG).pairs  # 默认阈值 0.82 配得上
    strict = IngestCfg(si_filename_threshold=0.99)
    assert sp.classify_folder(files, strict).pairs == {}
    long_min = IngestCfg(si_filename_min_chars=40)
    assert sp.classify_folder(files, long_min).pairs == {}


def test_weak_signal_only_for_exactly_two_files() -> None:
    two = P("Lithium Metal Anode Interphase Chemistry.pdf", "extra-data-file.docx")
    r = sp.classify_folder(two, CFG)
    assert r.weak == {two[0]: two[1]}
    assert r.unpaired_si == [] and r.pairs == {}

    three = P(*(f.name for f in two), "Another Main Paper Name Here.pdf")
    r3 = sp.classify_folder(three, CFG)
    assert r3.weak == {}
    assert r3.unpaired_si == [three[1]]


def test_weak_not_reported_when_strongly_paired_or_two_mains() -> None:
    strong = sp.classify_folder(
        P("Zinc Anode Dendrite Suppression.pdf", "Zinc Anode Dendrite Suppression SI.pdf"), CFG
    )
    assert strong.weak == {} and len(strong.pairs) == 1
    two_mains = sp.classify_folder(
        P("First Long Title Here.pdf", "Second Long Title There.pdf"), CFG
    )
    assert two_mains.weak == {} and two_mains.unpaired_si == []


def test_only_si_files_all_unpaired() -> None:
    files = P("mmc1.pdf", "moesm2.pdf", "data.docx")
    r = sp.classify_folder(files, CFG)
    assert r.mains == []
    assert len(r.unpaired_si) == 3 and r.weak == {}


# ---- 5.3 绑定 ----


def make_src(tmp_path: Path, name: str, content: bytes = b"si") -> Path:
    p = tmp_path / "src" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    return p


def papers(ctx: ServiceContext) -> set[str]:
    return {p.name for p in ctx.library.papers_dir.iterdir()}


def test_si_extension_case_normalized(small_lib_path: Path, tmp_path: Path) -> None:
    ctx = make_ctx(small_lib_path)
    ck = "2022-AdvMater-Copper-Silver-Interface"
    src = make_src(tmp_path, "Supporting.PDF")
    plan = sp.plan_bind(ctx, ck, [src])
    assert plan.dest_names == [f"{ck}_SI.pdf"]
    sp.apply_bind(ctx, plan)
    assert f"{ck}_SI.pdf" in papers(ctx)
    assert f"{ck}_SI.PDF" not in papers(ctx)
    note = read_note(ctx.library.note_path(ck), ctx.library.config.note.sections)
    assert note.paper.si_files == [f"{ck}_SI.pdf"]
    assert src.exists()  # 源文件不动


def test_multiple_si_same_extension_no_overwrite(small_lib_path: Path, tmp_path: Path) -> None:
    ctx = make_ctx(small_lib_path)
    # 样例库该文献已有 _SI.pdf 与 _SI2.docx：新的 pdf 接着从 3 开始，与扩展名无关
    a = make_src(tmp_path, "a.pdf", b"AAA")
    b = make_src(tmp_path, "b.PDF", b"BBB")
    plan = sp.plan_bind(ctx, QD, [a, b])
    assert plan.dest_names == [f"{QD}_SI3.pdf", f"{QD}_SI4.pdf"]
    before = (ctx.library.papers_dir / f"{QD}_SI.pdf").read_bytes()
    sp.apply_bind(ctx, plan)
    assert (ctx.library.papers_dir / f"{QD}_SI3.pdf").read_bytes() == b"AAA"
    assert (ctx.library.papers_dir / f"{QD}_SI4.pdf").read_bytes() == b"BBB"
    assert (ctx.library.papers_dir / f"{QD}_SI.pdf").read_bytes() == before
    note = read_note(ctx.library.note_path(QD), ctx.library.config.note.sections)
    assert note.paper.si_files == [
        f"{QD}_SI.pdf",
        f"{QD}_SI2.docx",
        f"{QD}_SI3.pdf",
        f"{QD}_SI4.pdf",
    ]

    # 第三次绑定同名文件：继续往后排，旧文件字节不变
    c = make_src(tmp_path, "c.pdf", b"CCC")
    plan2 = sp.plan_bind(ctx, QD, [c])
    assert plan2.dest_names == [f"{QD}_SI5.pdf"]
    sp.apply_bind(ctx, plan2)
    assert (ctx.library.papers_dir / f"{QD}_SI3.pdf").read_bytes() == b"AAA"


def test_bind_numbering_considers_note_si_files_not_on_disk(
    small_lib_path: Path, tmp_path: Path
) -> None:
    ctx = make_ctx(small_lib_path)
    (ctx.library.papers_dir / f"{QD}_SI2.docx").unlink()
    (ctx.library.papers_dir / f"{QD}_SI.pdf").unlink()
    # 笔记的 si_files 仍写着 _SI.pdf 与 _SI2.docx，序号不得复用
    plan = sp.plan_bind(ctx, QD, [make_src(tmp_path, "x.docx")])
    assert plan.dest_names == [f"{QD}_SI3.docx"]


def test_stale_plan_does_not_overwrite_and_does_not_duplicate_si_files(
    small_lib_path: Path, tmp_path: Path
) -> None:
    ctx = make_ctx(small_lib_path)
    ck = "2022-AdvMater-Copper-Silver-Interface"
    plan = sp.plan_bind(ctx, ck, [make_src(tmp_path, "one.pdf", b"1")])
    sp.apply_bind(ctx, plan)
    with pytest.raises(PaperNestError) as ei:
        sp.apply_bind(ctx, plan)
    assert ei.value.code == ErrorCode.FILE_EXISTS
    assert (ctx.library.papers_dir / f"{ck}_SI.pdf").read_bytes() == b"1"
    note = read_note(ctx.library.note_path(ck), ctx.library.config.note.sections)
    assert note.paper.si_files == [f"{ck}_SI.pdf"]


def test_bind_errors(small_lib_path: Path, tmp_path: Path) -> None:
    ctx = make_ctx(small_lib_path)
    src = make_src(tmp_path, "s.pdf")
    with pytest.raises(PaperNestError) as ei:
        sp.plan_bind(ctx, "2030-X-Not-There", [src])
    assert ei.value.code == ErrorCode.CITEKEY_NOT_FOUND
    with pytest.raises(PaperNestError) as ei2:
        sp.plan_bind(ctx, QD, [tmp_path / "missing.pdf"])
    assert ei2.value.code == ErrorCode.SOURCE_MISSING
    with pytest.raises(PaperNestError) as ei3:
        sp.plan_bind(ctx, QD, [])
    assert ei3.value.code == ErrorCode.INVALID_ARGUMENT
    # 计划之后源文件被删
    plan = sp.plan_bind(ctx, QD, [src])
    src.unlink()
    with pytest.raises(PaperNestError) as ei4:
        sp.apply_bind(ctx, plan)
    assert ei4.value.code == ErrorCode.SOURCE_MISSING
    assert f"{QD}_SI3.pdf" not in papers(ctx)


def test_apply_bind_rolls_back_files_when_note_write_fails(
    small_lib_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = make_ctx(small_lib_path)
    ck = "2022-AdvMater-Copper-Silver-Interface"
    plan = sp.plan_bind(ctx, ck, [make_src(tmp_path, "r.pdf")])

    def boom(path: Path, data: str | bytes) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(type(ctx.library), "atomic_write", lambda self, p, d: boom(p, d))
    with pytest.raises(OSError, match="disk full"):
        sp.apply_bind(ctx, plan)
    assert f"{ck}_SI.pdf" not in papers(ctx)
    note = read_note(ctx.library.note_path(ck), ctx.library.config.note.sections)
    assert note.paper.si_files == []


# ---- 5.2 孤儿 SI ----


class RecLLM:
    """记录 user 消息，按 id 返回固定识别结果。"""

    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result
        self.users: list[str] = []
        self.tiers: list[str] = []

    def complete_json(
        self, tier: str, system: str, user: str, schema: Any, *, job_id: Any = None
    ) -> Any:
        self.users.append(user)
        self.tiers.append(tier)
        return schema.model_validate(self.result)

    def complete_text(self, *a: Any, **k: Any) -> str:
        raise AssertionError


def orphan_ctx(lib: Path, result: dict[str, Any]) -> tuple[ServiceContext, RecLLM]:
    llm = RecLLM(result)
    ctx = make_ctx(lib)
    ctx.llm = llm  # type: ignore[assignment]
    ctx.index.sync()
    return ctx, llm


def si_pdf(
    tmp_path: Path, name: str = "mmc1.pdf", text: str = "Supporting Information\nfor something"
) -> Path:
    return write_pdf(tmp_path / name, [text])


def test_orphan_auto_bind(small_lib_path: Path, tmp_path: Path) -> None:
    ctx, llm = orphan_ctx(
        small_lib_path,
        {
            "is_si": True,
            "candidate_title": "Copper-silver interface engineering",
            "confidence": "high",
        },
    )
    m = sp.identify_orphan(ctx, si_pdf(tmp_path), "job1")
    assert (m.action, m.reason) == ("bind", None)
    assert m.best == ("2022-AdvMater-Copper-Silver-Interface", 1.0)
    assert llm.tiers == ["extract"]


def test_orphan_mid_similarity_goes_to_review(small_lib_path: Path, tmp_path: Path) -> None:
    ctx, _ = orphan_ctx(
        small_lib_path,
        {
            "is_si": True,
            "candidate_title": "Layered oxide transport in epitaxial thin films",
            "confidence": "medium",
        },
    )
    m = sp.identify_orphan(ctx, si_pdf(tmp_path), None)
    assert (m.action, m.reason) == ("review", "ambiguous")
    assert m.best is not None and m.best[0] == "2021-Science-Layered-Oxide-Transport"
    assert 0.55 <= m.best[1] < 0.85


def test_orphan_two_near_identical_candidates_not_auto_bound(
    small_lib_path: Path, tmp_path: Path
) -> None:
    ctx, _ = orphan_ctx(
        small_lib_path,
        {
            "is_si": True,
            "candidate_title": "Hybrid membrane design for ion transport in aqueous systems",
            "confidence": "high",
        },
    )
    m = sp.identify_orphan(ctx, si_pdf(tmp_path), None)
    assert (m.action, m.reason) == ("review", "ambiguous")
    assert m.best is not None and m.best[1] >= 0.85
    assert [ck for ck, _ in m.alternatives] == ["2022-Nature-Hybrid-Membrane-Design-2"]


def test_orphan_no_match_and_not_si_and_empty_title(small_lib_path: Path, tmp_path: Path) -> None:
    ctx, _ = orphan_ctx(
        small_lib_path,
        {"is_si": True, "candidate_title": "Wholly unrelated astronomy", "confidence": "low"},
    )
    m = sp.identify_orphan(ctx, si_pdf(tmp_path), None)
    assert (m.action, m.reason, m.best) == ("review", "no_match", None)

    ctx2, _ = orphan_ctx(
        small_lib_path,
        {
            "is_si": False,
            "candidate_title": "Copper-silver interface engineering",
            "confidence": "high",
        },
    )
    m2 = sp.identify_orphan(ctx2, si_pdf(tmp_path, "other.pdf", "Different text one"), None)
    assert (m2.action, m2.reason) == ("review", "not_si")
    assert m2.best is not None  # 仍给出候选供审核参考

    ctx3, _ = orphan_ctx(
        small_lib_path, {"is_si": True, "candidate_title": "", "confidence": "low"}
    )
    m3 = sp.identify_orphan(ctx3, si_pdf(tmp_path, "third.pdf", "Different text two"), None)
    assert (m3.action, m3.reason) == ("review", "no_match")


def test_orphan_alternatives_capped_and_above_floor(small_lib_path: Path, tmp_path: Path) -> None:
    ctx, _ = orphan_ctx(
        small_lib_path,
        {"is_si": True, "candidate_title": "Hybrid membrane design", "confidence": "low"},
    )
    m = sp.identify_orphan(ctx, si_pdf(tmp_path), None)
    assert len(m.alternatives) <= 4
    assert all(score >= 0.55 for _, score in m.alternatives)


def test_orphan_result_cached_by_sha256(small_lib_path: Path, tmp_path: Path) -> None:
    ctx, llm = orphan_ctx(
        small_lib_path,
        {
            "is_si": True,
            "candidate_title": "Copper-silver interface engineering",
            "confidence": "high",
        },
    )
    src = si_pdf(tmp_path)
    first = sp.identify_orphan(ctx, src, None)
    renamed = tmp_path / "elsewhere" / "renamed-file.pdf"
    renamed.parent.mkdir()
    renamed.write_bytes(src.read_bytes())
    second = sp.identify_orphan(ctx, renamed, None)
    assert len(llm.users) == 1
    assert first == second
    model = ctx.library.config.llm.model_extract
    from papernest.core.library import sha256_file

    assert ctx.state.extract_cache_get(sha256_file(src), PROMPT_VERSION, model) is not None
    assert SiIdentification.model_validate(
        ctx.state.extract_cache_get(sha256_file(src), PROMPT_VERSION, model)
    ).is_si


def test_orphan_doc_unsupported_without_llm(small_lib_path: Path, tmp_path: Path) -> None:
    ctx, llm = orphan_ctx(small_lib_path, {"is_si": True})
    legacy = make_src(tmp_path, "supplementary.doc", b"legacy")
    m = sp.identify_orphan(ctx, legacy, None)
    assert (m.action, m.reason) == ("review", "unsupported_format")
    assert llm.users == []
    # 没有 LLM 时 .doc 也不报密钥错误：不需要 LLM
    plain = make_ctx(small_lib_path)
    assert sp.identify_orphan(plain, legacy, None).reason == "unsupported_format"


def test_orphan_requires_llm(small_lib_path: Path, tmp_path: Path) -> None:
    ctx = make_ctx(small_lib_path)
    with pytest.raises(PaperNestError) as ei:
        sp.identify_orphan(ctx, si_pdf(tmp_path), None)
    assert ei.value.code == ErrorCode.CREDENTIALS_MISSING


def test_orphan_scanned_pdf_has_no_text_no_llm_call(small_lib_path: Path, tmp_path: Path) -> None:
    ctx, llm = orphan_ctx(small_lib_path, {"is_si": True})
    scanned = write_pdf(tmp_path / "scan.pdf", [""])
    m = sp.identify_orphan(ctx, scanned, None)
    assert (m.action, m.reason) == ("review", "no_match")
    assert llm.users == []


def test_orphan_si_word_documents_text_extraction(small_lib_path: Path, tmp_path: Path) -> None:
    """Word 的 SI：.docx 取前 3000 字符喂给 LLM；.doc 不支持。"""
    ctx, llm = orphan_ctx(
        small_lib_path,
        {
            "is_si": True,
            "candidate_title": "Copper-silver interface engineering",
            "confidence": "high",
        },
    )
    path = tmp_path / "SI_data.docx"
    document = docx.Document()
    document.add_paragraph("Supplementary data for: Copper-silver interface engineering")
    document.add_paragraph("x" * 4000)
    document.add_paragraph("TAIL-MARKER-BEYOND-LIMIT")
    document.save(str(path))
    m = sp.identify_orphan(ctx, path, None)
    assert m.action == "bind"
    assert len(llm.users) == 1
    user = llm.users[0]
    assert "Copper-silver interface engineering" in user
    assert "TAIL-MARKER-BEYOND-LIMIT" not in user
    # 正文部分最多 3000 字符（加上固定的开头说明）
    assert len(user) < 3000 + 100
