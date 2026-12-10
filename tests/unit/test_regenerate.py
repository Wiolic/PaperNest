"""重生成笔记（规格 07 第 4 节）。样例全部来自 library_small 的临时副本，LLM 与 PDF 抽取用替身。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import httpx

from papernest.adapters.base import PdfText
from papernest.adapters.llm import OpenAICompatLLM
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.note_io import dump_note, read_note
from papernest.prompts import ingest_extract as P
from papernest.services.context import ServiceContext
from papernest.services.jobs import NullJob
from papernest.services.papers import PaperSelection
from papernest.services.regenerate import RegenParams, plan_regenerate, run_regenerate
from tests.helpers.fake_llm import FakeOpenAITransport

RUTH = "2021-JACS-Ruthenium-Acid-Stability"  # skimmed
READ = "2023-JACS-Nickel-Catalyst-Selective"  # read
QD = "2024-ACSNano-Quantum-Dot-Array"  # read，带 SI
UNREAD = "unknown-Nature-Perovskite-Stability-Study"

SECTION_IDS = [
    "summary",
    "problem_conclusion",
    "method_points",
    "key_results",
    "relevance",
    "caveats",
    "further_reading",
]
PROTECTED = [
    "citekey",
    "title",
    "authors",
    "year",
    "journal",
    "doi",
    "volume",
    "issue",
    "pages",
    "entry_type",
    "tags",
    "status",
    "rating",
    "related",
    "si_files",
    "added",
]


def good(**over: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "entry_type": "article",
        "title": "NEW TITLE SHOULD BE IGNORED",
        "authors": ["Someone Else"],
        "year": 1999,
        "journal": "Other Journal",
        "doi": "10.9999/ignored",
        "condensed_title": "Ignored-Title",
        "type": "computational",
        "tags": ["不该写入的标签"],
        "keywords": ["k1", "k2", "k3", "k4", "k5"],
        "methods": "新方法要点",
        "characterization": ["XPS", "in situ Raman", "Totally Novel Probe"],
        "system": "新体系",
        "sections": {sid: f"新内容-{sid}" for sid in SECTION_IDS},
    }
    d.update(over)
    return d


class StubPdf:
    """按文件名给文字；没登记的文件报错。"""

    def __init__(self, texts: dict[str, str]) -> None:
        self.texts = texts
        self.calls: list[str] = []

    def extract(
        self, path: Path, *, max_chars: int | None = None, max_pages: int | None = None
    ) -> PdfText:
        self.calls.append(path.name)
        if path.name not in self.texts:
            raise PaperNestError(ErrorCode.SOURCE_MISSING, f"stub 没有 {path.name}")
        t = self.texts[path.name]
        return PdfText(pages=[t], page_count=1, char_count=len(t), is_scanned=not t.strip())


class RecLLM:
    def __init__(self, replies: list[dict[str, Any] | Exception]) -> None:
        self.replies = list(replies)
        self.users: list[str] = []
        self.tiers: list[str] = []
        self.on_call: Any = None

    def complete_json(self, tier: Any, system: str, user: str, schema: Any, **kw: Any) -> Any:
        self.users.append(user)
        self.tiers.append(tier)
        if self.on_call:
            self.on_call()
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(r, Exception):
            raise r
        return schema.model_validate(r)

    def complete_text(self, *a: Any, **k: Any) -> str:
        raise AssertionError


def make(
    lib: Path, llm: Any, pdf: StubPdf | None = None, texts: dict[str, str] | None = None
) -> ServiceContext:
    ctx = ServiceContext.open(lib)
    ctx.llm = llm
    ctx.pdf_text = pdf or StubPdf({})
    for ck, t in (texts or {}).items():
        (lib / "text" / f"{ck}.txt").write_text(t, encoding="utf-8", newline="\n")
    return ctx


def sel(*cks: str) -> PaperSelection:
    return PaperSelection(citekeys=list(cks))


def note_bytes(ctx: ServiceContext, ck: str) -> bytes:
    return ctx.library.note_path(ck).read_bytes()


def run(ctx: ServiceContext, **kw: Any) -> Any:
    return run_regenerate(ctx, RegenParams(**kw), NullJob())


def test_regenerate_overwrites_extraction_fields_only(small_lib_path: Path) -> None:
    ctx = make(small_lib_path, RecLLM([good()]), texts={RUTH: "FULL TEXT"})
    old = read_note(ctx.library.note_path(RUTH), ctx.library.config.note.sections)
    # 给保护字段填上非默认值，确保逐字段比较有意义
    ctx.library.atomic_write(
        ctx.library.note_path(RUTH),
        dump_note(
            old.model_copy(
                update={
                    "paper": old.paper.model_copy(
                        update={"volume": "12", "issue": "3", "pages": "1-9", "related": [READ]}
                    )
                }
            )
        ),
    )
    old = read_note(ctx.library.note_path(RUTH), ctx.library.config.note.sections)
    res = run(ctx, selection=sel(RUTH))
    assert res.regenerated == [RUTH] and not res.errors
    new = read_note(ctx.library.note_path(RUTH), ctx.library.config.note.sections)
    for f in PROTECTED:  # R27 全部 + tags
        assert getattr(new.paper, f) == getattr(old.paper, f), f
    assert new.paper.keywords == ["k1", "k2", "k3", "k4", "k5"]
    assert new.paper.type == "computational"
    assert new.paper.methods == "新方法要点" and new.paper.system == "新体系"
    assert [s.content for s in new.sections] == [f"新内容-{s}" for s in SECTION_IDS]
    assert "in situ Raman" in new.paper.characterization
    assert new.paper.characterization_unmapped == ["Totally Novel Probe"]
    assert ctx.state.task_mark_get("regenerate", RUTH).outcome == "done"  # type: ignore[union-attr]


def test_unknown_characterization_enters_vocab_unreviewed(small_lib_path: Path) -> None:
    ctx = make(small_lib_path, RecLLM([good()]), texts={RUTH: "T"})
    res = run(ctx, selection=sel(RUTH))
    assert res.candidates_added == ["Totally Novel Probe"]
    new = read_note(ctx.library.note_path(RUTH), ctx.library.config.note.sections)
    assert "Totally Novel Probe" in new.paper.characterization_unmapped  # 笔记保留原文
    assert "Totally Novel Probe" in ctx.vocab.unreviewed_items()["characterization"]
    from papernest.core.vocab import Vocab

    disk = Vocab.load(small_lib_path / "vocab")
    assert "Totally Novel Probe" in disk.unreviewed_items()["characterization"]


def test_regenerate_rejects_incomplete_llm_output(small_lib_path: Path) -> None:
    """LLM 缺小节 / 小节为空：修正轮仍失败 → 该篇记 error，旧笔记逐字节不动。"""
    bad_missing = good()
    del bad_missing["sections"]["caveats"]
    bad_blank = good()
    bad_blank["sections"]["summary"] = "  "
    bad_type = good(keywords="not-a-list-of-5")
    for bad in (bad_missing, bad_blank, bad_type):
        lib_dir = small_lib_path
        tr = FakeOpenAITransport([json.dumps(bad, ensure_ascii=False)])  # 两轮都返回同一坏结果
        real = OpenAICompatLLM(
            __import__("papernest.core.models", fromlist=["LlmCfg"]).LlmCfg(
                base_url="https://x.example/v1"
            ),
            "sk-test",
            http_client=httpx.Client(transport=tr),
            sleep=lambda s: None,
        )
        ctx = make(lib_dir, real, texts={RUTH: "T"})
        before = note_bytes(ctx, RUTH)
        res = run(ctx, selection=sel(RUTH))
        assert not res.regenerated
        assert [e.citekey for e in res.errors] == [RUTH]
        assert res.errors[0].code == ErrorCode.LLM_OUTPUT_INVALID.value
        assert len(tr.bodies) == 2  # 一次 + 一轮修正
        assert note_bytes(ctx, RUTH) == before
        mark = ctx.state.task_mark_get("regenerate", RUTH)
        assert mark is not None and mark.outcome == "error"
        ctx.close()


def test_non_journal_answer_is_error(small_lib_path: Path) -> None:
    ctx = make(small_lib_path, RecLLM([{"entry_type": "other"}]), texts={RUTH: "T"})
    before = note_bytes(ctx, RUTH)
    res = run(ctx, selection=sel(RUTH))
    assert len(res.errors) == 1 and note_bytes(ctx, RUTH) == before


def test_regenerate_keeps_readable_export_fresh(small_lib_path: Path) -> None:
    """口径：可读导出不是真源（规格 07 第 6 节按需生成）。重生成后 exports/readable/<ck>.md
    若存在，只在结果里标记过期（stale_readable），不删不改；不存在则不列。"""
    readable = small_lib_path / "exports" / "readable"
    readable.mkdir(parents=True)
    (readable / f"{RUTH}.md").write_text("OLD READABLE", encoding="utf-8")
    ctx = make(small_lib_path, RecLLM([good()]), texts={RUTH: "T", UNREAD: "U"})
    res = run(ctx, selection=sel(RUTH, UNREAD))
    assert set(res.regenerated) == {RUTH, UNREAD}
    assert res.stale_readable == [RUTH]
    assert (readable / f"{RUTH}.md").read_text(encoding="utf-8") == "OLD READABLE"
    assert not (readable / f"{UNREAD}.md").exists()


def test_skip_read_unless_include_read(small_lib_path: Path) -> None:
    ctx = make(small_lib_path, RecLLM([good()]), texts={READ: "T"})
    plan = plan_regenerate(ctx, RegenParams(selection=sel(READ)))
    assert not plan.targets and [(s.citekey, s.reason) for s in plan.skipped] == [(READ, "read")]
    before = note_bytes(ctx, READ)
    res = run(ctx, selection=sel(READ))
    assert not res.regenerated and note_bytes(ctx, READ) == before
    plan2 = plan_regenerate(ctx, RegenParams(selection=sel(READ), include_read=True))
    assert [t.citekey for t in plan2.targets] == [READ]
    res2 = run(ctx, selection=sel(READ), include_read=True)
    assert res2.regenerated == [READ]
    assert ctx.library.config.llm.model_summarize  # 总结档
    assert ctx.llm is not None


def test_uses_summarize_tier_and_limit(small_lib_path: Path) -> None:
    llm = RecLLM([good()])
    ctx = make(small_lib_path, llm, texts={RUTH: "A", UNREAD: "B"})
    plan = plan_regenerate(ctx, RegenParams(selection=sel(RUTH, UNREAD), limit=1))
    assert len(plan.targets) == 1 and plan.not_considered == 1 and plan.llm_calls == 1
    res = run(ctx, selection=sel(RUTH, UNREAD), limit=1)
    assert len(res.regenerated) == 1 and res.llm_calls == 1 and llm.tiers == ["summarize"]


def test_no_text_and_no_main_file_skipped_in_plan(small_lib_path: Path) -> None:
    (small_lib_path / "papers" / f"{RUTH}.pdf").unlink()
    ctx = make(small_lib_path, RecLLM([good()]))
    plan = plan_regenerate(ctx, RegenParams(selection=sel(RUTH)))
    assert not plan.targets
    assert plan.skipped[0].reason == "no_text" and plan.skipped[0].detail == "无 text/"


def test_note_changed_by_user_midway(small_lib_path: Path) -> None:
    llm = RecLLM([good()])
    ctx = make(small_lib_path, llm, texts={RUTH: "T"})
    path = ctx.library.note_path(RUTH)

    def user_edits() -> None:
        path.write_bytes(path.read_bytes() + "\n用户手写的一行\n".encode())

    llm.on_call = user_edits
    res = run(ctx, selection=sel(RUTH))
    assert not res.regenerated
    assert [(s.citekey, s.reason) for s in res.skipped] == [(RUTH, "changed")]
    assert "用户手写的一行".encode() in path.read_bytes()
    assert "新内容-summary".encode() not in path.read_bytes()


def test_resume_skips_and_force_reruns(small_lib_path: Path) -> None:
    llm = RecLLM([good()])
    ctx = make(small_lib_path, llm, texts={RUTH: "T"})
    assert run(ctx, selection=sel(RUTH)).regenerated == [RUTH]
    plan = plan_regenerate(ctx, RegenParams(selection=sel(RUTH)))
    assert [(s.citekey, s.reason) for s in plan.skipped] == [(RUTH, "up_to_date")]
    res = run(ctx, selection=sel(RUTH))
    assert not res.regenerated and res.llm_calls == 0 and len(llm.users) == 1
    res2 = run(ctx, selection=sel(RUTH), force=True)
    assert res2.regenerated == [RUTH] and len(llm.users) == 2
    # 文字变了 → 哈希变 → 重跑
    (small_lib_path / "text" / f"{RUTH}.txt").write_text("T2", encoding="utf-8")
    assert run(ctx, selection=sel(RUTH)).regenerated == [RUTH]


def test_error_mark_does_not_skip(small_lib_path: Path) -> None:
    llm = RecLLM([PaperNestError(ErrorCode.LLM_OUTPUT_INVALID, "坏"), good()])
    ctx = make(small_lib_path, llm, texts={RUTH: "T"})
    assert len(run(ctx, selection=sel(RUTH)).errors) == 1
    assert run(ctx, selection=sel(RUTH)).regenerated == [RUTH]


def test_with_si_appends_si_sections(small_lib_path: Path) -> None:
    pdf = StubPdf({f"{QD}_SI.pdf": "SI ENCUT 520 eV", f"{QD}_SI2.docx": "SI2 text"})
    llm = RecLLM([good()])
    ctx = make(small_lib_path, llm, pdf, texts={QD: "MAIN"})
    run(ctx, selection=sel(QD), include_read=True)
    assert "===== 补充材料 1：" in llm.users[0] and "ENCUT 520 eV" in llm.users[0]
    assert "补充材料 2" in llm.users[0]
    llm2 = RecLLM([good()])
    ctx2 = make(small_lib_path, llm2, pdf)
    run(ctx2, selection=sel(QD), include_read=True, with_si=False, force=True)
    assert "补充材料" not in llm2.users[0]


def test_missing_text_reextracted_from_pdf_and_written_back(small_lib_path: Path) -> None:
    pdf = StubPdf({f"{RUTH}.pdf": "TEXT FROM PDF"})
    llm = RecLLM([good()])
    ctx = make(small_lib_path, llm, pdf)
    plan = plan_regenerate(ctx, RegenParams(selection=sel(RUTH)))
    assert plan.targets[0].text_source == "pdf"
    res = run(ctx, selection=sel(RUTH))
    assert res.regenerated == [RUTH] and res.text_restored == [RUTH]
    assert "TEXT FROM PDF" in llm.users[0]
    cached = (small_lib_path / "text" / f"{RUTH}.txt").read_text(encoding="utf-8")
    assert cached == "TEXT FROM PDF"


def test_scanned_pdf_without_text_is_skipped(small_lib_path: Path) -> None:
    ctx = make(small_lib_path, RecLLM([good()]), StubPdf({f"{RUTH}.pdf": ""}))
    res = run(ctx, selection=sel(RUTH))
    assert [(s.citekey, s.reason) for s in res.skipped] == [(RUTH, "no_text")]
    assert not (small_lib_path / "text" / f"{RUTH}.txt").exists()


def test_user_sections_and_hash_stable(small_lib_path: Path) -> None:
    """用户手写的额外小节原样保留在末尾。"""
    ctx = make(small_lib_path, RecLLM([good()]), texts={RUTH: "T"})
    p = ctx.library.note_path(RUTH)
    p.write_bytes(p.read_bytes() + "\n## 我的补充\n手写内容\n".encode())
    run(ctx, selection=sel(RUTH))
    new = read_note(p, ctx.library.config.note.sections)
    assert new.sections[-1].heading == "我的补充" and "手写内容" in new.sections[-1].content
    assert hashlib.sha256(p.read_bytes()).hexdigest()
    assert P.PROMPT_VERSION


def test_regenerate_keeps_research_note(small_lib_path: Path) -> None:
    """研究笔记归用户所有：重生成既不改写也不挪动，其他小节照常被覆盖（10c 第 2.1 节）。"""
    from papernest.core.note_io import RESEARCH_NOTE_HEADING, research_note_text
    from papernest.services.paper_edit import PaperEdit, apply_edit_paper

    ctx = make(small_lib_path, RecLLM([good()]), texts={RUTH: "FULL TEXT"})
    mine = "我自己的想法。\n\n- 要点一\n- 要点二"
    apply_edit_paper(ctx, RUTH, PaperEdit(research_note=mine))
    p = ctx.library.note_path(RUTH)
    # 研究笔记后面还有别的用户节
    p.write_bytes(p.read_bytes() + "\n## 我的补充\n手写内容\n".encode())
    before = read_note(p, ctx.library.config.note.sections)
    order_before = [s.heading for s in before.sections if s.id is None]

    res = run(ctx, selection=sel(RUTH))
    assert res.regenerated == [RUTH] and not res.errors
    new = read_note(p, ctx.library.config.note.sections)
    assert research_note_text(new) == mine
    assert [s.heading for s in new.sections if s.id is None] == order_before  # 位置不变
    assert [s.content for s in new.sections if s.id is not None] == [
        f"新内容-{s}" for s in SECTION_IDS
    ]
    assert ctx.index.get(RUTH).has_research_note  # type: ignore[union-attr]
    assert RESEARCH_NOTE_HEADING in [s.heading for s in new.sections]
