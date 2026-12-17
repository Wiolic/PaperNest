"""选中文字引文献（规格 10g）：FakeWord + 替身 LLM，不连 Word、不触网。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.citations import ClaimResult, Judged
from papernest.services.context import ServiceContext
from papernest.services.jobs import get_kind, run_foreground
from papernest.services.papers import PaperSelection
from papernest.services.word import selcite
from papernest.services.word.port import CITE_PREFIX, OBJECT_MARK
from papernest.services.word.selcite import (
    SelCiteParams,
    SelCiteResult,
    SelCiteTarget,
    apply_cite_selection,
    apply_cite_selection_parts,
    read_selection_target,
)
from papernest.services.word.store import parse
from tests.fakes.word import FakeDoc, FakeWord, Para, cite
from tests.unit.test_citations import CK1, CK2, CK3, StubLLM, verdicts
from tests.unit.test_word_autocite import P_BODY, S1, S2, S3, SEL, LockCheckLLM, seg

__all__ = ["lib"]
from tests.unit.test_word_autocite import lib as lib  # noqa: E402  复用同一份带检索词的库


def _ctx(lib: Path, llm: StubLLM, word: FakeWord) -> ServiceContext:
    ctx = ServiceContext.open(lib)
    ctx.llm = llm  # type: ignore[assignment]
    ctx.word = lambda: word
    return ctx


def _doc(*paras: Any, name: str = "论文.docx") -> tuple[FakeDoc, FakeWord]:
    doc = FakeDoc(name, list(paras))
    return doc, FakeWord([doc])


def _basic() -> tuple[FakeDoc, FakeWord]:
    return _doc(
        Para(["Introduction"], "标题 1"),  # 0
        P_BODY,  # 1
        f"The membrane section follows. {S3}",  # 2
    )


def _ctx_for(lib: Path, word: FakeWord, llm: StubLLM | None = None) -> ServiceContext:
    return _ctx(lib, llm or StubLLM(segment=seg(S1), judge=verdicts({CK1: "support"})), word)


def _invalid(ctx: ServiceContext, contains: str) -> None:
    with pytest.raises(PaperNestError) as e:
        read_selection_target(ctx, None)
    assert e.value.code == ErrorCode.INVALID_ARGUMENT and contains in e.value.message


# ---- read_selection_target ----


def test_read_whole_sentence_selection(lib: Path) -> None:
    doc, word = _basic()
    doc.set_cursor(1, 0, select=len(S1))
    t = read_selection_target(_ctx_for(lib, word), None)
    assert (t.para_index, t.sentence, t.document) == (1, S1, "论文.docx")
    assert t.anchor is not None and t.anchor.endswith("long periods") and not t.already_cited
    assert t.doc_key == doc.info.key and len(t.para_fingerprint) == 64
    assert doc.calls == [] and doc.undo_records == []  # 只读


def test_read_half_sentence_uses_selected_text_but_sentence_end_anchor(lib: Path) -> None:
    doc, word = _basic()
    doc.set_cursor(1, 0, select=30)
    t = read_selection_target(_ctx_for(lib, word), None)
    assert t.sentence == S1[:30].strip()
    assert t.anchor is not None and t.anchor.endswith("long periods")


def test_read_caret_in_sentence_takes_that_sentence(lib: Path) -> None:
    doc, word = _basic()
    doc.set_cursor(1, len(S1) + 10)  # 第二句中间，没有选区
    t = read_selection_target(_ctx_for(lib, word), None)
    assert t.sentence == S2
    assert t.anchor is not None and t.anchor.endswith("surface structure of the oxide")


def test_read_caret_sentence_may_differ_from_locate_split(lib: Path) -> None:
    doc, word = _basic()
    doc.set_cursor(1, 5)
    doc.caret_sentence_override = f"  {S1}{OBJECT_MARK} "  # Word 划的句子带占位与空白
    t = read_selection_target(_ctx_for(lib, word), None)
    assert t.sentence == S1 and t.anchor is not None


def test_read_cross_paragraph_rejected(lib: Path) -> None:
    doc, word = _basic()
    doc.set_cursor(1, 0, select=len(S1))
    doc.multi_paragraph_selection = True
    _invalid(_ctx_for(lib, word), "跨段")


def test_read_too_short_and_too_long(lib: Path) -> None:
    doc, word = _doc(P_BODY, "x" * 700)
    ctx = _ctx_for(lib, word)
    doc.set_cursor(0, 0, select=7)
    _invalid(ctx, "太短")
    doc.set_cursor(1, 0, select=601)
    _invalid(ctx, "太长")
    doc.set_cursor(1, 0, select=600)  # 恰好 600 字不拒绝
    assert len(read_selection_target(ctx, None).sentence) == 600


def test_read_rejects_table_heading_references_and_bibliography_style(lib: Path) -> None:
    long = "A sentence that is long enough to be selected for the test."
    doc, word = _doc(
        Para([long], in_table=True),  # 0
        Para([long], "标题 1"),  # 1
        Para(["References"], "标题 1"),  # 2
        Para([long]),  # 3 参考文献部分
        Para([long], "书目"),  # 4
    )
    ctx = _ctx_for(lib, word)
    for i, text in [(0, "表格"), (1, "标题"), (3, "参考文献"), (4, "参考文献")]:
        doc.set_cursor(i, 0, select=len(long))
        _invalid(ctx, text)


def test_read_selection_outside_main_text_rejected(lib: Path) -> None:
    doc, word = _basic()
    sel = doc.selection().model_copy(update={"para_index": -1})
    doc.selection = lambda: sel  # type: ignore[method-assign]
    _invalid(_ctx_for(lib, word), "正文")


def test_read_repeated_sentence_gives_no_anchor(lib: Path) -> None:
    doc, word = _doc(f"{S1} {S1}")
    doc.set_cursor(0, 0, select=len(S1))
    t = read_selection_target(_ctx_for(lib, word), None)
    assert t.sentence == S1 and t.anchor is None


def test_read_sentence_with_citation_at_end_is_already_cited(lib: Path) -> None:
    doc, word = _doc(Para([f"{S3[:-1]}", cite("aaaaaaaaaaaa", "[1]"), "."]))
    doc.set_cursor(0, 0, select=len(S3) - 1)
    t = read_selection_target(_ctx_for(lib, word), None)
    assert t.already_cited and t.anchor is not None and t.anchor.endswith(OBJECT_MARK)


def test_read_releases_word_lock(lib: Path) -> None:
    from papernest.services.word import _lock as lock_mod

    doc, word = _basic()
    doc.set_cursor(1, 0, select=len(S1))
    read_selection_target(_ctx_for(lib, word), None)
    assert not lock_mod.WORD_LOCK.locked()


# ---- run ----


def _run(ctx: ServiceContext, **params: Any) -> SelCiteResult:
    rec = run_foreground(
        ctx, "word_cite_selection", {"selection": SEL.model_dump(), **params}, console=False
    )
    assert rec.status == "succeeded", rec.error
    assert rec.result is not None
    return SelCiteResult.model_validate(rec.result)


def test_run_single_p07_sentence_mode_and_default_key(lib: Path) -> None:
    doc, word = _basic()
    doc.set_cursor(1, 0, select=len(S1))
    llm = LockCheckLLM(
        segment=seg(S1), judge=verdicts({CK2: "support", CK1: "contradict", CK3: "unclear"})
    )
    res = _run(_ctx(lib, llm, word))
    assert len(llm.seg_users) == 1  # 句子模式只调一次 P07
    assert res.target.sentence == S1 and res.claim.text == S1
    assert [j.citekey for j in res.support] == [CK2] and res.default_keys == [CK2]
    assert [j.citekey for j in res.contradict] == [CK1]
    assert res.llm_calls >= 2
    assert doc.calls == [] and doc.undo_records == []
    assert get_kind("word_cite_selection").resumable is False


def test_run_calls_analyze_text_once_in_sentence_mode_and_keeps_top_five(
    lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc, word = _basic()
    doc.set_cursor(1, 0, select=len(S1))
    seen: list[dict[str, Any]] = []

    def j(i: int, verdict: str) -> Judged:
        return Judged(
            citekey=f"k{i}", title="t", journal=None, year=2020, verdict=verdict,  # type: ignore[arg-type]
            reason="r", rank=i,
        )  # fmt: skip

    def fake(ctx: Any, text: str, selection: Any, max_c: int, job: Any, **kw: Any) -> Any:
        seen.append({"text": text, "max": max_c, **kw})
        return [
            ClaimResult(
                text=text, needs_citation=True,
                judged=[j(i, "support") for i in range(1, 8)] + [j(9, "contradict")],
            )
        ]  # fmt: skip

    monkeypatch.setattr(selcite, "analyze_text", fake)
    res = _run(_ctx_for(lib, word), keywords=["ruthenium"])
    assert len(seen) == 1 and seen[0]["mode"] == "sentence" and seen[0]["keywords"] == ["ruthenium"]
    assert [x.citekey for x in res.support] == ["k1", "k2", "k3", "k4", "k5"]
    assert res.default_keys == ["k1"] and [x.citekey for x in res.contradict] == ["k9"]


def test_run_needs_citation_false_returns_reason_and_no_default(lib: Path) -> None:
    doc, word = _basic()
    doc.set_cursor(1, 0, select=len(S1))
    segment = {"claims": [{"text": S1, "needs_citation": False, "reason_if_not": "常识"}]}
    res = _run(_ctx(lib, StubLLM(segment=segment, judge=verdicts({})), word))
    assert not res.claim.needs_citation and res.claim.reason_if_not == "常识"
    assert res.default_keys == [] and res.support == []


def test_run_max_candidates_200_needs_confirmation(lib: Path) -> None:
    doc, word = _basic()
    doc.set_cursor(1, 0, select=len(S1))
    llm = StubLLM(segment=seg(S1), judge=verdicts({CK1: "support"}))
    ctx = _ctx(lib, llm, word)
    rec = run_foreground(
        ctx,
        "word_cite_selection",
        {"selection": SEL.model_dump(), "max_candidates": 200},
        console=False,
    )
    assert rec.status == "failed" and rec.error is not None
    assert rec.error["code"] == ErrorCode.CONFIRMATION_REQUIRED.value
    assert llm.seg_users == []
    assert _run(ctx, max_candidates=200, confirm=True).default_keys == [CK1]
    # 默认 30 不需要确认
    assert _run(ctx).target.sentence == S1


def test_run_requires_llm(lib: Path) -> None:
    doc, word = _basic()
    doc.set_cursor(1, 0, select=len(S1))
    ctx = _ctx_for(lib, word)
    ctx.llm = None
    rec = run_foreground(ctx, "word_cite_selection", {}, console=False)
    assert rec.status == "failed"


# ---- apply ----


def _target(
    lib: Path, doc: FakeDoc, word: FakeWord, para: int, off: int, n: int
) -> tuple[ServiceContext, SelCiteTarget]:
    doc.set_cursor(para, off, select=n)
    ctx = _ctx_for(lib, word)
    return ctx, read_selection_target(ctx, None)


def test_apply_inserts_before_punct_with_one_undo_and_one_refresh(lib: Path) -> None:
    doc, word = _basic()
    ctx, t = _target(lib, doc, word, 1, 0, len(S1))
    res = apply_cite_selection(ctx, t, [CK1, CK2])
    assert res.inserted and not res.at_caret and not res.not_located
    assert res.refresh is not None and res.rendered_text
    assert len(doc.undo_records) == 1 and doc.writes_outside_undo == []
    assert doc.undo_records == ["PaperNest：插入引用"]
    assert doc.calls.count("create_bibliography_at_end") == 1
    (c,) = doc.cite_controls()
    assert f"long periods{c.text}. Their" in doc.para_text(1)
    assert res.rendered_text == c.text and res.document == "论文.docx"
    assert ctx.state.get_word_cite(c.tag[len(CITE_PREFIX) :]) is not None


def test_apply_after_punct_follows_config(lib: Path) -> None:
    doc, word = _basic()
    ctx, t = _target(lib, doc, word, 1, 0, len(S1))
    ctx.library.config.word.cite_position = "after_punct"
    apply_cite_selection(ctx, t, [CK1])
    (c,) = doc.cite_controls()
    assert f"long periods.{c.text} Their" in doc.para_text(1)


def test_apply_merges_into_existing_citation_at_sentence_end(lib: Path) -> None:
    doc, word = _doc(Para([S3[:-1], cite("aaaaaaaaaaaa", "[1]"), "."]))
    ctx, t = _target(lib, doc, word, 0, 0, len(S3) - 1)
    ctx.state.add_word_cite("aaaaaaaaaaaa", [CK3])
    assert t.already_cited
    res = apply_cite_selection(ctx, t, [CK2])
    assert res.inserted and len(doc.undo_records) == 1
    (c,) = doc.cite_controls()  # 合并：仍只有一处引用，旧 id 不再出现
    assert c.tag != CITE_PREFIX + "aaaaaaaaaaaa"
    assert [e.keys for e in parse(doc.parts[0]).cites] == [(CK3, CK2)]
    assert doc.calls.count("replace_control") == 1
    assert "insert_control_after_anchor" not in doc.calls


def test_apply_paragraph_edited_but_anchor_unique_warns(lib: Path) -> None:
    doc, word = _basic()
    ctx, t = _target(lib, doc, word, 1, 0, len(S1))
    para = doc._para_at(1)  # pyright: ignore[reportPrivateUsage]
    para.items.extend(" Extra sentence added later.")  # 段落变了，句子还在
    res = apply_cite_selection(ctx, t, [CK1])
    assert res.inserted and any("改动过" in w for w in res.warnings)


def test_apply_anchor_gone_is_not_located_and_document_untouched(lib: Path) -> None:
    doc, word = _basic()
    ctx, t = _target(lib, doc, word, 1, 0, len(S1))
    doc._blocks[1].items[:] = list("Completely different text now, nothing alike here.")  # type: ignore[union-attr]  # pyright: ignore[reportPrivateUsage]
    res = apply_cite_selection(ctx, t, [CK1])
    assert res.not_located and not res.inserted and res.refresh is None
    assert doc.calls == [] and doc.cite_controls() == []
    assert any("重新选中" in w for w in res.warnings)


def test_apply_without_anchor_inserts_at_caret(lib: Path) -> None:
    doc, word = _doc(f"{S1} {S1}")
    ctx, t = _target(lib, doc, word, 0, len(S1) + 1, len(S1))
    assert t.anchor is None
    res = apply_cite_selection(ctx, t, [CK1])
    assert res.inserted and res.at_caret and not res.not_located
    assert "insert_control_at_selection" in doc.calls
    assert doc.para_text(0).endswith(res.rendered_text) and len(doc.undo_records) == 1


def test_apply_without_anchor_refuses_when_caret_moved(lib: Path) -> None:
    """等结果时用户在 Word 里点到了别段（小窗不抢焦点）：不能插在新光标处。"""
    doc, word = _doc(f"{S1} {S1}", S3)
    ctx, t = _target(lib, doc, word, 0, len(S1) + 1, len(S1))
    assert t.anchor is None
    doc.set_cursor(1, 5)
    res = apply_cite_selection(ctx, t, [CK1])
    assert res.not_located and not res.inserted and not res.at_caret
    assert doc.cite_controls() == [] and doc.undo_records == []
    assert any("光标已经离开" in w for w in res.warnings)


def test_apply_without_anchor_refuses_when_paragraph_edited(lib: Path) -> None:
    doc, word = _doc(f"{S1} {S1}")
    ctx, t = _target(lib, doc, word, 0, len(S1) + 1, len(S1))
    doc._para_at(0).items.extend(" More.")  # pyright: ignore[reportPrivateUsage]
    res = apply_cite_selection(ctx, t, [CK1])
    assert res.not_located and doc.cite_controls() == []


def test_apply_validation_errors_and_wrong_document(lib: Path) -> None:
    doc, word = _basic()
    ctx, t = _target(lib, doc, word, 1, 0, len(S1))
    for keys, code in [
        ([], ErrorCode.INVALID_ARGUMENT),
        ([f"k{i}" for i in range(21)], ErrorCode.INVALID_ARGUMENT),
        (["no-such-key"], ErrorCode.CITEKEY_NOT_FOUND),
    ]:
        with pytest.raises(PaperNestError) as e:
            apply_cite_selection(ctx, t, keys)
        assert e.value.code == code
    assert doc.calls == []
    # 按文档名子串解析到了另一份文档：key 不符
    other = t.model_copy(update={"doc_key": "论文"})
    with pytest.raises(PaperNestError) as e:
        apply_cite_selection(ctx, other, [CK1])
    assert e.value.code == ErrorCode.INVALID_ARGUMENT and "不是取选区时的文档" in e.value.message
    assert doc.calls == []


def test_apply_rejects_protected_document(lib: Path) -> None:
    doc, word = _basic()
    ctx, t = _target(lib, doc, word, 1, 0, len(S1))
    doc.info.protected = True
    with pytest.raises(PaperNestError) as e:
        apply_cite_selection(ctx, t, [CK1])
    assert e.value.code == ErrorCode.WORD_UNAVAILABLE


def test_sel_cite_params_defaults() -> None:
    p = SelCiteParams()
    assert p.max_candidates == 20 and p.keywords == [] and p.doc is None
    assert p.selection == PaperSelection()


# ---- "最近"列表兼容 ----


def test_recent_list_mixes_cite_and_word_selection_and_loads_both(lib: Path) -> None:
    from papernest.interfaces.gui.writing_data import load_cite_job, recent_cites

    doc, word = _basic()
    doc.set_cursor(1, 0, select=len(S1))
    ctx = _ctx(lib, StubLLM(segment=seg(S1), judge=verdicts({CK2: "support"})), word)
    cite_rec = run_foreground(
        ctx, "cite", {"text": "普通引文献的正文", "selection": SEL.model_dump()}, console=False
    )
    sel_rec = run_foreground(
        ctx, "word_cite_selection", {"selection": SEL.model_dump()}, console=False
    )
    items = recent_cites(ctx)
    by_id = {r.job_id: r.label for r in items}
    assert set(by_id) == {cite_rec.id, sel_rec.id}
    assert by_id[sel_rec.id].startswith("Word 选中 · Ruthenium o")
    assert by_id[cite_rec.id].startswith("普通引文献的正文")
    # 点开"Word 选中"记录：展开成卡片同形的一条论点
    view = load_cite_job(ctx, sel_rec.id)
    assert view.text == S1 and view.result is not None
    assert [c.text for c in view.result.claims] == [S1]
    assert [j.citekey for j in view.result.claims[0].judged if j.verdict == "support"] == [CK2]


# ---- 多句（10g ★ 验收：整段选中时分句插） ----

S_LAST = "Zebrafish models were not used in this particular study."


def test_target_with_several_sentences_has_parts_and_last_anchor(lib: Path) -> None:
    doc, word = _basic()
    ctx, t = _target(lib, doc, word, 1, 0, len(P_BODY))
    assert [p.sentence for p in t.parts] == [S1, S2, S_LAST]
    assert all(p.anchor for p in t.parts) and t.anchor == t.parts[-1].anchor
    # 只选一句：没有 parts，照旧
    _ctx2, t1 = _target(lib, doc, word, 1, 0, len(S1))
    assert t1.parts == []


def test_too_many_sentences_rejected(lib: Path) -> None:
    body = " ".join(f"Sentence number {i} is about ruthenium oxide." for i in range(8))
    doc, word = _doc(body)
    doc.set_cursor(0, 0, select=len(body))
    _invalid(_ctx_for(lib, word), "一次最多选")


def test_run_parts_judges_each_sentence(lib: Path) -> None:
    doc, word = _basic()
    doc.set_cursor(1, 0, select=len(P_BODY))
    res = _run(_ctx_for(lib, word))
    assert [pr.part for pr in res.parts] == [0, 1, 2]
    assert all(pr.default_keys == [CK1] for pr in res.parts)
    assert res.claim == res.parts[-1].claim and res.llm_calls >= 3


def test_apply_parts_inserts_each_at_own_sentence_end_in_one_undo(lib: Path) -> None:
    doc, word = _basic()
    ctx, t = _target(lib, doc, word, 1, 0, len(P_BODY))
    doc.set_cursor(2, 3)  # 光标挪走也不影响
    res = apply_cite_selection_parts(ctx, t, {0: [CK1], 1: [CK2]})
    assert res.inserted and res.inserted_parts == 2 and res.skipped_parts == 0
    assert doc.undo_records == ["PaperNest：插入引用"] and doc.writes_outside_undo == []
    assert doc.calls.count("create_bibliography_at_end") == 1
    c1, c2 = doc.cite_controls()
    text = doc.para_text(1)
    assert f"long periods{c1.text}. Their" in text
    assert f"of the oxide{c2.text}. Zebrafish" in text
    assert "Zebrafish" in text and text.endswith("particular study.")  # 第 3 句没勾，不插


def test_apply_parts_skips_sentence_that_is_gone(lib: Path) -> None:
    doc, word = _basic()
    ctx, t = _target(lib, doc, word, 1, 0, len(P_BODY))
    para = doc._para_at(1)  # pyright: ignore[reportPrivateUsage]
    new = P_BODY.replace("depends strongly on the surface structure of the oxide", "changed")
    para.items[:] = list(new)
    res = apply_cite_selection_parts(ctx, t, {0: [CK1], 1: [CK2]})
    assert res.inserted_parts == 1 and res.skipped_parts == 1
    assert any("第 2 句找不到了" in w for w in res.warnings)
    (c,) = doc.cite_controls()
    assert f"long periods{c.text}." in doc.para_text(1)


def test_apply_parts_validation(lib: Path) -> None:
    doc, word = _basic()
    ctx, t = _target(lib, doc, word, 1, 0, len(P_BODY))
    for picks, code in (
        ({}, ErrorCode.INVALID_ARGUMENT),
        ({7: [CK1]}, ErrorCode.INVALID_ARGUMENT),
        ({0: ["nope-key"]}, ErrorCode.CITEKEY_NOT_FOUND),
    ):
        with pytest.raises(PaperNestError) as e:
            apply_cite_selection_parts(ctx, t, picks)
        assert e.value.code == code
    assert doc.calls == []
