"""10c 第 3 段补的两个服务：复制引用（format_reference）与在资源管理器中显示（reveal_paper）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services import papers
from papernest.services.context import ServiceContext
from papernest.services.word import format_reference

CK = "2021-JACS-Ruthenium-Acid-Stability"


@pytest.fixture
def ctx(small_lib_path: Path) -> ServiceContext:
    c = ServiceContext.open(small_lib_path)
    c.index.sync()
    return c


def test_format_reference_default_style(ctx: ServiceContext) -> None:
    text = format_reference(ctx, CK)
    title = papers.show_paper(ctx, CK).paper.title
    assert text
    assert not text.startswith("[")  # 编号去掉
    assert title.split()[0] in text


@pytest.mark.parametrize("style", ["apa", "ieee"])
def test_format_reference_other_styles(ctx: ServiceContext, style: str) -> None:
    text = format_reference(ctx, CK, style)
    assert text and not text[0].isdigit() and not text.startswith("[")


def test_format_reference_unknown(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as e:
        format_reference(ctx, "1999-Nope-Missing")
    assert e.value.code == ErrorCode.CITEKEY_NOT_FOUND


def test_reveal_paper_opens_folder(ctx: ServiceContext) -> None:
    opened: list[Path] = []
    ctx.opener = opened.append
    res = papers.reveal_paper(ctx, CK)
    main = ctx.library.main_file(CK)
    expected = (main or ctx.library.note_path(CK)).parent
    assert opened == [expected]
    assert res.opened == expected.name


def test_reveal_paper_unknown(ctx: ServiceContext) -> None:
    ctx.opener = lambda _p: None
    with pytest.raises(PaperNestError):
        papers.reveal_paper(ctx, "1999-Nope-Missing")
