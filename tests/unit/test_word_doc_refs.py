"""写作页用的只读服务：文档里的参考文献列表、定位到引用（规格 10c 第 5.4 节第 5 段约定）。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from papernest.services.context import ServiceContext
from papernest.services.word import (
    document_references,
    insert_citation,
    select_citation,
    set_style,
)
from tests.fakes.word import FakeDoc, FakeWord, cite


@pytest.fixture
def env(small_lib_path: Path) -> Iterator[tuple[ServiceContext, FakeWord]]:
    ctx = ServiceContext.open(small_lib_path)
    word = FakeWord()
    ctx.word = lambda: word
    yield ctx, word
    ctx.close()


def _keys(ctx: ServiceContext, n: int) -> list[str]:
    return sorted(ctx.library.list_citekeys())[:n]


def test_references_order_count_and_numbers(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    a, b = _keys(ctx, 2)
    doc = word.add(FakeDoc("a.docx", ["甲乙丙"]))
    doc.set_cursor(0, 1)
    insert_citation(ctx, None, [b], merge_adjacent=False)
    doc.set_cursor(0, 2)
    insert_citation(ctx, None, [a, b], merge_adjacent=False)
    refs = document_references(ctx, None)
    assert [r.citekey for r in refs] == [b, a]  # 首次出现序
    assert [r.count for r in refs] == [2, 1]
    assert [r.number for r in refs] == [1, 2]  # ACS 是编号类
    assert all(r.in_library and r.title for r in refs)
    assert refs[0].meta  # 期刊 · 年份
    calls = list(doc.calls)
    document_references(ctx, None)
    assert doc.calls == calls


def test_references_author_date_has_no_number(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    a = _keys(ctx, 1)[0]
    doc = word.add(FakeDoc("a.docx", ["甲"]))
    doc.set_cursor(0, 1)
    insert_citation(ctx, None, [a])
    set_style(ctx, None, "apa")
    assert [r.number for r in document_references(ctx, None)] == [None]


def test_references_missing_from_library(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    key = _keys(ctx, 1)[0]
    ctx.state.add_word_cite("a" * 12, [key, "2099-Gone-Key"])
    word.add(FakeDoc("a.docx", [[cite("a" * 12)]]))
    refs = document_references(ctx, None)
    gone = next(r for r in refs if r.citekey == "2099-Gone-Key")
    assert not gone.in_library and gone.title == "2099-Gone-Key"
    assert next(r for r in refs if r.citekey == key).in_library


def test_select_citation_first_occurrence(env) -> None:  # type: ignore[no-untyped-def]
    ctx, word = env
    a, b = _keys(ctx, 2)
    ctx.state.add_word_cite("a" * 12, [a])
    ctx.state.add_word_cite("b" * 12, [b, a])
    doc = word.add(FakeDoc("a.docx", [[cite("b" * 12, "[1]"), "文字", cite("a" * 12, "[2]")]]))
    assert select_citation(ctx, None, a)
    first = doc.cite_controls()[0].handle
    assert doc.selected == [first]
    assert not select_citation(ctx, None, "2099-None")
    assert doc.calls == []  # 不改文档
