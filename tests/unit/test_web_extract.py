"""网页抽取与分流（规格 10b 第 3 节）：纯函数，样例为虚构内容。"""

from __future__ import annotations

import builtins
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from papernest.adapters.base import FetchedPage
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.web_extract import (
    TOO_SHORT_REASON,
    classify_fetched,
    extract_web,
    strip_site_suffix,
)

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "web"
NOW = datetime(2026, 12, 9, 12, 0)


def page(
    html: str | bytes,
    *,
    url: str = "https://www.example.org/docs/a",
    charset: str | None = "utf-8",
    ctype: str = "text/html",
) -> FetchedPage:
    body = html.encode("utf-8") if isinstance(html, str) else html
    return FetchedPage(
        final_url=url, status=200, content_type=ctype, charset=charset, body=body, fetched_at=NOW
    )


def _ld(blob: str) -> str:
    return f'<script type="application/ld+json">{blob}</script>'


def fixture(name: str, **kw: Any) -> FetchedPage:
    return page((FIX / name).read_bytes(), **kw)


def doc(head: str, body: str = "") -> str:
    para = "<p>" + "This fictional paragraph pads the body text so extraction has enough. " * 3
    return (
        f"<html><head><meta charset='utf-8'>{head}</head>"
        f"<body><article>{body}{para}</p></article></body></html>"
    )


# ---- 样例页 ----


def test_tech_doc() -> None:
    ex = extract_web(fixture("tech_doc.html"))
    assert ex.title == "Configuration Guide"  # trafilatura 取正文 h1，不带站点尾缀
    assert ex.site_name == "Example Widget Toolkit Docs"
    assert ex.year == 2024  # 只有 modified 时间
    assert ex.authors == []
    assert len(ex.text) > 500
    assert ex.doi_hint is None and ex.pdf_hint is None


def test_notice_gbk_declared_in_meta() -> None:
    ex = extract_web(fixture("notice_gbk.html", charset=None))
    assert ex.title == "关于开展示范区能源转型自查的通知"
    assert ex.authors == ["示范区管理办公室"]  # 机构作者原样
    assert ex.site_name == "示范区管理办公室网站"
    assert "示范区管理办公室组织各有关单位" in ex.text
    assert len(ex.text) > 500


def test_notice_gbk_declared_in_header() -> None:
    ex = extract_web(fixture("notice_gbk.html", charset="gbk"))
    assert "示范区" in (ex.title or "")


def test_news() -> None:
    ex = extract_web(fixture("news.html", url="https://news.example.com/2023/pilot"))
    assert ex.title == "Pilot programme to expand to three more regions"  # og:title
    assert ex.site_name == "Example Daily"
    assert ex.authors == ["Jane Q. Reporter"]
    assert ex.year == 2023


def test_paper_landing_fixture() -> None:
    ex = extract_web(fixture("paper_landing.html", url="https://journal.example.org/a/1"))
    assert ex.title == "A fictional catalyst study"
    assert ex.authors == ["Doe, Jane", "Roe, Richard"]
    assert ex.site_name == "Example Press"
    assert ex.year == 2022
    assert ex.doi_hint == "10.5555/example.2022.001"
    assert ex.pdf_hint == "https://journal.example.org/pdf/example.2022.001.pdf"


def test_js_shell_text_empty() -> None:
    ex = extract_web(fixture("js_shell.html"))
    assert len(ex.text) < 50


# ---- 元数据优先级 ----


def test_title_priority() -> None:
    h = (
        "<meta name='citation_title' content='CT'><meta property='og:title' content='OG'>"
        "<title>TT</title>"
    )
    assert extract_web(page(doc(h))).title == "CT"
    h = "<meta property='og:title' content='OG'><title>TT</title>"
    assert extract_web(page(doc(h))).title == "OG"
    # 无 citation/og：trafilatura 标题（取自 <h1>/<title> 之一）
    assert extract_web(page(doc("<title>TT</title>", "<h1>Heading</h1>"))).title in {
        "Heading",
        "TT",
    }
    # 最后后备 <title>：正文无标题、trafilatura 拿不到时用 <title>
    ex = extract_web(page("<html><head><title>Only Title</title></head><body></body></html>"))
    assert ex.title == "Only Title"


