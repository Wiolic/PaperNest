"""网页条目的数据模型（10b 第 1 节，第 0b 段）：url/accessed、归一化、导出、索引、doctor。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from papernest.core.models import EntryType, Note, normalize_url
from papernest.core.note_io import dump_note, parse_note
from papernest.services import doctor, exports
from papernest.services.context import ServiceContext
from papernest.services.papers import PaperSelection
from tests.unit.test_models import make_paper

CK = "2024-Web-Safety-Guidance"
URL = "https://example.org/guide/safety?lang=en&v=2"


def _web(**over: Any) -> Any:
    data: dict[str, Any] = dict(
        citekey=CK,
        title="Safety guidance",
        authors=["Example Standards Institute"],
        journal="Example Portal",
        entry_type="webpage",
        url=URL,
        accessed=date(2025, 3, 14),
    )
    data.update(over)
    return make_paper(**data)


# ---- normalize_url ----


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("https://Example.ORG/Path", "https://example.org/Path"),
        ("HTTP://example.org:80/a", "http://example.org/a"),
        ("https://example.org:443/a", "https://example.org/a"),
        ("https://example.org:8443/a", "https://example.org:8443/a"),
        ("https://example.org/a#frag", "https://example.org/a"),
        (
            "https://example.org/a/?q=1&b=2#x",
            "https://example.org/a/?q=1&b=2",
        ),  # 保留查询串与尾斜杠
        ("https://example.org", "https://example.org"),
        ("  <https://example.org/x>  ", "https://example.org/x"),
        ("ftp://example.org/x", None),
        ("javascript:alert(1)", None),
        ("example.org/x", None),
        ("https:///x", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_url(raw: str | None, want: str | None) -> None:
    assert normalize_url(raw) == want


# ---- frontmatter 读写 ----


def test_url_and_accessed_written_after_doi_unquoted() -> None:
    text = dump_note(Note(paper=_web(doi="10.1/x")))
    lines = text.split("\n")
    keys = [ln.split(":", 1)[0] for ln in lines[1 : lines.index("---", 1)]]
    assert keys[keys.index("doi") + 1 : keys.index("doi") + 3] == ["url", "accessed"]
    assert "accessed: 2025-03-14\n" in text  # 不带引号
    note = parse_note(text, [])
    assert note.paper.url == URL and note.paper.accessed == date(2025, 3, 14)
    assert note.paper.entry_type == EntryType.WEBPAGE
    assert dump_note(note) == text  # 确定性


def test_optional_keys_omitted_when_empty_and_old_notes_read() -> None:
    text = dump_note(Note(paper=make_paper()))
    assert "url" not in text and "accessed" not in text
    assert "\nurl:" not in text and "\naccessed:" not in text
    note = parse_note(text, [])
    assert note.paper.url is None and note.paper.accessed is None


def test_url_normalized_on_read_and_other_types_may_have_url() -> None:
    p = make_paper(url="HTTPS://Example.org:443/a#x")
    assert p.url == "https://example.org/a"
    assert make_paper(entry_type="article", doi="10.1/x", url=URL).url == URL


def test_accessed_quoted_string_and_datetime_accepted() -> None:
    assert make_paper(accessed="2025-03-14").accessed == date(2025, 3, 14)
    from datetime import datetime

    assert make_paper(accessed=datetime(2025, 3, 14, 8, 0)).accessed == date(2025, 3, 14)


# ---- Library：主文件 html ----


def test_main_file_matches_html_exactly(tmp_path: Path) -> None:
    from papernest.core.library import Library

    lib = Library.create(tmp_path / "lib", "t")
    (lib.root / "papers").mkdir(exist_ok=True)
    (lib.papers_dir / f"{CK}.html").write_text("<html></html>", encoding="utf-8")
    (lib.papers_dir / f"{CK}-2.pdf").write_bytes(b"%PDF")  # 另一篇，不能被前缀匹配带走
    assert lib.main_file(CK) == lib.papers_dir / f"{CK}.html"
    assert lib.main_file(f"{CK}-2") == lib.papers_dir / f"{CK}-2.pdf"
    assert lib.main_file("2024-Web-Safety") is None


# ---- 导出 ----


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[ServiceContext]:
    from papernest.core.library import Library
    from papernest.core.note_io import write_note

    Library.create(tmp_path / "lib", "t")
    c = ServiceContext.open(tmp_path / "lib")
    write_note(c.library.note_path(CK), Note(paper=_web()))
    both = make_paper(
        citekey="2024-Nature-Has-Doi-And-Url", doi="10.1/x", url=URL, journal="Nature"
    )
    write_note(c.library.note_path(both.citekey), Note(paper=both))
    only_url = make_paper(citekey="2024-Nature-Only-Url", url=URL, journal="Nature")
    write_note(c.library.note_path(only_url.citekey), Note(paper=only_url))
    yield c
    c.close()


def test_bib_webpage_and_other_with_url(ctx: ServiceContext) -> None:
    text = exports.export_bib(ctx, PaperSelection(citekeys=[CK])).read_text(encoding="utf-8")
    assert text.startswith(f"@misc{{{CK},")
    assert "howpublished = {Example Portal}" in text
    assert f"url = {{{URL}}}" in text  # 网址不转义
    assert "urldate = {2025-03-14}" in text
    art = exports.export_bib(ctx, PaperSelection(citekeys=["2024-Nature-Has-Doi-And-Url"]))
    t2 = art.read_text(encoding="utf-8")
    assert t2.startswith("@article{") and f"url = {{{URL}}}" in t2 and "urldate" not in t2


def test_ris_webpage_and_other_with_url(ctx: ServiceContext) -> None:
    ris = exports.export_ris(ctx, PaperSelection(citekeys=[CK])).read_text(encoding="utf-8")
    assert ris.startswith("TY  - ELEC\n")
    assert "T2  - Example Portal\n" in ris
    assert f"UR  - {URL}\n" in ris
    assert "Y2  - 2025/03/14\n" in ris
    assert "DO  - " not in ris
    both = exports.export_ris(ctx, PaperSelection(citekeys=["2024-Nature-Has-Doi-And-Url"]))
    t = both.read_text(encoding="utf-8")
    assert "UR  - https://doi.org/10.1/x\n" in t and f"UR  - {URL}\n" in t  # 两条都写
    assert "Y2  - " not in t


# ---- 索引 ----


def test_index_has_url_and_accessed_columns(ctx: ServiceContext) -> None:
    ctx.index.sync()
    row = ctx.index.get(CK)
    assert row is not None
    assert row.url == URL and row.accessed == "2025-03-14" and row.entry_type == "webpage"
    plain = ctx.index.get("2024-Nature-Only-Url")
    assert plain is not None and plain.url == URL and plain.accessed is None


def test_old_index_schema_is_rebuilt(ctx: ServiceContext) -> None:
    ctx.index.sync()
    conn = ctx.index._connect()  # noqa: SLF001
    conn.execute("UPDATE meta SET value='3' WHERE key='schema_version'")
    conn.commit()
    ctx.index.close()
    ctx.index.sync()
    assert ctx.index.get(CK) is not None


# ---- doctor ----


def test_doctor_webpage_incomplete(ctx: ServiceContext) -> None:
    from papernest.core.note_io import write_note

    bad = _web(citekey="2024-Web-No-Url", url=None)
    bad2 = _web(citekey="2024-Web-No-Date", accessed=None)
    for p in (bad, bad2):
        write_note(ctx.library.note_path(p.citekey), Note(paper=p))
    issues = [i for i in doctor.check(ctx).issues if i.code == "webpage_incomplete"]
    assert len(issues) == 1 and issues[0].severity == "warning"
    assert sorted(issues[0].citekeys) == ["2024-Web-No-Date", "2024-Web-No-Url"]
