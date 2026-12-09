from __future__ import annotations

import pytest

from papernest.core.errors import WORD_REASONS, ErrorCode, word_unavailable
from papernest.interfaces.api.app import _STATUS


def test_word_unavailable_reasons() -> None:
    assert set(WORD_REASONS) == {
        "not_running",
        "no_document",
        "busy",
        "ambiguous",
        "unsaved",
        "protected",
    }
    e = word_unavailable("busy", doc="a.docx")
    assert e.code == ErrorCode.WORD_UNAVAILABLE
    assert e.details == {"doc": "a.docx", "reason": "busy"}
    assert e.message == WORD_REASONS["busy"]
    with pytest.raises(ValueError):
        word_unavailable("nope")


def test_word_unavailable_http_409() -> None:
    assert _STATUS[ErrorCode.WORD_UNAVAILABLE] == 409
