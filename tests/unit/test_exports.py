"""services/exports（规格 07 第 6 节）。数据全为虚构。"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from openpyxl import load_workbook

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import Note, Paper, Section
from papernest.core.note_io import write_note
from papernest.services import exports
from papernest.services.context import ServiceContext
from papernest.services.papers import PaperSelection

CK = "2024-ACSNano-Quantum-Dot-Array"  # 有主文件与两个 SI


def _paper(ck: str, **kw: object) -> Paper:
    data: dict[str, object] = {
        "citekey": ck,
        "title": f"Title of {ck}",
        "authors": ["Alice Smith", "Bob Jones"],
        "year": None if ck.startswith("unknown") else int(ck[:4]),
        "journal": "Nature",
        "doi": None,
        "volume": None,
        "issue": None,
        "pages": None,
        "entry_type": "article",
        "type": "experimental",
        "tags": [],
        "keywords": [],
        "methods": "",
        "characterization": [],
        "characterization_unmapped": [],
        "system": "",
        "status": "unread",
        "rating": None,
        "related": [],
        "si_files": [],
        "added": "2025-01-01T00:00:00",
    }
    data.update(kw)
    return Paper.model_validate(data)


def _add(ctx: ServiceContext, ck: str, body: str = "正文。", **kw: object) -> None:
    note = Note(
        paper=_paper(ck, **kw),
        sections=[Section(id=None, heading="三句话总结", content=body)],
    )
    write_note(ctx.library.note_path(ck), note)


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    yield c
    c.close()


@pytest.fixture
def blank(tmp_path: Path) -> Iterator[ServiceContext]:
    from papernest.core.library import Library

    Library.create(tmp_path / "lib", "t")
    c = ServiceContext.open(tmp_path / "lib")
    yield c
    c.close()


def _read(p: Path) -> str:
    data = p.read_bytes()
    assert b"\r" not in data
    return data.decode("utf-8")


# ---- 最小 bib 解析（测试用；不引新依赖） ----


def _parse_bib(text: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for m in re.finditer(r"@(\w+)\{([^,\s]+),", text):
        i, depth, j = m.end(), 1, m.end()
        while depth:
            c = text[j]
            if c == "\\":
                j += 2
                continue
            depth += (c == "{") - (c == "}")
            j += 1
        fields: dict[str, str] = {"@type": m.group(1)}
        for fm in re.finditer(r"(\w+) = \{", text[i:j]):
            k, d, p = fm.group(1), 1, i + fm.end()
            s = p
            while d:
                c = text[p]
                if c == "\\":
                    p += 2
                    continue
                d += (c == "{") - (c == "}")
                p += 1
            fields[k] = text[s : p - 1]
        out[m.group(2)] = fields
    return out


def _unescape(s: str) -> str:
    s = s.replace(r"\textbackslash{}", "\x00").replace(r"\textasciitilde{}", "~")
    s = s.replace(r"\textasciicircum{}", "^")
    s = re.sub(r"\\([&%$#_{}])", r"\1", s)
    return s.replace("\x00", "\\")


# ---- BibTeX ----


def test_bib_export_roundtrip_with_braces(ctx: ServiceContext) -> None:
    title = "Ni-Fe & 50% {Co} oxide: a_b ~ c^2 $x$ #1 \\ done"
    _add(
        ctx,
        "2024-JACS-Special-Chars",
        title=title,
        authors=["Ludwig van der Waals", "Ana de la Cruz", "Acme and Sons"],
        volume="12",
        issue="3",
        pages="100-110",
        doi="10.1000/abc_1",
    )
    path = exports.export_bib(ctx, PaperSelection(citekeys=["2024-JACS-Special-Chars", CK]))
    assert path == ctx.library.root / "exports" / "library.bib"
    parsed = _parse_bib(_read(path))
    assert set(parsed) == {"2024-JACS-Special-Chars", CK}
    e = parsed["2024-JACS-Special-Chars"]
    assert e["@type"] == "article"
    assert _unescape(e["title"].removeprefix("{").removesuffix("}")) == title  # 外层花括号保大小写
    assert e["title"].startswith("{") and e["title"].endswith("}")
    assert e["author"] == r"Ludwig van der Waals and Ana de la Cruz and {Acme and Sons}"
    assert (e["volume"], e["number"], e["pages"]) == ("12", "3", "100-110")
    # DOI 原样写出，不转义下划线（EndNote 回导会把 `\_` 读进 DOI，10e 验收发现）
    assert e["doi"] == "10.1000/abc_1" and e["journal"] == "Nature"
    assert "volume" not in parsed[CK]


def test_bib_entry_types_and_name(ctx: ServiceContext) -> None:
    _add(ctx, "2024-X-Book-Case", entry_type="book")
    _add(ctx, "2024-X-Misc-Case", entry_type="preprint")
    path = exports.export_bib(
        ctx, PaperSelection(citekeys=["2024-X-Book-Case", "2024-X-Misc-Case"]), "mine"
    )
    assert path.name == "mine.bib"
    parsed = _parse_bib(_read(path))
    assert parsed["2024-X-Book-Case"]["@type"] == "book"
    assert parsed["2024-X-Misc-Case"]["@type"] == "misc"
    with pytest.raises(PaperNestError) as e:
        exports.export_bib(ctx, PaperSelection(), "../evil")
    assert e.value.code == ErrorCode.INVALID_ARGUMENT


def test_export_nothing_selected_fails(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as e:
        exports.export_ris(ctx, PaperSelection(citekeys=["2099-No-Such"]))
    assert e.value.code == ErrorCode.INVALID_ARGUMENT


# ---- RIS ----


_TYPE_MAP = [
    # entry_type, BibTeX 类型, 出处字段, RIS TY, RIS 出处标签
    ("article", "article", "journal", "JOUR", "JO"),
    ("review", "article", "journal", "JOUR", "JO"),
    ("conference", "inproceedings", "booktitle", "CPAPER", "T2"),
    ("preprint", "misc", "howpublished", "UNPB", "T2"),
    ("chapter", "incollection", "booktitle", "CHAP", "T2"),
    ("book", "book", "publisher", "BOOK", "PB"),
    ("thesis", "phdthesis", "school", "THES", "PB"),
    ("webpage", "misc", "howpublished", "ELEC", "T2"),
    ("other", "misc", "howpublished", "GEN", "T2"),
]


@pytest.mark.parametrize(("kind", "bib", "venue", "ty", "tag"), _TYPE_MAP)
def test_bib_and_ris_mapping_per_entry_type(
    ctx: ServiceContext, kind: str, bib: str, venue: str, ty: str, tag: str
) -> None:
    ck = f"2024-X-Map-{kind.capitalize()}"
    _add(ctx, ck, entry_type=kind, journal="Venue Name")
    sel = PaperSelection(citekeys=[ck])
    e = _parse_bib(_read(exports.export_bib(ctx, sel)))[ck]
    assert e["@type"] == bib and e[venue] == "Venue Name"
    others = {"journal", "booktitle", "howpublished", "publisher", "school"} - {venue}
    assert not others & set(e)
    ris = _read(exports.export_ris(ctx, sel))
    assert ris.startswith(f"TY  - {ty}\n") and f"{tag}  - Venue Name\n" in ris
    for other_tag in {"JO", "T2", "PB"} - {tag}:
        assert f"{other_tag}  - " not in ris


def test_split_person_name_cases() -> None:
    split = exports.split_person_name
    assert split("Junhua Wang") == {"family": "Wang", "given": "Junhua"}
    assert split("Johannes van der Waals") == {"family": "van der Waals", "given": "Johannes"}
    assert split("Ana de la Cruz") == {"family": "de la Cruz", "given": "Ana"}
    assert split("John Smith Jr.") == {"family": "Smith", "given": "John", "suffix": "Jr."}
    assert split("John Smith, Jr.") == {"family": "Smith", "given": "John", "suffix": "Jr."}
    assert split("Smith, John, III") == {"family": "Smith", "given": "John", "suffix": "III"}
    assert split("W. A. Goddard III") == {"family": "Goddard", "given": "W. A.", "suffix": "III"}
    assert split("Madonna") == {"literal": "Madonna"}
    assert split("Smith Jr.") == {"literal": "Smith Jr."}
    assert split("王小明") == {"literal": "王小明"}
    assert split("Wang Xiaoming 王") == {"literal": "Wang Xiaoming 王"}
    for org in (
        "Acme and Sons",
        "Stanford University",
        "ATLAS Collaboration",
        "Nobel Consortium",
        "Catalysis Group",
        "Fictional Institute",
        "Imaginary LABORATORY",
    ):
        assert split(org) == {"literal": org}
    assert split("Alexander Anderson") == {
        "family": "Anderson",
        "given": "Alexander",
    }  # 含 and 的人名
    assert split("Wang, Junhua") == {"family": "Wang", "given": "Junhua"}
    assert split("  Ada   Lovelace ") == {"family": "Lovelace", "given": "Ada"}


def test_ris_author_cases() -> None:
    ris_author = exports.ris_author

    assert ris_author("Junhua Wang") == "Wang, Junhua"
    assert ris_author("Geoffrey I. N. Waterhouse") == "Waterhouse, Geoffrey I. N."
    assert ris_author("Jean-Christophe Charlier") == "Charlier, Jean-Christophe"
    assert ris_author("Chaya Ben Yehuda") == "Yehuda, Chaya Ben"
    assert ris_author("Wang, Junhua") == "Wang, Junhua"
    assert ris_author("Ludwig van Beethoven") == "van Beethoven, Ludwig"
    assert ris_author("Ludwig van der Waals") == "van der Waals, Ludwig"
    assert ris_author("W. A. Goddard III") == "Goddard, W. A., III"
    assert ris_author("Smith Jr.") == "Smith Jr."
    assert ris_author("Acme and Sons") == "Acme and Sons"
    assert ris_author("John Smith Jr.") == "Smith, John, Jr."
    assert ris_author("Madonna") == "Madonna"
    assert ris_author("李明") == "李明"


def test_ris_author_lines_vl_is_sp_ep(ctx: ServiceContext) -> None:
    _add(ctx, "2024-X-Authors", authors=["Junhua Wang", "Madonna"], doi="10.1000/ok.1")
    _add(ctx, "2024-X-Pages", volume="12", issue="3", pages="1234–1240")
    _add(ctx, "2024-X-Single", pages="e5678")
    _add(ctx, "2024-X-NoDoi", doi=None)
    path = exports.export_ris(
        ctx,
        PaperSelection(
            citekeys=["2024-X-Authors", "2024-X-Pages", "2024-X-Single", "2024-X-NoDoi"]
        ),
    )
    blocks = {
        m.group(1): b for b in _read(path).split("\n\n") if (m := re.search(r"citekey: (\S+)", b))
    }
    first, pages = blocks["2024-X-Authors"], blocks["2024-X-Pages"]
    single, second = blocks["2024-X-Single"], blocks["2024-X-NoDoi"]
    assert [ln for ln in first.splitlines() if ln.startswith("AU")] == [
        "AU  - Wang, Junhua",
        "AU  - Madonna",
    ]
    tags = [ln[:2] for ln in pages.splitlines()]
    assert tags == ["TY", "AU", "AU", "TI", "JO", "VL", "IS", "SP", "EP", "PY", "N1", "ER"]
    assert "VL  - 12" in pages and "IS  - 3" in pages
    assert "SP  - 1234" in pages and "EP  - 1240" in pages
    assert "SP  - e5678" in single and "EP  -" not in single
    assert "VL  -" not in first and "SP  -" not in first
    assert "TY  - JOUR" in first and "JO  - Nature" in first and "PY  - 2024" in first
    assert "DO  - 10.1000/ok.1" in first and "UR  - https://doi.org/10.1000/ok.1" in first
    assert "N1  - citekey: 2024-X-Authors" in first and first.rstrip().endswith("ER  -")
    assert "DO  -" not in second and "UR  -" not in second


# ---- 文件夹 ----


def test_export_folder_rules(ctx: ServiceContext, tmp_path: Path) -> None:
    dest = tmp_path / "out"
    with pytest.raises(PaperNestError) as e:
        exports.plan_export_folder(ctx, PaperSelection(), dest)
    assert e.value.code == ErrorCode.INVALID_ARGUMENT
    for bad in (ctx.library.root, ctx.library.root / "papers", ctx.library.root / "notes" / "x"):
        with pytest.raises(PaperNestError) as e:
            exports.plan_export_folder(ctx, PaperSelection(citekeys=[CK]), bad)
        assert e.value.code == ErrorCode.INVALID_ARGUMENT

    src = ctx.library.main_file(CK)
    assert src is not None
    before = src.read_bytes()
    plan = exports.plan_export_folder(
        ctx, PaperSelection(citekeys=[CK, "2023-JACS-Nickel-Catalyst-Selective"]), dest
    )
    assert not dest.exists()  # plan 不写
    written = exports.apply_export_folder(ctx, plan)
    assert (dest / src.name).read_bytes() == before and src.exists()
    assert (dest / f"{CK}.md").is_file() and len(written) == len(plan.items)
    # 缺主文件的列警告；同名可覆盖
    assert any("缺少主文件" in w for w in plan.warnings) or ctx.library.main_file(
        plan.items[-1].citekey
    )
    exports.apply_export_folder(ctx, plan)
    # exports/ 下允许
    ok = exports.plan_export_folder(
        ctx, PaperSelection(citekeys=[CK]), ctx.library.root / "exports" / "f"
    )
    assert ok.items


def test_export_folder_missing_files_warned(ctx: ServiceContext, tmp_path: Path) -> None:
    _add(ctx, "2024-X-Nofile")
    plan = exports.plan_export_folder(
        ctx, PaperSelection(citekeys=["2024-X-Nofile"]), tmp_path / "o"
    )
    assert any("2024-X-Nofile" in w and "主文件" in w for w in plan.warnings)
    assert [i.kind for i in plan.items] == ["readable"]


# ---- 可读笔记 ----


def test_make_readable_frontmatter_boundary(ctx: ServiceContext) -> None:
    long = "Nafion membrane " * 12 + "https://doi.org/10.1000/" + "x" * 80 + " 中文" * 40
    body = f"{long}\n\n---\n\n水平线之后也是正文 " + "word " * 30
    _add(ctx, "2024-X-Dashes", body=body, title="A --- B " + "long title " * 10)
    sel = PaperSelection(citekeys=["2024-X-Dashes"])
    (path,) = exports.export_readable(ctx, sel)
    assert path == ctx.library.root / "exports" / "readable" / "2024-X-Dashes.md"
    text = _read(path)
    lines = text.split("\n")
    end = lines.index("---", 1)
    fm = lines[: end + 1]
    assert any(ln.startswith("title:") and "A --- B" in ln for ln in fm)  # 没被折
    assert "## 三句话总结" in lines
    body_lines = lines[end + 1 :]
    assert "---" in body_lines  # 水平线原样保留
    width = ctx.library.config.note.readable_wrap
    for ln in body_lines:
        if "doi.org" in ln:
            assert ln.strip().startswith("https://doi.org") and ln.strip().count(" ") == 0
        else:
            assert len(ln) <= width, ln
    assert not any(t in ("Na", "fion") for ln in body_lines for t in ln.split())
    # 源笔记不变
    assert (
        "title of" not in ctx.library.note_path("2024-X-Dashes").read_text(encoding="utf-8").lower()
    )


def test_wrap_line_rules() -> None:
    out = exports.wrap_line("aaa bbb ccc ddd", 7)
    assert out == ["aaa bbb", "ccc ddd"]
    assert exports.wrap_line("x " + "y" * 20 + " z", 8) == ["x", "y" * 20, "z"]
    assert all(len(s) <= 5 for s in exports.wrap_line("中文" * 10, 5))


# ---- INDEX / KEYWORDS ----


def test_index_count_with_digit_leading_citekeys(blank: ServiceContext) -> None:
    for ck in ("2020-A-One", "2021-B-Two", "2021-B-Two-2", "unknown-C-Three"):
        _add(blank, ck)
    path = exports.export_index(blank)
    text = _read(path)
    assert "共 4 篇" in text
    rows = [ln for ln in text.splitlines() if ln.startswith("| 20") or ln.startswith("| unknown")]
    assert len(rows) == 4


def test_index_line_format_and_si_mark(ctx: ServiceContext) -> None:
    text = _read(exports.export_index(ctx))
    line = next(ln for ln in text.splitlines() if ln.startswith(f"| {CK} "))
    cells = [c.strip() for c in line.strip("|").split("|")]
    assert cells[0] == CK and cells[1] == "2024" and cells[-1] == "PDF+Word"
    assert "共 12 篇" in text


def test_index_export_escapes_pipes(blank: ServiceContext) -> None:
    _add(blank, "2024-X-Pipes", title="A | B --- C", tags=["x|y", "z"])
    text = _read(exports.export_index(blank))
    line = next(ln for ln in text.splitlines() if "2024-X-Pipes" in ln)
    assert r"A \| B --- C" in line and r"x\|y, z" in line
    assert len(re.split(r"(?<!\\)\|", line.strip())) == 8  # 6 个单元格


def test_keyword_index_counts_from_structured_lists(blank: ServiceContext) -> None:
    _add(
        blank,
        "2024-X-One",
        tags=["膜"],
        keywords=["Ir(III), Ru(IV) oxide", "b", "a"],
        characterization=["XPS"],
    )
    _add(
        blank,
        "2024-X-One-2",
        tags=["膜", "催化"],
        keywords=["a", "b", "c"],
        characterization=["XPS", "TEM"],
    )
    _add(blank, "2024-X-Three", keywords=["a"])
    text = _read(exports.export_keywords(blank))
    assert "## 受控标签" in text and "## 自由关键词" in text and "## 表征方法" in text
    kw = text.split("## 自由关键词")[1].split("## 表征方法")[0]
    entries = [ln for ln in kw.splitlines() if ln.startswith("- ")]
    assert entries == [
        "- **a** (3) — 2024-X-One, 2024-X-One-2, 2024-X-Three",
        "- **b** (2) — 2024-X-One, 2024-X-One-2",  # X 与 X-2 前缀互不吞并
        "- **Ir(III), Ru(IV) oxide** (1) — 2024-X-One",  # 逗号不切；同次数按码点序，大写在前
        "- **c** (1) — 2024-X-One-2",
    ]
    assert "- **膜** (2) — 2024-X-One, 2024-X-One-2" in text
    assert "- **XPS** (2)" in text and "（暂无）" not in text


def test_keyword_index_empty_sections(blank: ServiceContext) -> None:
    _add(blank, "2024-X-Bare")
    assert _read(exports.export_keywords(blank)).count("（暂无）") == 3


# ---- xlsx ----


def test_export_xlsx(ctx: ServiceContext) -> None:
    _add(ctx, "2024-X-Wide", title="长" * 80, tags=["a", "b"], rating=4, doi="10.1000/w")
    path = exports.export_xlsx(ctx, PaperSelection(citekeys=["2024-X-Wide", CK]), "sheet")
    assert path.name == "sheet.xlsx"
    ws = load_workbook(path).active
    assert ws is not None
    header = [c.value for c in ws[1]]
    assert header == [
        "citekey",
        "标题",
        "作者",
        "期刊",
        "年份",
        "DOI",
        "类型",
        "体系",
        "tags",
        "keywords",
        "status",
        "rating",
    ]
    assert ws.freeze_panes == "A2"
    assert ws.max_row == 3
    row = next(r for r in ws.iter_rows(min_row=2, values_only=True) if r[0] == "2024-X-Wide")
    assert row[2] == "Alice Smith; Bob Jones" and row[8] == "a; b" and row[11] == 4
    assert ws.column_dimensions["B"].width == 60
    assert ws.column_dimensions["A"].width < 60
