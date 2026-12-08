"""`[[citekey]]` 提取跳过行内代码与围栏代码块。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from papernest.core.wikilinks import finditer_outside_code, mask_code
from papernest.services import topics_docx
from tests.unit.test_topics import open_ctx

RE = re.compile(r"\[\[([^\[\]\n|#]+?)\]\]")


def refs(text: str) -> list[str]:
    return [m.group(1) for m in finditer_outside_code(RE, text)]


def test_inline_code_single_and_multi_backtick_skipped() -> None:
    assert refs("`[[citekey]]` 引用真实存在，见 [[a2020]]") == ["a2020"]
    assert refs("``含 ` 的 [[x1]]`` 与 [[b2021]]") == ["b2021"]


def test_fenced_blocks_skipped_both_styles() -> None:
    text = "[[a]]\n```md\n[[in-fence]]\n```\n[[b]]\n~~~\n[[tilde]]\n~~~\n[[c]]\n"
    assert refs(text) == ["a", "b", "c"]


def test_longer_fence_needs_matching_close_and_unclosed_runs_to_end() -> None:
    assert refs("````\n```\n[[x]]\n```\n````\n[[y]]") == ["y"]
    assert refs("[[a]]\n```\n[[b]]\n") == ["a"]


def test_unclosed_backtick_is_not_code() -> None:
    assert refs("一个 ` 单独的反引号 [[a]]") == ["a"]


def test_mask_keeps_offsets() -> None:
    text = "x `[[k]]` y\n```\nzz\n```\nend"
    assert len(mask_code(text)) == len(text)
    assert mask_code(text).count("\n") == text.count("\n")


def test_check_topic_ignores_code(small_lib_path: Path) -> None:
    from papernest.services.topics import check_topic

    ctx = open_ctx(small_lib_path)

    md = "`[[citekey]]` 示例\n\n```\n[[fence-key]]\n```\n\n正常 [[nobody2099]]"
    res = check_topic(ctx, md)
    assert res.citekeys == ["nobody2099"] and res.missing == ["nobody2099"]


def test_docx_citekeys_skip_code() -> None:
    pytest.importorskip("docx")
    md = "# T\n\n`[[citekey]]` 与 [[real2020]]\n"
    build = topics_docx.build_docx(md)
    assert build.citekeys == ["real2020"]
