"""services/word/locate.py：句子切分、论点定位、锚点（规格 10 第 6.3 节，纯函数）。"""

from __future__ import annotations

from papernest.services.word.locate import (
    find_anchor_paragraph,
    has_citation,
    locate_claim,
    make_anchor,
    sentence_at,
    sentence_end_punct,
    split_sentences,
)
from papernest.services.word.port import OBJECT_MARK as M


def _sents(text: str) -> list[str]:
    return [text[s.start : s.end] for s in split_sentences(text)]


# ---- 句子切分 ----


def test_split_basic_latin_and_chinese() -> None:
    assert _sents("First one. Second one! Third? Fourth; fifth.") == [
        "First one.",
        "Second one!",
        "Third?",
        "Fourth;",
        "fifth.",
    ]
    assert _sents("第一句。第二句！第三句？第四句；末句") == [
        "第一句。",
        "第二句！",
        "第三句？",
        "第四句；",
        "末句",
    ]


def test_split_ignores_et_al_decimals_fig_eg_ie_and_initials() -> None:
    t = (
        "Smith et al. reported 0.44 V in Fig. 2 (e.g. at pH 1, i.e. acidic). "
        "J. K. Jones agreed with it. Done."
    )
    assert _sents(t) == [
        "Smith et al. reported 0.44 V in Fig. 2 (e.g. at pH 1, i.e. acidic).",
        "J. K. Jones agreed with it.",
        "Done.",
    ]


def test_split_keeps_control_after_punct_inside_sentence() -> None:
    t = f"Claim one.{M} Claim two{M}. Claim three."
    ss = split_sentences(t)
    assert [t[s.start : s.end] for s in ss] == [f"Claim one.{M}", f"Claim two{M}.", "Claim three."]
    # body_end：句末标点之前；标点前的控件包含在内
    assert t[ss[0].start : ss[0].body_end] == "Claim one"
    assert t[ss[1].start : ss[1].body_end] == f"Claim two{M}"


def test_split_sentence_without_end_punct_and_whitespace_only() -> None:
    assert _sents("No end here  ") == ["No end here"]
    assert _sents("   ") == []


# ---- 已有引用 ----


def test_has_citation_covers_marks_around_end_punct() -> None:
    t = f"Before text here. Mid{M} part ends. After.{M} Tail"
    s1, s2, s3, s4 = split_sentences(t)
    assert not has_citation(t, s1)
    assert has_citation(t, s2)  # 句中
    assert has_citation(t, s3)  # 句末标点之后紧邻
    assert not has_citation(t, s4)
    t2 = f"Claim{M}."
    assert has_citation(t2, split_sentences(t2)[0])  # 句末标点之前紧邻


# ---- 论点定位 ----


def test_locate_exact_then_sentence() -> None:
    paras = [(0, "Intro paragraph."), (1, "Alpha is large. Beta is small. Gamma is odd.")]
    hit = locate_claim("Beta is small", paras)
    assert hit is not None and hit.level == "exact" and hit.para_index == 1
    t = paras[1][1]
    s = sentence_at(t, hit.end - 1)
    assert s is not None and t[s.start : s.end] == "Beta is small."


def test_locate_ignores_whitespace_fullwidth_and_marks() -> None:
    para = f"催化剂在酸性条件下稳定{M}，活性 很 高。后一句。"
    hit = locate_claim("催化剂在酸性条件下稳定,活性很高.", [(3, para)])
    assert hit is not None and hit.level == "normalized" and hit.para_index == 3
    assert para[hit.start : hit.end].startswith("催化剂")
    assert para[hit.start : hit.end].endswith("高。")


def test_locate_fuzzy_picks_best_paragraph_above_threshold() -> None:
    paras = [
        (0, "Totally unrelated text about gardening and tomatoes in spring."),
        (1, "The catalyst shows excellent stability over 500 hours of operation at 1 A cm-2."),
    ]
    hit = locate_claim("The catalyst showed excellent stability over 500 hours of operation", paras)
    assert hit is not None and hit.level == "fuzzy" and hit.para_index == 1 and hit.score >= 85


def test_locate_failure_returns_none() -> None:
    paras = [(0, "Some text about electrodes and membranes in fuel cells.")]
    assert locate_claim("Quantum entanglement of photons in vacuum", paras) is None
    assert locate_claim("   ", paras) is None


# ---- 锚点 ----


def test_anchor_is_last_60_chars_without_end_punct() -> None:
    t = "A" * 100 + " the final words of the claim."
    s = split_sentences(t)[0]
    a = make_anchor(t, s)
    assert a is not None and len(a) == 60 and a.endswith("final words of the claim")
    assert t.count(a) == 1


def test_anchor_extends_until_unique_and_gives_up_after_200() -> None:
    t = "Pre shows high activity. shows high activity."
    s = split_sentences(t)
    a = make_anchor(t, s[1])
    assert a is not None and t.count(a) == 1
    assert a.endswith("shows high activity") and len(a) > len("shows high activity")
    # 两段完全相同的长内容：加长到 200 仍不唯一 → 未定位
    same = "x" * 300 + " same ending"
    t2 = f"{same}. {same}."
    assert make_anchor(t2, split_sentences(t2)[1]) is None


def test_find_anchor_paragraph_scopes_and_uniqueness() -> None:
    paras = [(i, f"paragraph {i} filler") for i in range(10)]
    paras[2] = (2, "the unique anchor sits here")
    # 原段
    assert find_anchor_paragraph(paras, 2, "unique anchor") == 2
    # 段落增删后偏到邻近段
    assert find_anchor_paragraph(paras, 4, "unique anchor") == 2
    # 超出 ±3 → 全文
    assert find_anchor_paragraph(paras, 9, "unique anchor") == 2
    # 不存在
    assert find_anchor_paragraph(paras, 2, "no such text") is None
    # 同档出现两次 → 不唯一
    paras[3] = (3, "the unique anchor again")
    assert find_anchor_paragraph(paras, 4, "unique anchor") is None
    assert find_anchor_paragraph(paras, 2, "unique anchor") == 2  # 原段唯一即可
    # 原段唯一时不受远处重复影响
    paras[8] = (8, "the unique anchor far away")
    assert find_anchor_paragraph(paras, 3, "unique anchor again") == 3


def test_sentence_end_punct_follows_anchor() -> None:
    assert sentence_end_punct("Claim text here. Next", "Claim text here") == "."
    assert sentence_end_punct("结论成立。下一句", "结论成立") == "。"
    assert sentence_end_punct("no punct", "no punct") == ""


def test_word_locate_sentence_over_255_chars() -> None:
    """长句（>255 字符）仍能定位、取到 ≤200 字符的唯一锚点；端口 Find 不会收到超长查找串。"""
    body = " ".join(f"word{i}" for i in range(80))  # 远超 255 字符
    sentence = f"Long claim {body} ends with a distinctive tail"
    assert len(sentence) > 255
    text = f"Lead sentence. {sentence}. Trailing sentence."
    hit = locate_claim(sentence, [(5, text)])
    assert hit is not None and hit.para_index == 5
    s = sentence_at(text, hit.end - 1)
    assert s is not None and text[s.start : s.end] == sentence + "."
    anchor = make_anchor(text, s)
    assert anchor is not None and len(anchor) <= 200
    assert anchor.endswith("distinctive tail") and text.count(anchor) == 1
