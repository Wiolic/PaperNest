"""10c 的索引口径：has_pdf 只认 PDF 主文件、has_research_note、min_rating 筛选。"""

from __future__ import annotations

from pathlib import Path

from papernest.core.index import SearchQuery
from papernest.services.context import ServiceContext
from papernest.services.paper_edit import PaperEdit, apply_edit_paper

A = "2021-JACS-Ruthenium-Acid-Stability"
B = "2023-JACS-Nickel-Catalyst-Selective"


def keys(ctx: ServiceContext, **q: object) -> set[str]:
    return {r.citekey for r in ctx.index.search(SearchQuery(limit=100, **q)).items}  # type: ignore[arg-type]


def test_has_pdf_means_main_file_is_pdf(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    ctx.index.sync()
    assert A in keys(ctx, has_pdf=True)
    # 主文件换成 html（网页条目的形态）：不再算有 PDF
    (small_lib_path / "papers" / f"{A}.pdf").rename(small_lib_path / "papers" / f"{A}.html")
    ctx.index.sync()
    assert A in keys(ctx, has_pdf=False) and A not in keys(ctx, has_pdf=True)
    row = ctx.index.get(A)
    assert row is not None and not row.has_pdf
    # 主文件缺失同样不算
    (small_lib_path / "papers" / f"{A}.html").unlink()
    ctx.index.sync()
    assert A in keys(ctx, has_pdf=False)
    ctx.close()


def test_research_note_and_rating_filters(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    ctx.index.sync()
    assert keys(ctx, has_research_note=True) == set()
    apply_edit_paper(ctx, A, PaperEdit(research_note="想法", rating=5))
    apply_edit_paper(ctx, B, PaperEdit(rating=4))
    assert keys(ctx, has_research_note=True) == {A}
    assert A not in keys(ctx, has_research_note=False)
    assert keys(ctx, min_rating=5) == {A}
    assert {A, B} <= keys(ctx, min_rating=4)
    ctx.close()


def test_schema_upgrade_rebuilds_old_index(small_lib_path: Path) -> None:
    """旧版本的 index.db（schema_version 不符）下次打开自动重建，新列可用。"""
    ctx = ServiceContext.open(small_lib_path)
    ctx.index.sync()
    conn = ctx.index._connect()
    conn.execute("UPDATE meta SET value='4' WHERE key='schema_version'")
    conn.commit()
    ctx.close()
    ctx2 = ServiceContext.open(small_lib_path)
    ctx2.index.sync()
    row = ctx2.index.get(A)
    assert row is not None and row.has_research_note is False
    ctx2.close()
