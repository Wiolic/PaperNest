"""headings.is_references_heading_loose（规格 10f 第 2.1 节）。"""

from __future__ import annotations

import pytest

from papernest.services.word.headings import is_references_heading_loose


@pytest.mark.parametrize(
    "text",
    [
        "References",
        " references: ",
        "REFERENCE",
        "References and Notes",
        "Notes and References",
        "Bibliography",
        "Literature Cited",
        "参考文献",
        "参 考 文 献",
        "参考文献：",
        "Refs",
    ],
)
def test_loose(text: str) -> None:
    assert is_references_heading_loose(text, "Refs") is True


@pytest.mark.parametrize(
    "text",
    [
        "",
        "See the references below",
        "References cited in text",
        "1. References",
        "Acknowledgements",
    ],
)
def test_loose_rejects(text: str) -> None:
    assert is_references_heading_loose(text) is False