def test_og_title_site_suffix_stripped() -> None:
    # 真实验收：NIST 的 og:title 带 "| NIST"
    h = (
        "<meta property='og:title' content='Standards Released | NIST'>"
        "<meta property='og:site_name' content='NIST'>"
    )
    assert extract_web(page(doc(h))).title == "Standards Released"
    # 尾缀不是站点名时不动
    h = "<meta property='og:title' content='A | B'><meta property='og:site_name' content='NIST'>"
    assert extract_web(page(doc(h))).title == "A | B"


def test_trafilatura_author_must_appear_verbatim(monkeypatch: pytest.MonkeyPatch) -> None:
    import papernest.services.web_extract as we

    real = we._tf_fields

    def fake(tf: Any, html: str, url: str) -> dict[str, str | None]:
        d = real(tf, html, url)
        d["author"] = "Set Authorizer Authorizer Callback; Jane Writer"
        return d

    monkeypatch.setattr(we, "_tf_fields", fake)
    ex = extract_web(page(doc("", "<p>By JANE WRITER. Call set_authorizer(cb).</p>")))
    assert ex.authors == ["Jane Writer"]  # 猜出来的"人名"原文里没有，丢掉


def test_title_missing_warns() -> None:
    ex = extract_web(page("<html><head></head><body></body></html>"))
    assert ex.title is None and ex.warnings


def test_authors_priority() -> None:
    h = (
        "<meta name='citation_author' content='A One'><meta name='citation_author' "
        "content='B Two'><meta name='author' content='Org'>"
    )
    assert extract_web(page(doc(h))).authors == ["A One", "B Two"]
    assert extract_web(page(doc("<meta name='author' content='Org Name'>"))).authors == ["Org Name"]
    assert extract_web(page(doc(""))).authors == []


def test_authors_trafilatura_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    import trafilatura

    real = trafilatura.bare_extraction

    class Doc:
        title = None
        author = "X Y; Z W"
        sitename = None
        date = None
        text = "t"

    monkeypatch.setattr(trafilatura, "bare_extraction", lambda *a, **k: Doc())
    # 作者须在原文里逐字出现才采用（验收裁决）
    assert extract_web(page(doc("", "<p>By X Y and Z W</p>"))).authors == ["X Y", "Z W"]
    monkeypatch.setattr(trafilatura, "bare_extraction", real)


def test_site_name_priority() -> None:
    h = (
        "<meta property='og:site_name' content='OGS'>"
        "<meta name='citation_publisher' content='CP'><meta name='DC.publisher' content='DP'>"
    )
    assert extract_web(page(doc(h))).site_name == "OGS"
    h = "<meta name='citation_publisher' content='CP'><meta name='DC.publisher' content='DP'>"
    assert extract_web(page(doc(h))).site_name == "CP"
    assert extract_web(page(doc("<meta name='DC.publisher' content='DP'>"))).site_name == "DP"


def test_site_name_trafilatura_then_host(monkeypatch: pytest.MonkeyPatch) -> None:
    import trafilatura

    class Doc:
        title = None
        author = None
        sitename = "TFSite"
        date = "2020-01-02"
        text = "t"

    real = trafilatura.bare_extraction
    monkeypatch.setattr(trafilatura, "bare_extraction", lambda *a, **k: Doc())
    ex = extract_web(page(doc("")))
    assert ex.site_name == "TFSite" and ex.year == 2020  # 日期的 trafilatura 后备
    monkeypatch.setattr(trafilatura, "bare_extraction", real)
    ex2 = extract_web(page(doc(""), url="https://www.example.org/x"))
    assert ex2.site_name == "example.org"  # 主机名去 www.


def test_year_priority() -> None:
    both = (
        "<meta property='article:published_time' content='2019-05-01'>"
        "<meta property='article:modified_time' content='2024-01-01'>"
    )
    assert extract_web(page(doc(both))).year == 2019
    h = "<meta name='citation_publication_date' content='2018/03/04'>" + both
    assert extract_web(page(doc(h))).year == 2018
    assert (
        extract_web(page(doc("<meta property='article:modified_time' content='2024-01-01'>"))).year
        == 2024
    )
    ld = _ld('{"@type":"Article","dateModified":"2021-07-08"}')
    assert extract_web(page(doc(ld))).year == 2021
    ld2 = _ld('{"datePublished":"2017-01-02","dateModified":"2021-07-08"}')
    assert extract_web(page(doc(ld2))).year == 2017
    assert extract_web(page(doc(""))).year is None
    assert extract_web(page(doc("<meta name='citation_date' content='sometime'>"))).year is None


