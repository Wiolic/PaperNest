"""与浏览器扩展共用的样例（规格 8b 第 9.1 节）：两边口径不一致即失败。

`tests/fixtures/browser/expected.json` 与 `rules.json`、`tests/fixtures/doi_cases.json` 由扩展一侧
生成并以其为准；扩展的 `node --test` 读同一份。这里校验 Python 的 `detect_challenge`、
`classify_denied`、`extract_pdf_meta` 与 `normalize_doi`。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from papernest.adapters.browser import (
    PublisherRule,
    classify_denied,
    detect_challenge,
    extract_pdf_meta,
    match_rule,
)
from papernest.core.models import normalize_doi

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
BROWSER = FIXTURES / "browser"
EXPECTED: dict[str, dict[str, Any]] = json.loads((BROWSER / "expected.json").read_text("utf-8"))
RULES = [
    PublisherRule.model_validate(r) for r in json.loads((BROWSER / "rules.json").read_text("utf-8"))
]
DOI_CASES: list[dict[str, str]] = json.loads((FIXTURES / "doi_cases.json").read_text("utf-8"))


def test_every_html_has_an_expectation_and_vice_versa() -> None:
    on_disk = {p.name for p in BROWSER.glob("*.html")}
    assert on_disk == set(EXPECTED)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_python_classifiers_match_shared_expectations(name: str) -> None:
    exp = EXPECTED[name]
    html = (BROWSER / name).read_text("utf-8")
    url: str = exp["url"]
    host = url.split("/")[2]
    rule = match_rule(host, RULES)
    assert detect_challenge(html, url) is exp["challenge"]
    pdf_meta = extract_pdf_meta(html, url)
    assert pdf_meta == exp["pdf_meta"]
    denied = classify_denied(html, rule, has_pdf_entry=pdf_meta is not None)
    assert denied == exp["denied"]
    assert (denied == "login_required") is exp["login"]


def test_expected_values_are_well_formed() -> None:
    for name, exp in EXPECTED.items():
        assert set(exp) == {"url", "challenge", "denied", "login", "pdf_meta"}, name
        assert exp["denied"] in (None, "login_required", "no_access"), name


@pytest.mark.parametrize("case", DOI_CASES, ids=[c["input"] for c in DOI_CASES])
def test_normalize_doi_matches_shared_cases(case: dict[str, str]) -> None:
    assert normalize_doi(case["input"]) == case["expected"]
