from __future__ import annotations

from pathlib import Path

import docx
import pytest

from papernest.adapters.pdf_text import PdfiumExtractor, find_dois, normalize_text
from papernest.core.errors import ErrorCode, PaperNestError
from tests.helpers.minipdf import write_pdf

LONG = "Hello world this is a sufficiently long line of sample text for the page."


def test_multi_page(tmp_path: Path) -> None:
    p = write_pdf(tmp_path / "a.pdf", [LONG, "Second page text " * 4])
    r = PdfiumExtractor().extract(p)
    assert r.page_count == 2 and len(r.pages) == 2
    assert LONG in r.pages[0] and "Second page text" in r.pages[1]
    assert r.char_count == sum(len(x.strip()) for x in r.pages)
    assert not r.is_scanned and not r.truncated
    assert r.text() == r.pages[0] + "\n\n" + r.pages[1]


def test_scanned_pdf_flagged_not_silently_skipped(tmp_path: Path) -> None:
    r = PdfiumExtractor().extract(write_pdf(tmp_path / "s.pdf", ["", ""]))
    assert r.page_count == 2 and r.char_count == 0 and r.is_scanned
    short = PdfiumExtractor().extract(write_pdf(tmp_path / "t.pdf", ["tiny"]))
    assert short.is_scanned


def test_truncation(tmp_path: Path) -> None:
    p = write_pdf(tmp_path / "a.pdf", [LONG, LONG, LONG])
    r = PdfiumExtractor().extract(p, max_chars=100)
    assert r.truncated and r.char_count <= 100 and r.page_count == 3
    r2 = PdfiumExtractor().extract(p, max_pages=1)
    assert r2.truncated and len(r2.pages) == 1 and r2.page_count == 3
    r3 = PdfiumExtractor().extract(p, max_chars=10_000, max_pages=3)
    assert not r3.truncated


def test_corrupt_pdf_raises(tmp_path: Path) -> None:
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf at all")
    with pytest.raises(PaperNestError) as ei:
        PdfiumExtractor().extract(bad)
    assert ei.value.code == ErrorCode.NOT_SUPPORTED
    assert ei.value.details["path"] == str(bad)


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(PaperNestError) as ei:
        PdfiumExtractor().extract(tmp_path / "nope.pdf")
    assert ei.value.code == ErrorCode.NOT_SUPPORTED


def test_uppercase_extension(tmp_path: Path) -> None:
    p = write_pdf(tmp_path / "a.PDF", [LONG])
    assert not PdfiumExtractor().extract(p).is_scanned


def test_orphan_si_word_documents_text_extraction(tmp_path: Path) -> None:
    d = docx.Document()
    d.add_paragraph("Supporting information paragraph about membranes.")
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text = "cell one"
    t.cell(0, 1).text = "cell two"
    path = tmp_path / "SI.DOCX"
    d.save(str(path))
    r = PdfiumExtractor().extract(path)
    assert r.page_count == 1
    assert "Supporting information paragraph" in r.pages[0]
    assert "cell one" in r.pages[0] and "cell two" in r.pages[0]
    cut = PdfiumExtractor().extract(path, max_chars=10)
    assert cut.truncated and len(cut.pages[0]) <= 10


def test_doc_and_other_extensions_not_supported(tmp_path: Path) -> None:
    for name in ("old.doc", "x.txt", "noext"):
        f = tmp_path / name
        f.write_bytes(b"x")
        with pytest.raises(PaperNestError) as ei:
            PdfiumExtractor().extract(f)
        assert ei.value.code == ErrorCode.NOT_SUPPORTED
    f = tmp_path / "OLD.DOC"
    f.write_bytes(b"x")
    with pytest.raises(PaperNestError) as ei:
        PdfiumExtractor().extract(f)
    assert ".docx" in ei.value.message


def test_corrupt_docx_raises(tmp_path: Path) -> None:
    f = tmp_path / "bad.docx"
    f.write_bytes(b"nope")
    with pytest.raises(PaperNestError):
        PdfiumExtractor().extract(f)


def test_normalize_text() -> None:
    assert normalize_text("a\r\nb\rc\x00d\x07e\tf   \n") == "a\nb\ncde\tf"
    assert normalize_text("exam-\nple") == "exam-\nple"  # 连字符断行不合并


def test_find_dois() -> None:
    text = (
        "See (doi:10.5555/ABC.1). Also https://doi.org/10.5555/abc.1, and "
        "[10.5555/x(y)z] then 10.5555/second.2; end."
    )
    assert find_dois(text) == ["10.5555/abc.1", "10.5555/x(y)z", "10.5555/second.2"]
    assert find_dois("nothing here") == []