def test_doi_hint_forms() -> None:
    assert (
        extract_web(page(doc("<meta name='dc.identifier' content='doi:10.1000/ABC.1'>"))).doi_hint
        == "10.1000/abc.1"
    )
    h = "<meta name='DC.identifier' content='https://doi.org/10.1000/xyz'>"
    assert extract_web(page(doc(h))).doi_hint == "10.1000/xyz"
    # 非 DOI 形态的 identifier 不算
    assert extract_web(page(doc("<meta name='dc.identifier' content='ISBN 123'>"))).doi_hint is None


# ---- 标题尾缀 ----


@pytest.mark.parametrize(
    ("title", "site", "expected"),
    [
        ("Guide - Example Docs", "Example Docs", "Guide"),
        ("Guide | Example Docs", "example docs", "Guide"),
        ("Guide – Example Docs", "Example Docs", "Guide"),
        ("Guide — Example Docs", "Example Docs", "Guide"),
        ("通知_示范区网站", "示范区网站", "通知"),
        ("Guide - Other Site", "Example Docs", "Guide - Other Site"),
        ("Part 1 - Part 2", None, "Part 1 - Part 2"),
        ("Example Docs", "Example Docs", "Example Docs"),
    ],
)
def test_strip_site_suffix(title: str, site: str | None, expected: str) -> None:
    assert strip_site_suffix(title, site) == expected


def test_title_tag_fallback_strips_suffix() -> None:
    html = (
        "<html><head><meta property='og:site_name' content='Example Docs'>"
        "<title>Guide - Example Docs</title></head><body></body></html>"
    )
    assert extract_web(page(html)).title == "Guide"
    html2 = html.replace("Example Docs</title>", "Elsewhere</title>")
    assert extract_web(page(html2)).title == "Guide - Elsewhere"


# ---- trafilatura 缺失 ----


def test_trafilatura_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def fake(name: str, *a: Any, **k: Any) -> Any:
        if name.split(".")[0] == "trafilatura":
            raise ImportError("no trafilatura")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(PaperNestError) as ei:
        extract_web(page(doc("")))
    assert ei.value.code == ErrorCode.NOT_SUPPORTED
    assert "web" in ei.value.message


def test_pdf_page_skips_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    ex = extract_web(page(b"%PDF-1.7", ctype="application/pdf", charset=None))
    assert ex.text == "" and ex.site_name == "example.org"


# ---- 分流 ----


def test_route_pdf() -> None:
    p = page(b"%PDF-1.7", ctype="application/pdf", charset=None)
    r = classify_fetched(p, extract_web(p), min_text_chars=500)
    assert r.kind == "pdf"


def test_route_paper_landing_by_doi_and_pdf_url() -> None:
    p = fixture("paper_landing.html", url="https://journal.example.org/a/1")
    r = classify_fetched(p, extract_web(p), min_text_chars=500)
    assert r.kind == "paper_landing" and r.doi_hint == "10.5555/example.2022.001"
    assert r.pdf_hint
    only_pdf = page(doc("<meta name='citation_pdf_url' content='https://x.example.org/a.pdf'>"))
    r2 = classify_fetched(only_pdf, extract_web(only_pdf), min_text_chars=0)
    assert r2.kind == "paper_landing" and r2.doi_hint is None


def test_route_landing_takes_priority_over_too_short() -> None:
    p = page("<html><head><meta name='citation_doi' content='10.1000/a'></head></html>")
    assert classify_fetched(p, extract_web(p), min_text_chars=500).kind == "paper_landing"


def test_route_too_short() -> None:
    p = fixture("js_shell.html")
    r = classify_fetched(p, extract_web(p), min_text_chars=500)
    assert r.kind == "too_short"
    assert r.reason == TOO_SHORT_REASON
    assert "另存为 PDF" in (r.reason or "")


@pytest.mark.parametrize("name", ["tech_doc.html", "notice_gbk.html", "news.html"])
def test_route_webpage(name: str) -> None:
    p = fixture(name, charset=None)
    r = classify_fetched(p, extract_web(p), min_text_chars=500)
    assert r.kind == "webpage" and r.reason is None


def test_route_threshold_respected() -> None:
    p = fixture("tech_doc.html")
    ex = extract_web(p)
    assert classify_fetched(p, ex, min_text_chars=len(ex.text)).kind == "webpage"
    assert classify_fetched(p, ex, min_text_chars=len(ex.text) + 1).kind == "too_short"
