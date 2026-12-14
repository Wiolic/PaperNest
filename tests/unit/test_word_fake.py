"""tests/fakes/word.py 的自检：替身行为稳定，后续服务测试才可信。"""

from __future__ import annotations

from papernest.services.word.port import OBJECT_MARK
from papernest.services.word.render import Run
from tests.fakes.word import Bib, Ctl, FakeDoc, FakeWord, Para, cite


def test_paragraph_text_uses_placeholder_for_controls() -> None:
    doc = FakeDoc(paragraphs=[["甲", cite("aaaaaaaaaaaa", "[1]"), "乙"]])
    p = doc.paragraphs()[0]
    assert p.text == f"甲{OBJECT_MARK}乙"
    assert len(p.controls) == 1
    assert doc.visible_text() == "甲[1]乙"
    ref = doc.controls()[0]
    assert ref.tag.endswith("aaaaaaaaaaaa") and ref.text == "[1]" and ref.story == "main"


def test_selection_in_after_and_range() -> None:
    doc = FakeDoc(paragraphs=[["甲", cite("aaaaaaaaaaaa"), "乙"]])
    h = doc.controls()[0].handle
    doc.put_cursor_in(h)
    assert doc.selection().in_control == h
    doc.put_cursor_after(h)
    s = doc.selection()
    assert s.after_control == h and s.in_control is None
    doc.set_cursor(0, 3)  # 控件之后隔了一个字
    assert doc.selection().after_control is None
    doc.set_cursor(0, 0, select=1)  # 选中"甲"，选区末尾紧邻控件之前
    s = doc.selection()
    assert s.has_selection and s.after_control is None
    new = doc.insert_control_at_selection("t", [Run("X")])
    assert doc.visible_text() == "甲X[?]乙"
    assert doc.controls()[0].handle == new


def test_undo_record_counts_outermost_only_and_tracks_stray_writes() -> None:
    doc = FakeDoc(paragraphs=["abc"])
    doc.set_cursor(0, 1)
    doc.insert_control_at_selection("t", [Run("x")])
    assert doc.writes_outside_undo == ["insert_control_at_selection"]
    with doc.undo_record("外层"), doc.undo_record("内层"):
        doc.write_store("<x/>")
    assert doc.undo_records == ["外层"]
    assert doc.writes_outside_undo == ["insert_control_at_selection"]
    assert doc.read_store() == ["<x/>"] and not doc.info.saved


def test_bibliography_create_move_and_set() -> None:
    doc = FakeDoc(paragraphs=["正文一", "正文二"])
    h = doc.create_bibliography_at_end("References")
    assert doc.block_kinds() == ["正文", "正文", "标题 1", "BIB"]
    doc.set_bibliography(h, [[Run("e1")], [Run("e2")]])
    assert [p.style_name for p in doc.paragraphs()][-2:] == ["书目", "书目"]
    doc.set_cursor(0, 0)
    doc.move_bibliography_to_selection(h)
    assert doc.block_kinds() == ["正文", "BIB", "正文", "标题 1"]
    assert doc.controls()[0].text == "e1\ne2"


def test_marker_anchor_and_replace_paragraphs() -> None:
    doc = FakeDoc(paragraphs=["见 [1] 和 [1]。", Para(["参考"], style_name="标题 1"), "旧1", "旧2"])
    assert doc.find_text_in_paragraph(0, "[1]") == [0, 1]
    assert doc.replace_marker_with_control(0, 1, "[1]", "papernest:cite:x", [Run("N")])
    assert doc.para_text(0) == "见 [1] 和 N。"
    assert doc.insert_control_after_anchor(0, "见 [1]", True, "t", [Run("A")]) is not None
    assert not doc.replace_marker_with_control(0, 5, "[1]", "t", [])
    h = doc.replace_paragraphs_with_bibliography(2, 3)
    assert doc.block_kinds() == ["正文", "标题 1", "BIB"] and doc.bibliography() == [h]


def test_delete_and_fakeword() -> None:
    doc = FakeDoc("a.docx", [["x", Ctl("t", "ab"), "y"]], footnotes=[Ctl("t2", "n")])
    h = doc.controls()[0].handle
    doc.delete_control(h, keep_text=True)
    assert doc.visible_text() == "xaby"
    assert [c.story for c in doc.controls()] == ["other"]
    w = FakeWord([doc, FakeDoc("b.docx", [Bib(["e"])])])
    assert [i.active for i in w.documents()] == [True, False]
    assert w.open_document("b.docx").bibliography()


def test_selection_text_single_paragraph_and_caret_sentence() -> None:
    doc = FakeDoc(paragraphs=[["甲句话。", cite("aaaaaaaaaaaa"), "乙句话在这里。"], "第二段。"])
    doc.set_cursor(0, 0)
    s = doc.selection()
    assert s.text == "" and s.single_paragraph and not s.has_selection
    doc.set_cursor(0, 0, select=4)
    assert doc.selection().text == "甲句话。"
    doc.set_cursor(0, 2, select=4)  # 选区里含一个控件，用占位字符
    assert doc.selection().text == f"话。{OBJECT_MARK}乙"
    doc.multi_paragraph_selection = True
    assert not doc.selection().single_paragraph
    doc.multi_paragraph_selection = False
    doc.set_cursor(0, 8)  # 光标在第二句中
    assert doc.sentence_at_caret() == "乙句话在这里。"
    doc.set_cursor(0, 1)
    assert doc.sentence_at_caret().startswith("甲句话")
    doc.caret_sentence_override = "Word 自己划的句子"
    assert doc.sentence_at_caret() == "Word 自己划的句子"


def test_activate_counts_and_does_not_touch_document() -> None:
    doc = FakeDoc(paragraphs=["abc"])
    doc.activate()
    assert doc.activations == 1 and doc.calls == [] and doc.info.saved
