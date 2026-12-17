"""引文献（规格 07 第 2 节，P06/P07）：切块、检索口径、批大小、修正轮、排序、格式。全部虚构数据。"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.note_io import dump_note, read_note
from papernest.prompts import cite_judge as P6
from papernest.prompts import cite_segment as P7
from papernest.services import citations as C
from papernest.services.citations import (
    CiteParams,
    CiteResult,
    ClaimResult,
    Judged,
    analyze_text,
    count_sentences,
    format_cite_text,
    plan_cite,
    run_cite,
    split_chunks,
)
from papernest.services.context import ServiceContext
from papernest.services.jobs import NullJob
from papernest.services.papers import PaperSelection

CK1 = "2021-JACS-Ruthenium-Acid-Stability"
CK2 = "2023-JACS-Nickel-Catalyst-Selective"
CK3 = "2022-AdvMater-Copper-Silver-Interface"


class StubLLM:
    """P07 / P06 替身：按 schema 区分；P06 的回复由函数按本批 citekey 生成。

    与真实适配器一致：回复先过 `schema.model_validate`，校验失败时记一次"修正轮"并换用 `fix` 回复。
    """

    def __init__(
        self,
        segment: dict[str, Any] | list[Any] | None = None,
        judge: Callable[[list[str]], Any] | None = None,
        judge_retry: Callable[[list[str]], Any] | None = None,
    ) -> None:
        self.segment = segment
        self.judge = judge
        self.judge_retry = judge_retry
        self.seg_users: list[str] = []
        self.judge_users: list[str] = []
        self.judge_batches: list[list[str]] = []
        self.tiers: list[str] = []
        self.corrections = 0

    def complete_json(
        self,
        tier: Any,
        system: str,
        user: str,
        schema: Any,
        *,
        job_id: Any = None,
        on_event: Callable[[str], None] | None = None,
        thinking: bool = True,
        timeout: float | None = None,
    ) -> Any:
        self.tiers.append(tier)
        if schema is P7.SegmentResult:
            assert self.segment is not None
            self.seg_users.append(user)
            return schema.model_validate(self.segment)
        assert issubclass(schema, P6.JudgeResult) and self.judge is not None
        batch = re.findall(r"^citekey: (\S+)$", user, flags=re.M)
        self.judge_users.append(user)
        self.judge_batches.append(batch)
        try:
            return schema.model_validate(self.judge(batch))
        except ValidationError:
            assert self.judge_retry is not None
            self.corrections += 1
            if on_event:
                on_event("修正轮")
            return schema.model_validate(self.judge_retry(batch))

    def complete_text(self, *a: Any, **k: Any) -> str:
        raise AssertionError


def verdicts(mapping: dict[str, str]) -> Callable[[list[str]], dict[str, Any]]:
    def fn(batch: list[str]) -> dict[str, Any]:
        return {
            "judgments": [
                {"citekey": ck, "verdict": mapping.get(ck, "unclear"), "reason": f"理由-{ck}"}
                for ck in batch
            ]
        }

    return fn


@pytest.fixture
def lib(small_lib_path: Path) -> Path:
    """给每篇笔记补上方法要点与关键图表两节；全部含同一个虚构词 zebrafish 便于检索。"""
    for note in sorted((small_lib_path / "notes").glob("*.md")):
        ck = note.stem
        with note.open("a", encoding="utf-8", newline="\n") as f:
            f.write(f"\n## 方法要点\nMETHOD-{ck} 虚构方法。\n")
            f.write(f"\n## 关键图表与数据\nRESULT-{ck} zebrafish 数据。\n")
    return small_lib_path


def make(lib: Path, llm: StubLLM) -> ServiceContext:
    ctx = ServiceContext.open(lib)
    ctx.llm = llm  # type: ignore[assignment]
    return ctx


class LogJob(NullJob):
    def __init__(self) -> None:
        self.lines: list[str] = []

    def log(self, text: str) -> None:
        self.lines.append(text)


SEG_ONE = {
    "claims": [{"text": "claim", "needs_citation": True, "keyword_regex": "ruthenium|zebrafish"}]
}


# ---- 检索与截断 ----


def test_citation_candidates_capped_and_regex_validated(lib: Path) -> None:
    """候选有上限且保留检索排序；keyword_regex 不被当正则执行（非法、病态正则都不崩）。"""
    # 非法正则 "(" 与病态 "(a+)+$" 去掉元字符后只剩字面短语，不会抛 re.error 或卡死
    seg = {
        "claims": [
            {"text": "c", "needs_citation": True, "keyword_regex": "zebrafish|(|(a+)+$|[unclosed"}
        ]
    }
    llm = StubLLM(segment=seg, judge=verdicts({}))
    ctx = make(lib, llm)
    res = run_cite(
        ctx, CiteParams(text="一段文字。", mode="paragraph", max_candidates=4), NullJob()
    )
    claim = res.claims[0]
    assert len(claim.judged) == 4
    assert claim.skipped_candidates > 0
    assert [j.rank for j in sorted(claim.judged, key=lambda j: j.rank)] == [1, 2, 3, 4]
    assert llm.judge_batches and len(llm.judge_batches[0]) == 4
    # 短语里的元字符被去掉：字面短语里不含任何正则元字符
    assert all(not re.search(r"[\\^$.*+?()\[\]{}]", p) for p in claim.keywords)
    assert "zebrafish" in claim.keywords


def test_phrase_hits_uses_literal_phrases_and_quotes(lib: Path) -> None:
    ctx = ServiceContext.open(lib)
    ctx.index.sync()
    assert ctx.index.phrase_hits(['zebrafish "x" OR NOT']) == []  # 查询语法不会被解释
    hits = ctx.index.phrase_hits(["zebrafish"])
    assert len(hits) >= 10
    # 限定列：作者列不在检索范围内
    assert ctx.index.phrase_hits(["Hao Chen"], ("title", "keywords", "body")) == []
    assert all(n == 1 for _, n, _ in hits)
    scores = [s for _, _, s in hits]
    assert scores == sorted(scores)
    assert ctx.index.phrase_hits([]) == []


def _append(lib: Path, ck: str, text: str) -> None:
    with (lib / "notes" / f"{ck}.md").open("a", encoding="utf-8", newline="\n") as f:
        f.write(f"\n{text}\n")


def test_phrase_hits_matches_words_not_adjacent(lib: Path) -> None:
    _append(lib, CK1, "alphaword appears here and far away from betaword.")
    ctx = ServiceContext.open(lib)
    ctx.index.sync()
    hits = ctx.index.phrase_hits(["betaword alphaword"])  # 词序相反、不相邻也命中
    assert [(ck, n) for ck, n, _ in hits] == [(CK1, 1)]
    assert ctx.index.phrase_hits(["alphaword nosuchword"]) == []  # 词是 AND


def test_phrase_hits_ranks_by_matched_phrase_count_before_bm25(lib: Path) -> None:
    _append(lib, CK1, "alphaword betaword once.")
    _append(lib, CK2, "alphaword " * 30)  # 只命中一个短语，但 bm25 更好
    ctx = ServiceContext.open(lib)
    ctx.index.sync()
    only_alpha = dict((ck, sc) for ck, _, sc in ctx.index.phrase_hits(["alphaword"]))
    assert only_alpha[CK2] < only_alpha[CK1]
    hits = ctx.index.phrase_hits(["alphaword", "betaword", "ALPHAWORD"])  # 忽略大小写去重
    assert [(ck, n) for ck, n, _ in hits] == [(CK1, 2), (CK2, 1)]


def test_phrase_hits_chinese_run_stays_adjacent(lib: Path) -> None:
    _append(lib, CK3, "该催化剂具有优异的质子传导能力。")
    ctx = ServiceContext.open(lib)
    ctx.index.sync()
    assert [ck for ck, _, _ in ctx.index.phrase_hits(["传导 质子"])] == [CK3]
    assert [ck for ck, _, _ in ctx.index.phrase_hits(["质子传导"])] == [CK3]
    # 连续汉字须相邻：字都在但不相邻不算命中
    assert ctx.index.phrase_hits(["导传子质"]) == []


def test_regex_to_phrases_strips_metacharacters() -> None:
    assert P7.regex_to_phrases(r"OER|oxygen\s*evolution|Ir.*L3|(a+)+$|  |...") == [
        "OER",
        "oxygen evolution",
        "Ir L3",
        "a",
    ]
    assert P7.regex_to_phrases("A|a|b") == ["A", "b"]  # 忽略大小写去重
    assert len(P7.regex_to_phrases("|".join(f"w{i}" for i in range(50)))) == P7.MAX_PHRASES


def test_selection_intersects_and_skipped_counts(lib: Path) -> None:
    llm = StubLLM(segment=SEG_ONE, judge=verdicts({}))
    ctx = make(lib, llm)
    params = CiteParams(
        text="x",
        mode="paragraph",
        selection=PaperSelection(citekeys=[CK1, CK2, CK3]),
        max_candidates=2,
    )
    res = run_cite(ctx, params, NullJob())
    c = res.claims[0]
    assert len(c.judged) == 2 and c.skipped_candidates == 1  # 只统计选择范围内的篇数
    assert {j.citekey for j in c.judged} <= {CK1, CK2, CK3}


# ---- 送判输入与批大小 ----


def test_judge_batches_of_ten_and_user_message_content(lib: Path) -> None:
    llm = StubLLM(segment=SEG_ONE, judge=verdicts({}))
    ctx = make(lib, llm)
    res = run_cite(ctx, CiteParams(text="x", mode="paragraph", max_candidates=30), NullJob())
    sizes = [len(b) for b in llm.judge_batches]
    assert sizes[0] == 10 and sum(sizes) == len(res.claims[0].judged) and len(sizes) >= 2
    assert set(llm.tiers) == {"summarize"}
    user = llm.judge_users[0]
    first = llm.judge_batches[0][0]
    assert user.startswith("陈述句：claim")
    assert f"citekey: {first}" in user
    assert f"METHOD-{first}" in user and f"RESULT-{first}" in user
    assert "【方法要点】" in user and "【关键图表与数据】" in user
    assert "年份:" in user and "期刊:" in user and "标题:" in user and "体系:" in user
    # 笔记里的其他小节（如三句话总结）不送判
    assert "虚构样例：这是一句话总结" not in user


def test_empty_sections_render_as_none(lib: Path) -> None:
    c = P6.Candidate("k", 2020, None, "T", "", "<!-- 占位 -->", "")
    user = P6.render_user("s", [c], ("甲", "乙"))
    assert "期刊: 未知" in user and "【甲】\n（无）" in user and "【乙】\n（无）" in user
    long = P6.Candidate("k", 2020, "J", "T", "S", "a" * (P6.SECTION_CAP + 5), "")
    assert "已截断" in P6.render_user("s", [long])


# ---- P06 校验：越界 citekey 与缺漏 ----


def test_out_of_batch_citekey_triggers_correction_round(lib: Path) -> None:
    def bad(batch: list[str]) -> dict[str, Any]:
        return {"judgments": [{"citekey": "invented-key", "verdict": "support", "reason": "r"}]}

    llm = StubLLM(segment=SEG_ONE, judge=bad, judge_retry=verdicts({CK1: "support"}))
    ctx = make(lib, llm)
    job = LogJob()
    res = run_cite(
        ctx,
        CiteParams(
            text="x",
            mode="paragraph",
            selection=PaperSelection(citekeys=[CK1, CK2]),
        ),
        job,
    )
    assert llm.corrections == 1
    assert res.claims[0].judged[0].citekey == CK1
    assert any("修正轮" in ln for ln in job.lines)
    assert res.llm_calls >= 3  # P07 + P06 + 修正轮


def test_schema_for_rejects_foreign_citekey() -> None:
    schema = P6.schema_for(["a", "b"])
    ok = schema.model_validate({"judgments": [{"citekey": "a", "verdict": "支持", "reason": "r"}]})
    assert ok.judgments[0].verdict == "support"
    with pytest.raises(ValidationError, match="不在本批候选"):
        schema.model_validate(
            {"judgments": [{"citekey": "c", "verdict": "support", "reason": "r"}]}
        )
    with pytest.raises(ValidationError):
        schema.model_validate({"judgments": [{"citekey": "a", "verdict": "maybe", "reason": "r"}]})
    with pytest.raises(ValidationError):
        schema.model_validate({"judgments": [{"citekey": "a", "verdict": "support", "reason": ""}]})
    # 宽容：裸数组、clause 空串变 None
    lenient = schema.model_validate(
        [{"citekey": "a", "verdict": "Contradicts", "reason": "r", "contradicts_clause": ""}]
    )
    assert lenient.judgments[0].verdict == "contradict"
    assert lenient.judgments[0].contradicts_clause is None


def test_missing_candidates_filled_unclear_and_logged(lib: Path) -> None:
    def partial(batch: list[str]) -> dict[str, Any]:
        return {"judgments": [{"citekey": batch[0], "verdict": "support", "reason": "ok"}]}

    llm = StubLLM(segment=SEG_ONE, judge=partial)
    ctx = make(lib, llm)
    job = LogJob()
    res = run_cite(
        ctx,
        CiteParams(text="x", mode="paragraph", selection=PaperSelection(citekeys=[CK1, CK2, CK3])),
        job,
    )
    judged = {j.citekey: j for j in res.claims[0].judged}
    assert len(judged) == 3
    top = llm.judge_batches[0][0]
    assert judged[top].verdict == "support"
    for ck, j in judged.items():
        if ck != top:
            assert (j.verdict, j.reason) == ("unclear", C.MISSING_REASON)
    assert any("漏判 2 篇" in ln for ln in job.lines)


def test_judgments_sorted_support_contradict_unclear_then_rank(lib: Path) -> None:
    sel = PaperSelection(citekeys=[CK1, CK2, CK3])
    llm = StubLLM(segment=SEG_ONE, judge=verdicts({CK3: "support", CK1: "contradict"}))
    ctx = make(lib, llm)
    res = run_cite(ctx, CiteParams(text="x", mode="paragraph", selection=sel), NullJob())
    order = [(j.citekey, j.verdict) for j in res.claims[0].judged]
    assert [v for _, v in order] == ["support", "contradict", "unclear"]
    assert order[0][0] == CK3 and order[1][0] == CK1 and order[2][0] == CK2


def test_judged_uses_index_title_not_model_title(lib: Path) -> None:
    def judge(batch: list[str]) -> dict[str, Any]:
        return {
            "judgments": [
                {"citekey": ck, "title": "模型乱写", "verdict": "support", "reason": "r"}
                for ck in batch
            ]
        }

    llm = StubLLM(segment=SEG_ONE, judge=judge)
    ctx = make(lib, llm)
    res = run_cite(
        ctx,
        CiteParams(text="x", mode="paragraph", selection=PaperSelection(citekeys=[CK1])),
        NullJob(),
    )
    j = res.claims[0].judged[0]
    assert j.title == "Ruthenium acid stability: a short study"
    assert (j.journal, j.year) == ("Journal of the American Chemical Society", 2021)


def test_judged_carries_note_basis(lib: Path) -> None:
    """只据摘要写的笔记也参与引文献，结果行带 note_basis 供界面标注（规格 10e 第 7.3 节）。"""
    note = lib / "notes" / f"{CK1}.md"
    ctx0 = ServiceContext.open(lib)
    n = read_note(note, ctx0.library.config.note.sections)
    ctx0.library.atomic_write(
        note,
        dump_note(
            n.model_copy(update={"paper": n.paper.model_copy(update={"note_basis": "abstract"})})
        ),
    )

    def judge(batch: list[str]) -> dict[str, Any]:
        return {
            "judgments": [
                {"citekey": ck, "title": "t", "verdict": "support", "reason": "r"} for ck in batch
            ]
        }

    ctx = make(lib, StubLLM(segment=SEG_ONE, judge=judge))
    res = run_cite(
        ctx,
        CiteParams(text="x", mode="paragraph", selection=PaperSelection(citekeys=[CK1, CK2])),
        NullJob(),
    )
    basis = {j.citekey: j.note_basis for j in res.claims[0].judged}
    assert basis[CK1] == "abstract" and basis[CK2] is None


# ---- P07 ----


def test_not_needed_claims_kept_with_reason(lib: Path) -> None:
    seg = {
        "claims": [
            {"text": "前人工作 A。", "needs_citation": True, "keyword_regex": "zebrafish"},
            {
                "text": "本文提出新方法。",
                "needs_citation": False,
                "reason_if_not": "作者自己的创新点",
            },
        ]
    }
    llm = StubLLM(segment=seg, judge=verdicts({}))
    ctx = make(lib, llm)
    res = run_cite(ctx, CiteParams(text="x", mode="paragraph", max_candidates=2), NullJob())
    assert len(res.claims) == 2
    second = res.claims[1]
    assert (second.needs_citation, second.reason_if_not, second.judged) == (
        False,
        "作者自己的创新点",
        [],
    )
    assert "无需引用：作者自己的创新点" in format_cite_text(res)


def test_segment_model_is_lenient_about_shape() -> None:
    # 裸数组、关键词给成列表、needs_citation 给成字符串、论点缺 reason
    out = P7.SegmentResult.model_validate(
        [
            {"text": " a ", "needs_citation": "yes", "keyword_regex": ["OER", " ", "HER"]},
            {"text": "b", "needs_citation": "否", "reason_if_not": " 过渡句 "},
            {"text": "c", "keywords": ["x", "y"]},
        ]
    )
    assert [c.text for c in out.claims] == ["a", "b", "c"]
    assert out.claims[0].keyword_regex == "OER|HER" and out.claims[0].needs_citation is True
    assert out.claims[1].needs_citation is False and out.claims[1].reason_if_not == "过渡句"
    assert out.claims[2].keyword_regex == "x|y"
    # 单个论点对象
    assert len(P7.SegmentResult.model_validate({"text": "t", "keyword_regex": "k"}).claims) == 1
    # 语义严格：需要引用却没有关键词、不需引用却没有原因、空列表
    with pytest.raises(ValidationError):
        P7.SegmentResult.model_validate({"claims": [{"text": "t", "needs_citation": True}]})
    with pytest.raises(ValidationError):
        P7.SegmentResult.model_validate({"claims": [{"text": "t", "needs_citation": False}]})
    with pytest.raises(ValidationError):
        P7.SegmentResult.model_validate({"claims": []})


def test_system_prompts_carry_required_constraints() -> None:
    s7, s6 = P7.render_system(), P6.render_system()
    for needle in (
        "2 到 5",
        "创新点",
        "纯逻辑推导",
        "过渡句",
        "原样摘录",
        "英文与中文写法",
        "同义说法与缩写",
        "1 到 4 个词",
        "不要写任何正则语法",
    ):
        assert needle in s7
    for needle in (
        "support",
        "contradict",
        "unclear",
        "contradicts_clause",
        "原样照抄",
        "趋势可能相反",
    ):
        assert needle in s6
    assert "只能基于给出的笔记内容" in s6
    assert "核心主张" in s6 and "PEMFC" in s6 and "Aquivion" in s6
    assert P7.PROMPT_VERSION == "cite_segment/2" and P6.PROMPT_VERSION == "cite_judge/2"


def test_sentence_mode_uses_p07_keywords_only(lib: Path) -> None:
    seg = {
        "claims": [{"text": "整句", "needs_citation": True, "keyword_regex": "zebrafish|ruthenium"}]
    }
    llm = StubLLM(segment=seg, judge=verdicts({}))
    ctx = make(lib, llm)
    res = run_cite(ctx, CiteParams(text="  这是整句话。  ", max_candidates=3), NullJob())
    assert len(res.claims) == 1 and res.claims[0].text == "这是整句话。"
    assert res.claims[0].keywords == ["zebrafish", "ruthenium"]
    assert llm.seg_users[0].endswith("这是整句话。") and "不要拆分" in llm.seg_users[0]


def test_sentence_mode_with_keywords_skips_p07(lib: Path) -> None:
    llm = StubLLM(segment=None, judge=verdicts({CK1: "support"}))
    ctx = make(lib, llm)
    params = CiteParams(
        text="句子",
        keywords=["zebrafish", " zebrafish ", "a.b"],
        selection=PaperSelection(citekeys=[CK1]),
    )
    res = run_cite(ctx, params, NullJob())
    assert llm.seg_users == []
    assert res.claims[0].keywords == ["zebrafish", "a.b"]  # 用户关键词是字面短语，不剥元字符
    assert res.claims[0].judged[0].verdict == "support"
    assert plan_cite(ctx, params).segment_calls == 0


def test_long_text_split_into_chunks_one_p07_call_each(lib: Path) -> None:
    para = "这是一段虚构的文字。" * 290  # 约 2900 字
    text = "\n\n".join([para, para, para])
    assert [len(c) <= C.CHUNK_CHARS for c in split_chunks(text)] == [True, True]
    llm = StubLLM(segment=SEG_ONE, judge=verdicts({}))
    ctx = make(lib, llm)
    plan = plan_cite(ctx, CiteParams(text=text, mode="paragraph", max_candidates=10))
    assert plan.chunks == 2 and plan.segment_calls == 2
    res = run_cite(ctx, CiteParams(text=text, mode="paragraph", max_candidates=10), NullJob())
    assert len(llm.seg_users) == 2
    assert "第 1 块（共 2 块）" in llm.seg_users[0] and "第 2 块（共 2 块）" in llm.seg_users[1]
    assert len(res.claims) == 2  # 每块各出一条论点


def test_split_chunks_hard_splits_oversized_paragraph() -> None:
    chunks = split_chunks("句子。" * 5000, limit=1000)
    assert (
        all(len(c) <= 1000 for c in chunks) and "".join(chunks).replace("\n", "") == "句子。" * 5000
    )
    assert split_chunks("   ") == []


def test_count_sentences() -> None:
    assert count_sentences("") == 0
    assert count_sentences("没有标点") == 1
    assert count_sentences("第一句。第二句！第三句？") == 3
    assert count_sentences("It works. It is good! Really? Yes.") == 4
    assert count_sentences("The yield was 0.44 at 1.69 V. Next one.") == 2
    assert count_sentences("Many studies (e.g. Smith et al. 2020) agree. Done.") == 2
    assert count_sentences("段一没有句号\n\n段二。") == 2


def test_plan_cite_paragraph_estimate_uses_sentences(lib: Path) -> None:
    ctx = make(lib, StubLLM())
    text = " ".join(f"This is sentence number {i}." for i in range(21))
    p = plan_cite(ctx, CiteParams(text=text, mode="paragraph", max_candidates=10))
    assert p.chunks == 1 and p.estimated_calls_max == 1 + 21 * 1


# ---- 计划与参数 ----


def test_plan_cite_counts_and_validation(lib: Path) -> None:
    ctx = make(lib, StubLLM())
    p = plan_cite(ctx, CiteParams(text="a\n\nb", mode="paragraph", max_candidates=30))
    assert p.chunks == 1 and p.segment_calls == 1 and p.claims_known is None
    assert p.judge_batches_per_claim == 3 and p.estimated_calls_max == 1 + 2 * 3
    assert p.selected_papers == 12
    s = plan_cite(ctx, CiteParams(text="一句", max_candidates=10))
    assert s.claims_known == 1 and s.estimated_calls_max == 2
    with pytest.raises(PaperNestError) as e:
        plan_cite(ctx, CiteParams(text="   "))
    assert e.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError) as e2:
        plan_cite(ctx, CiteParams(text="x", selection=PaperSelection(title_regex="(")))
    assert e2.value.code == ErrorCode.INVALID_ARGUMENT


def test_run_cite_requires_llm(lib: Path) -> None:
    ctx = ServiceContext.open(lib)
    with pytest.raises(PaperNestError) as e:
        run_cite(ctx, CiteParams(text="x"), NullJob())
    assert e.value.code == ErrorCode.CREDENTIALS_MISSING


def test_no_hits_gives_empty_judged(lib: Path) -> None:
    seg = {"claims": [{"text": "t", "needs_citation": True, "keyword_regex": "qqqqzzzz"}]}
    llm = StubLLM(segment=seg, judge=verdicts({}))
    ctx = make(lib, llm)
    res = run_cite(ctx, CiteParams(text="x", mode="paragraph"), NullJob())
    assert res.claims[0].judged == [] and llm.judge_batches == []


def test_job_kind_registered_not_resumable() -> None:
    from papernest.services.jobs import get_kind

    k = get_kind("cite")
    assert k.params_model is CiteParams and k.resumable is False


# ---- 文本输出 ----


def test_format_cite_text_old_format() -> None:
    res = CiteResult(
        claims=[
            ClaimResult(
                text="甲论点",
                needs_citation=True,
                keywords=["oer", "her"],
                judged=[
                    Judged(
                        citekey="2021-JACS-X",
                        title="Some title",
                        journal="JACS",
                        year=2021,
                        verdict="support",
                        reason="理由一",
                    ),
                    Judged(
                        citekey="2022-X-Y",
                        title="Other",
                        journal=None,
                        year=None,
                        verdict="contradict",
                        reason="理由二",
                        contradicts_clause="后半句",
                    ),
                ],
                skipped_candidates=3,
            ),
            ClaimResult(text="乙", needs_citation=False, reason_if_not="过渡句"),
            ClaimResult(text="丙", needs_citation=True, keywords=["k"]),
        ]
    )
    out = format_cite_text(res)
    assert "2021-JACS-X — 《Some title》(JACS, 2021) [support]: 理由一" in out
    assert (
        "2022-X-Y — 《Other》(未知期刊, 年份未知) [contradict]: 理由二（矛盾分句：后半句）" in out
    )
    assert "无需引用：过渡句" in out
    assert "另有 3 篇候选超过上限" in out and "没有检索到候选文献" in out


def test_fast_mode_judges_small_batches_concurrently_and_turns_thinking_off(lib: Path) -> None:
    # 10g ★ 验收：Word 选中引文献要快——各批同时送判、批大小按并发上限摊开、关思考
    import threading

    seen_threads: set[int] = set()
    thinking: list[bool] = []
    barrier = threading.Barrier(2, timeout=5)  # 至少两批同时在跑才能过

    class Rec(StubLLM):
        def complete_json(self, tier: Any, system: str, user: str, schema: Any, **kw: Any) -> Any:
            thinking.append(kw.get("thinking", True))
            if schema is not P7.SegmentResult:
                seen_threads.add(threading.get_ident())
                if len(seen_threads) <= 2:
                    barrier.wait()
            return super().complete_json(tier, system, user, schema, **kw)

    llm = Rec(segment=SEG_ONE, judge=verdicts({}))
    ctx = make(lib, llm)
    ctx.library.config.llm.max_concurrency = 4
    res = analyze_text(ctx, "x", PaperSelection(), 20, NullJob(), mode="sentence", fast=True)
    sizes = [len(b) for b in llm.judge_batches]
    n = len(res[0].judged)
    assert sum(sizes) == n and max(sizes) <= max(1, -(-n // 4)) and len(sizes) >= 2
    assert len(seen_threads) >= 2 and thinking and not any(thinking)
    ranks = [j.rank for j in sorted(res[0].judged, key=lambda j: j.rank)]
    assert ranks == list(range(1, n + 1))  # 并发不打乱原检索名次
