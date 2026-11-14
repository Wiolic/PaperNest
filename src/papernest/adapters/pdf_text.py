"""PDF / docx 文字抽取（规格 04 第 4 节）。"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from papernest.adapters.base import PdfText
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import normalize_doi

SCANNED_CHAR_LIMIT = 50  # R09
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s\"'<>]+")


def normalize_text(s: str) -> str:
    """换行统一 LF，去控制字符（保留 \\n、\\t），NFC；连字符断行不合并。"""
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    return unicodedata.normalize("NFC", _CTRL_RE.sub("", s)).rstrip()


def find_dois(text: str) -> list[str]:
    """从文本里找 DOI，归一化后去重保序。"""
    seen: dict[str, None] = {}
    for m in _DOI_RE.finditer(text):
        doi = normalize_doi(m.group(0))
        if doi:
            seen.setdefault(doi, None)
    return list(seen)


def _not_supported(path: Path, reason: str, message: str | None = None) -> PaperNestError:
    return PaperNestError(
        ErrorCode.NOT_SUPPORTED,
        message or f"无法读取文件 {path.name}：{reason}",
        {"path": str(path), "reason": reason},
    )


def _missing_dep(extra: str, package: str) -> PaperNestError:
    return PaperNestError(
        ErrorCode.NOT_SUPPORTED,
        f"缺少依赖 {package}，请运行 `uv sync --extra {extra}` 安装",
        {"package": package},
    )


def _build(pages: list[str], page_count: int, truncated: bool) -> PdfText:
    chars = sum(len(p.strip()) for p in pages)
    return PdfText(
        pages=pages,
        page_count=page_count,
        char_count=chars,
        is_scanned=chars < SCANNED_CHAR_LIMIT,
        truncated=truncated,
    )


class PdfiumExtractor:
    def extract(
        self, path: Path, *, max_chars: int | None = None, max_pages: int | None = None
    ) -> PdfText:
        path = Path(path)
        ext = path.suffix.lower()
        if ext == ".pdf":
            return self._pdf(path, max_chars, max_pages)
        if ext == ".docx":
            return self._docx(path, max_chars)
        if ext == ".doc":
            raise _not_supported(path, "legacy_doc", "不支持旧版 .doc，请另存为 .docx 或 PDF")
        raise _not_supported(
            path, "unsupported_extension", f"不支持的文件类型：{ext or '无扩展名'}"
        )

    @staticmethod
    def _pdf(path: Path, max_chars: int | None, max_pages: int | None) -> PdfText:
        try:
            import pypdfium2 as pdfium
        except ImportError as e:
            raise _missing_dep("pdf", "pypdfium2") from e
        try:
            doc = pdfium.PdfDocument(str(path))
        except (pdfium.PdfiumError, OSError) as e:
            raise _not_supported(path, str(e) or "打不开（加密或损坏）") from e
        pages: list[str] = []
        truncated = False
        used = 0
        try:
            total = len(doc)
            limit = total if max_pages is None else min(total, max_pages)
            if limit < total:
                truncated = True
            for i in range(limit):
                page = doc[i]
                try:
                    tp = page.get_textpage()
                    try:
                        raw = tp.get_text_range()
                    finally:
                        tp.close()
                finally:
                    page.close()
                text = normalize_text(raw)
                if max_chars is not None and used + len(text) > max_chars:
                    text = text[: max(0, max_chars - used)]
                    pages.append(text)
                    truncated = True
                    break
                used += len(text)
                pages.append(text)
        except pdfium.PdfiumError as e:
            raise _not_supported(path, str(e) or "解析失败") from e
        finally:
            doc.close()
        return _build(pages, total, truncated)

    @staticmethod
    def _docx(path: Path, max_chars: int | None) -> PdfText:
        try:
            import docx
        except ImportError as e:
            raise _missing_dep("pdf", "python-docx") from e
        try:
            document = docx.Document(str(path))
        except Exception as e:  # python-docx 对坏文件抛的异常类型不固定
            raise _not_supported(path, str(e) or "打不开（损坏）") from e
        parts = [p.text for p in document.paragraphs]
        for table in document.tables:
            for row in table.rows:
                parts.extend(cell.text for cell in row.cells)
        text = normalize_text("\n".join(parts))
        truncated = False
        if max_chars is not None and len(text) > max_chars:
            text = text[:max_chars]
            truncated = True
        return _build([text], 1, truncated)
