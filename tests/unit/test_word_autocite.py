"""自动建议引用位置（规格 10 第 6 节）：FakeWord + 替身 LLM，不连 Word、不触网。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.context import ServiceContext
from papernest.services.jobs import NullJob, get_kind, run_foreground
from papernest.services.papers import PaperSelection
from papernest.services.word import _lock as lock_mod
from papernest.services.word.autocite import (
    AutociteChoice,
    AutociteParams,
    AutociteResult,
    apply_autocite,
    body_paragraphs,
    build_blocks,
    estimate_autocite,
    prepare_autocite,
    run_autocite,
)
from papernest.services.word.port import CITE_PREFIX, OBJECT_MARK, ParagraphText
from papernest.services.word.store import parse
from tests.fakes.word import FakeDoc, FakeWord, Para, cite
from tests.unit.test_citations import CK1, CK2, CK3, StubLLM, verdicts

S1 = "Ruthenium oxide catalysts are stable in acid media over long periods."
S2 = "Their activity depends strongly on the surface structure of the oxide."
S3 = "Membrane conductivity reaches 0.12 S cm-1 at 80 C in the tested cell."
P_BODY = f"{S1} {S2} Zebrafish models were not used in this particular study."
SEL = PaperSelection(citekeys=[CK1, CK2, CK3])


def seg(*texts: str, keyword: str = "ruthenium") -> dict[str, Any]:
    return {
        "claims": [{"text": t, "needs_citation": True, "keyword_regex": keyword} for t in texts]
    }


@pytest.fixture
def lib(small_lib_path: Path) -> Path:
    for note in sorted((small_lib_path / "notes").glob("*.md")):
        with note.open("a", encoding="utf-8", newline="\n") as f:
            f.write(f"\n## 方法要点\nMETHOD-{note.stem}。\n\n## 关键图表与数据\nruthenium 数据。\n")
    return small_lib_path


def _ctx(lib: Path, llm: StubLLM, word: FakeWord) -> ServiceContext:
    ctx = ServiceContext.open(lib)
    ctx.llm = llm  # type: ignore[assignment]
    ctx.word = lambda: word
    return ctx


def _doc(*paras: Any, name: str = "论文.docx") -> tuple[FakeDoc, FakeWord]:
    doc = FakeDoc(name, list(paras))
    return doc, FakeWord([doc])


def _main_doc() -> tuple[FakeDoc, FakeWord]:
    return _doc(
        Para(["Introduction"], "标题 1"),
        P_BODY,  # 1
        "Too short.",  # 2
        Para(
            ["A table cell paragraph that is certainly longer than forty characters."],
            in_table=True,
        ),
        f"The membrane section follows. {S3}",  # 4
        Para(["References"], "标题 1"),  # 5
        "Smith, J. Ruthenium acid stability. J. Am. Chem. Soc. 2021, 143, 1-10, long entry.",
    )


def _run(ctx: ServiceContext, **params: Any) -> AutociteResult:
    rec = run_foreground(
        ctx, "word_autocite", {"selection": SEL.model_dump(), **params}, console=False
    )
    assert rec.status == "succeeded", rec.error
    assert rec.result is not None
    return AutociteResult.model_validate(rec.result)


def _job(ctx: ServiceContext, **params: Any) -> str:
    rec = run_foreground(
        ctx, "word_autocite", {"selection": SEL.model_dump(), **params}, console=False
    )
    assert rec.status == "succeeded", rec.error
    return rec.id


# ---- 取正文 / 分块 ----


def _p(i: int, text: str, style: str = "正文", table: bool = False) -> ParagraphText:
    return ParagraphText(index=i, text=text, style_name=style, in_table=table)


def test_body_paragraphs_skips_short_heading_table_refs_and_bib_control() -> None:
    long = "x" * 50
    paras = [
        _p(0, "Intro", "标题 1"),
        _p(1, long),
        _p(2, "short"),
        _p(3, "", "正文"),
        _p(4, long, table=True),
        _p(5, long, "Heading 2"),
        _p(6, long),
        _p(7, "  参考文献 ", "标题 1"),
        _p(8, long),  # 参考文献部分
        _p(9, "Appendix", "标题 1"),  # 同级标题：参考文献部分结束
        _p(10, long),
        _p(11, long, "书目"),
        _p(12, long),  # 在参考文献表控件范围内
        _p(13, f"{long}{OBJECT_MARK}"),
    ]
    body, skipped = body_paragraphs(paras, [(12, 12)], "References")
    assert [p.index for p in body] == [1, 6, 10, 13]
    assert skipped == 9  # 非空被跳过：0,2,4,5,7,8,9,11,12


def test_ref_heading_by_config_name_and_plain_style_runs_to_next_heading() -> None:
    long = "y" * 50
    paras = [_p(0, long), _p(1, "Literatur"), _p(2, long), _p(3, "Next", "标题 2"), _p(4, long)]
    body, _ = body_paragraphs(paras, [], "Literatur")
    assert [p.index for p in body] == [0, 4]
    paras = [
        _p(0, long),
        _p(1, "Bibliography", "标题 2"),
        _p(2, long),
        _p(3, "Sub", "标题 3"),
        _p(4, long),
    ]
    body, _ = body_paragraphs(paras, [], "References")
    assert [p.index for p in body] == [0]  # 子标题（更深级）不结束参考文献部分


def test_blocks_at_most_6000_chars_with_markers_single_long_paragraph_alone() -> None:
    paras = [_p(i, "a" * 2000) for i in range(5)] + [_p(5, "b" * 7000), _p(6, "c" * 100)]
    blocks = build_blocks(paras)
    assert [[p.index for p in b.paragraphs] for b in blocks] == [[0, 1], [2, 3], [4], [5], [6]]
    assert all(len(b.text) <= 6000 for b in blocks if len(b.paragraphs) > 1)
    assert blocks[0].text.startswith("【P0】") and "\n\n【P1】" in blocks[0].text


# ---- run_autocite ----


class LockCheckLLM(StubLLM):
    """LLM 调用期间不得持有 Word 锁。"""

    def complete_json(self, *a: Any, **k: Any) -> Any:
        assert not lock_mod.WORD_LOCK.locked()
        return super().complete_json(*a, **k)


def test_run_marks_located_cited_unlocated_and_default_keys(lib: Path) -> None:
    # 在第 4 段 S3 句末（句号之后）已有一处引用
    doc2, word = _doc(
        Para(["Introduction"], "标题 1"),
        P_BODY,
        Para([f"The membrane section follows. {S3[:-1]}", cite("aaaaaaaaaaaa", "[1]"), "."]),
    )
    claims = seg(S1, S3, "A claim that appears nowhere in this document at all, honestly.")
    llm = LockCheckLLM(segment=claims, judge=verdicts({CK2: "support", CK1: "contradict"}))
    ctx = _ctx(lib, llm, word)
    res = _run(ctx)
    a, b, c = res.suggestions
    assert (a.para_index, a.sentence, a.located, a.already_cited) == (1, S1, True, False)
    assert a.anchor is not None and a.anchor.endswith("long periods")
    assert [j.citekey for j in a.support] == [CK2] and a.default_keys == [CK2]
    assert [j.citekey for j in a.contradict] == [CK1]
    assert b.para_index == 2 and b.already_cited and b.located
    assert not c.located and c.para_index == -1 and c.anchor is None
    assert res.doc_key == doc2.info.key and len(res.doc_fingerprint) == 64
    # 只读：没写过文档、没有撤销记录；P07 收到的是带标记、不含控件占位的文字
    assert doc2.calls == [] and doc2.undo_records == []
    assert "【P1】" in llm.seg_users[0] and OBJECT_MARK not in llm.seg_users[0]
    assert get_kind("word_autocite").resumable is False


def test_run_no_support_gives_empty_default_and_not_needed_claim_listed(lib: Path) -> None:
    _, word = _doc(P_BODY)
    segment = {
        "claims": [
            {"text": S1, "needs_citation": True, "keyword_regex": "ruthenium"},
            {"text": S2, "needs_citation": False, "reason_if_not": "常识"},
        ]
    }
    ctx = _ctx(lib, StubLLM(segment=segment, judge=verdicts({})), word)
    a, b = _run(ctx).suggestions
    assert a.default_keys == [] and a.support == []
    assert not b.needs_citation and b.reason_if_not == "常识" and b.located and b.sentence == S2


def test_run_ambiguous_anchor_is_unlocated(lib: Path) -> None:
    same = "Identical closing words of a sentence that repeats, " + "z" * 220 + " end"
    _, word = _doc(f"{same}. {same}.")
    ctx = _ctx(lib, StubLLM(segment=seg(same), judge=verdicts({})), word)
    (s,) = _run(ctx).suggestions
    assert s.para_index == 0 and not s.located and s.anchor is None


def test_run_skipped_paragraphs_and_scope_selection(lib: Path) -> None:
    doc, word = _main_doc()
    ctx = _ctx(lib, StubLLM(segment=seg(S1), judge=verdicts({})), word)
    res = _run(ctx)
    assert res.skipped_paragraphs >= 4  # 标题×2、短段、表格、参考文献条目
    # selection：没有选中文字 → invalid_argument；选中后只分析光标所在段
    rec = run_foreground(ctx, "word_autocite", {"scope": "selection"}, console=False)
    assert rec.status == "failed" and rec.error is not None
    assert rec.error["code"] == ErrorCode.INVALID_ARGUMENT.value
    doc.set_cursor(1, 0, select=5)
    res = _run(ctx, scope="selection")
    assert len(res.suggestions) == 1 and res.suggestions[0].para_index == 1


def test_run_requires_llm_and_cancel_before_any_call(lib: Path) -> None:
    _, word = _doc(P_BODY)
    ctx = _ctx(lib, StubLLM(), word)
    ctx.llm = None
    with pytest.raises(PaperNestError):
        run_autocite(ctx, AutociteParams(), NullJob())


# ---- 估算与确认 ----


def _many_paras(n: int) -> list[str]:
    return [f"{i} " + "word " * 900 for i in range(n)]  # 每段约 4500 字符 → 每块 1 段


def test_estimate_formula_and_confirmation_required(lib: Path) -> None:
    _, word = _doc(*_many_paras(3))
    llm = StubLLM(segment=seg(S1), judge=verdicts({}))
    ctx = _ctx(lib, llm, word)
    est = estimate_autocite(ctx, AutociteParams(selection=SEL))
    # 3 块：3 + 3×5×⌈30/10⌉ = 48
    assert (est.paragraphs, est.chunks, est.estimated_calls_max) == (3, 3, 48)
    assert est.needs_confirmation and est.characters > 13000 and est.selected_papers == 3
    est10 = estimate_autocite(ctx, AutociteParams(selection=SEL, max_candidates=10))
    assert est10.estimated_calls_max == 3 + 15
    with pytest.raises(PaperNestError) as e:
        prepare_autocite(ctx, AutociteParams(selection=SEL))
    assert e.value.code == ErrorCode.CONFIRMATION_REQUIRED
    assert e.value.details["estimated_calls"] == 48
    assert prepare_autocite(ctx, AutociteParams(selection=SEL, confirm=True)).chunks == 3
    # 任务本身也守住关口：未确认不会有任何 LLM 调用
    rec = run_foreground(ctx, "word_autocite", {"selection": SEL.model_dump()}, console=False)
    assert rec.status == "failed" and rec.error is not None
    assert rec.error["code"] == ErrorCode.CONFIRMATION_REQUIRED.value
    assert llm.seg_users == []


def test_small_document_needs_no_confirmation(lib: Path) -> None:
    _, word = _main_doc()
    ctx = _ctx(lib, StubLLM(), word)
    est = estimate_autocite(ctx, AutociteParams(selection=SEL))
    assert est.chunks == 1 and est.estimated_calls_max == 16 and not est.needs_confirmation


# ---- apply ----


def _apply_env(lib: Path, **kw: Any) -> tuple[ServiceContext, FakeDoc, FakeWord, str]:
    doc, word = _doc(
        Para(["Introduction"], "标题 1"),
        P_BODY,
        f"The membrane section follows. {S3}",
    )
    llm = StubLLM(segment=seg(S1, S2, S3), judge=verdicts({CK1: "support"}))
    ctx = _ctx(lib, llm, word)
    return ctx, doc, word, _job(ctx, **kw)


def _sids(ctx: ServiceContext, job_id: str) -> list[str]:
    rec = ctx.state.job_get(job_id)
    assert rec is not None and rec.result is not None
    return [s["sid"] for s in rec.result["suggestions"]]


def test_apply_inserts_before_punct_one_undo_one_refresh(lib: Path) -> None:
    ctx, doc, _, job_id = _apply_env(lib)
    s1, s2, s3 = _sids(ctx, job_id)
    res = apply_autocite(
        ctx,
        None,
        job_id,
        [AutociteChoice(sid=s1, citekeys=[CK1]), AutociteChoice(sid=s3, citekeys=[CK1, CK2])],
    )
    assert res.inserted == [s1, s3] and res.not_located == [] and res.refresh is not None
    assert len(doc.undo_records) == 1 and doc.writes_outside_undo == []
    assert doc.calls.count("create_bibliography_at_end") == 1  # 刷新只做一次
    c1, c2 = [c for c in doc.cite_controls()]
    t1, t2 = doc.para_text(1), doc.para_text(2)
    assert f"long periods{c1.text}." in t1 and f"in the tested cell{c2.text}." in t2
    assert S2 in t1  # 没选的句子不动
    assert res.refresh.citations == 2 and res.refresh.references == 2
    store = parse(doc.parts[0])
    assert sorted(c.keys for c in store.cites) == sorted([(CK1,), (CK1, CK2)])
    assert ctx.state.get_word_cite(c1.tag[len(CITE_PREFIX) :]) is not None


def test_apply_after_punct_follows_config(lib: Path) -> None:
    ctx, doc, _, job_id = _apply_env(lib)
    ctx.library.config.word.cite_position = "after_punct"
    s1, *_ = _sids(ctx, job_id)
    res = apply_autocite(ctx, None, job_id, [AutociteChoice(sid=s1, citekeys=[CK1])])
    assert res.inserted == [s1]
    (c,) = doc.cite_controls()
    assert f"long periods.{c.text} Their" in doc.para_text(1)


def test_apply_two_sentences_same_paragraph_each_in_right_place(lib: Path) -> None:
    ctx, doc, _, job_id = _apply_env(lib)
    s1, s2, _ = _sids(ctx, job_id)
    res = apply_autocite(
        ctx,
        None,
        job_id,
        [AutociteChoice(sid=s1, citekeys=[CK1]), AutociteChoice(sid=s2, citekeys=[CK2])],
    )
    assert res.inserted == [s1, s2]
    ctls = doc.cite_controls()
    t = doc.para_text(1)
    assert t.index("long periods") < t.index(ctls[0].text) < t.index("surface structure")
    assert t.index("of the oxide") < t.index(ctls[1].text, t.index("of the oxide"))


def test_apply_relocates_after_paragraph_edits_and_lists_missing(lib: Path) -> None:
    ctx, doc, _, job_id = _apply_env(lib)
    s1, s2, s3 = _sids(ctx, job_id)
    # 用户在建议之后：前面加了 2 段、删掉了 S3 所在句
    doc._blocks[1:1] = [  # type: ignore[attr-defined]
        type(doc._blocks[1])(list("inserted paragraph one"), "正文"),  # type: ignore[attr-defined]
        type(doc._blocks[1])(list("inserted paragraph two"), "正文"),  # type: ignore[attr-defined]
    ]
    doc._blocks[-1].items = list("The membrane section follows. Rewritten text.")  # type: ignore[attr-defined]
    res = apply_autocite(
        ctx,
        None,
        job_id,
        [AutociteChoice(sid=s1, citekeys=[CK1]), AutociteChoice(sid=s3, citekeys=[CK1])],
    )
    assert res.inserted == [s1]
    assert [n.sid for n in res.not_located] == [s3] and res.not_located[0].sentence == S3
    assert any("改动过" in w for w in res.warnings)
    assert "long periods" in doc.para_text(3) and doc.cite_controls()


def test_apply_merges_into_control_already_at_sentence_end(lib: Path) -> None:
    doc, word = _doc(
        Para(["Introduction"], "标题 1"),
        Para([S1[:-1], cite("bbbbbbbbbbbb", "[1]"), ". ", S2]),
        Para([f"The membrane section follows. {S3}"]),
    )
    ctx = _ctx(lib, StubLLM(segment=seg(S1), judge=verdicts({})), word)
    ctx.state.add_word_cite("bbbbbbbbbbbb", [CK2])
    job_id = _job(ctx)
    (s,) = _sids(ctx, job_id)
    res = apply_autocite(ctx, None, job_id, [AutociteChoice(sid=s, citekeys=[CK1])])
    assert res.inserted == [s]
    (c,) = doc.cite_controls()  # 合并：仍只有一处引用控件，旧 id 不再出现
    assert c.tag != CITE_PREFIX + "bbbbbbbbbbbb"
    keys = [e.keys for e in parse(doc.parts[0]).cites]
    assert keys == [(CK2, CK1)]
    assert (
        doc.calls.count("replace_control") == 1 and "insert_control_after_anchor" not in doc.calls
    )


def test_apply_merges_into_control_after_punct(lib: Path) -> None:
    doc, word = _doc(
        Para(["Introduction"], "标题 1"),
        Para([S1, cite("cccccccccccc", "[2]"), " ", S2]),
    )
    ctx = _ctx(lib, StubLLM(segment=seg(S1), judge=verdicts({})), word)
    ctx.state.add_word_cite("cccccccccccc", [CK3])
    job_id = _job(ctx)
    (s,) = _sids(ctx, job_id)
    res = apply_autocite(ctx, None, job_id, [AutociteChoice(sid=s, citekeys=[CK1])])
    assert res.inserted == [s] and len(doc.cite_controls()) == 1
    assert [e.keys for e in parse(doc.parts[0]).cites] == [(CK3, CK1)]


def test_apply_validation_errors(lib: Path) -> None:
    ctx, doc, word, job_id = _apply_env(lib)
    s1, *_ = _sids(ctx, job_id)

    def err(job: str, choices: list[AutociteChoice], d: str | None = None) -> PaperNestError:
        with pytest.raises(PaperNestError) as e:
            apply_autocite(ctx, d, job, choices)
        return e.value

    ok = [AutociteChoice(sid=s1, citekeys=[CK1])]
    assert err("nope", ok).code == ErrorCode.JOB_NOT_FOUND
    assert (
        err(job_id, [AutociteChoice(sid="zz", citekeys=[CK1])]).code == ErrorCode.INVALID_ARGUMENT
    )
    assert err(job_id, [AutociteChoice(sid=s1, citekeys=[])]).code == ErrorCode.INVALID_ARGUMENT
    e = err(job_id, [AutociteChoice(sid=s1, citekeys=["no-such-key"])])
    assert e.code == ErrorCode.CITEKEY_NOT_FOUND and e.details["missing"] == ["no-such-key"]
    # 任务种类不对 / 没成功
    other = ctx.state.job_create("cite", {"text": "x"})
    assert err(other.id, ok).code == ErrorCode.INVALID_ARGUMENT
    running = ctx.state.job_create("word_autocite", {})
    assert err(running.id, ok).code == ErrorCode.INVALID_ARGUMENT
    # 文档 key 不符
    other_doc = FakeDoc("另一份.docx", [P_BODY])
    word.add(other_doc)
    assert err(job_id, ok, "另一份.docx").code == ErrorCode.INVALID_ARGUMENT
    assert doc.calls == [] and other_doc.calls == []  # 校验失败不写任何东西


def test_apply_takes_word_lock_and_rejects_protected(lib: Path) -> None:
    ctx, doc, _, job_id = _apply_env(lib)
    s1, *_ = _sids(ctx, job_id)
    doc.info.protected = True
    with pytest.raises(PaperNestError) as e:
        apply_autocite(ctx, None, job_id, [AutociteChoice(sid=s1, citekeys=[CK1])])
    assert e.value.code == ErrorCode.WORD_UNAVAILABLE and e.value.details["reason"] == "protected"
    doc.info.protected = False
    held = lock_mod.WORD_LOCK.acquire()
    try:
        assert held
        with pytest.raises(PaperNestError) as e2:
            lock_mod.LOCK_TIMEOUT, old = 0.05, lock_mod.LOCK_TIMEOUT
            try:
                apply_autocite(ctx, None, job_id, [AutociteChoice(sid=s1, citekeys=[CK1])])
            finally:
                lock_mod.LOCK_TIMEOUT = old
        assert e2.value.code == ErrorCode.LOCKED
    finally:
        lock_mod.WORD_LOCK.release()


def test_word_locate_sentence_over_255_chars_inserts_at_end(lib: Path) -> None:
    """长句（>255 字符）：建议里的锚点 ≤200，FakeDoc 端口收到的查找串也不超长，仍插在句末。"""
    long_sentence = (
        "Ruthenium " + " ".join(f"step{i}" for i in range(70)) + " ends with a stable tail"
    )
    assert len(long_sentence) > 255
    doc, word = _doc(
        f"Lead-in sentence for the paragraph. {long_sentence}. Closing sentence follows."
    )
    ctx = _ctx(lib, StubLLM(segment=seg(long_sentence), judge=verdicts({CK1: "support"})), word)
    job_id = _job(ctx)
    (s,) = _sids(ctx, job_id)
    rec = ctx.state.job_get(job_id)
    assert rec is not None and rec.result is not None
    sugg = rec.result["suggestions"][0]
    assert sugg["located"] and 0 < len(sugg["anchor"]) <= 200
    res = apply_autocite(ctx, None, job_id, [AutociteChoice(sid=s, citekeys=[CK1])])
    assert res.inserted == [s]
    (c,) = doc.cite_controls()
    assert f"a stable tail{c.text}. Closing" in doc.para_text(0)


# ---- 结构化判断（LEGACY_MAP：test_word_auto_cite_parses_structured_verdicts） ----


def test_word_auto_cite_parses_structured_verdicts(lib: Path) -> None:
    """新口径：判断走 JSON + schema。多返回一条、缺一条、标题含 `[` `*` 都不丢判断，也不崩。"""

    def judge(batch: list[str]) -> dict[str, Any]:
        items = [
            {
                "citekey": ck,
                "title": "[1] **Bold** *title*\n[2]",
                "verdict": "support" if i == 0 else "contradict",
                "reason": "含 [方括号] 与 *星号* 的理由",
            }
            for i, ck in enumerate(batch[:-1])  # 缺最后一条
        ]
        items.append(dict(items[0]))  # 多一条重复的
        return {"judgments": items}

    _, word = _doc(P_BODY)
    ctx = _ctx(lib, StubLLM(segment=seg(S1), judge=judge), word)
    (s,) = _run(ctx).suggestions
    assert len(s.support) == 1 and len(s.contradict) == 1  # 重复的忽略、缺的补 unclear（不列入）
    assert s.default_keys == [s.support[0].citekey]
    assert "[" in s.support[0].reason and "*" in s.support[0].reason
    # 标题以库里为准，不受模型返回的 `[`/`*` 影响
    assert s.support[0].title and "[" not in s.support[0].title


def test_apply_choice_for_not_located_suggestion_is_listed_not_inserted(lib: Path) -> None:
    doc, word = _doc(P_BODY)
    ctx = _ctx(
        lib,
        StubLLM(segment=seg("Nothing like this sentence exists in the doc."), judge=verdicts({})),
        word,
    )
    job_id = _job(ctx)
    (s,) = _sids(ctx, job_id)
    res = apply_autocite(ctx, None, job_id, [AutociteChoice(sid=s, citekeys=[CK1])])
    assert res.inserted == [] and [n.sid for n in res.not_located] == [s]
    assert res.refresh is None and doc.calls == [] and doc.undo_records == []


def test_word_autocite_job_kind_listed_in_job_kinds() -> None:
    from papernest.services.job_kinds import JOB_KIND_NAMES, ensure_registered

    ensure_registered()
    assert "word_autocite" in JOB_KIND_NAMES and get_kind("word_autocite").name == "word_autocite"
