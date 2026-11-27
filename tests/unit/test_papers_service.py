"""services/papers 与 paper list/show/search/open 命令。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from papernest.core.errors import PaperNestError
from papernest.core.index import SearchQuery
from papernest.interfaces.cli.main import app
from papernest.services import papers
from papernest.services.context import ServiceContext

CK = "2024-ACSNano-Quantum-Dot-Array"  # 有主文件与两个 SI
CK2 = "2023-JACS-Nickel-Catalyst-Selective"
runner = CliRunner()


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    yield c
    c.close()


def _code(e: pytest.ExceptionInfo[PaperNestError]) -> str:
    return e.value.code


def test_list_and_search(ctx: ServiceContext) -> None:
    res = papers.list_papers(ctx, SearchQuery(limit=3))
    assert res.library_total == 12 and len(res.items) == 3
    hit = papers.search_papers(ctx, "Quantum", limit=5)
    assert CK in [r.citekey for r in hit.items]


def test_show_paper(ctx: ServiceContext) -> None:
    d = papers.show_paper(ctx, CK)
    assert d.paper.citekey == CK and d.body
    assert d.main_file is not None and d.main_file.endswith(f"{CK}.pdf")
    assert [Path(p).name for p in d.si_files] == [f"{CK}_SI.pdf", f"{CK}_SI2.docx"]
    assert papers.show_paper(ctx, CK2).si_files == []
    with pytest.raises(PaperNestError) as e:
        papers.show_paper(ctx, "2099-No-Such-Paper")
    assert _code(e) == "citekey_not_found"
    with pytest.raises(PaperNestError) as e:
        papers.show_paper(ctx, "../evil")
    assert _code(e) == "citekey_invalid"


def test_paper_file_path(ctx: ServiceContext) -> None:
    assert papers.paper_file_path(ctx, CK).name == f"{CK}.pdf"
    assert papers.paper_file_path(ctx, CK, si=1).name == f"{CK}_SI.pdf"
    assert papers.paper_file_path(ctx, CK, si=2).name == f"{CK}_SI2.docx"
    for si, code in ((3, "source_missing"), (0, "invalid_argument")):
        with pytest.raises(PaperNestError) as e:
            papers.paper_file_path(ctx, CK, si=si)
        assert _code(e) == code
    with pytest.raises(PaperNestError) as e:
        papers.paper_file_path(ctx, "2099-No-Such-Paper")
    assert _code(e) == "citekey_not_found"
    # 无主文件的条目
    ctx.library.main_file(CK2)  # 存在
    (ctx.library.papers_dir / f"{CK2}.pdf").unlink()
    with pytest.raises(PaperNestError) as e:
        papers.paper_file_path(ctx, CK2)
    assert _code(e) == "source_missing"


def test_paper_file_by_name_exact_only(ctx: ServiceContext, small_lib_path: Path) -> None:
    assert papers.paper_file_by_name(ctx, CK, f"{CK}.md").parent == ctx.library.notes_dir
    assert papers.paper_file_by_name(ctx, CK, f"{CK}.pdf").name == f"{CK}.pdf"
    assert papers.paper_file_by_name(ctx, CK, f"{CK}_SI2.docx").name == f"{CK}_SI2.docx"
    secret = small_lib_path / "papernest.toml"
    bad = [
        "../papernest.toml",
        "..\\papernest.toml",
        f"../papers/{CK}.pdf",
        str(secret),
        f"{CK2}.pdf",  # 别篇的文件名
        f"{CK}.PDF",
        f"{CK}.pdf ",
        "",
    ]
    for name in bad:
        with pytest.raises(PaperNestError) as e:
            papers.paper_file_by_name(ctx, CK, name)
        assert _code(e) == "citekey_not_found", name
    with pytest.raises(PaperNestError) as e:
        papers.paper_file_by_name(ctx, "../x", "a")
    assert _code(e) == "citekey_invalid"


# ---- CLI ----


def _run(lib: Path, *args: str) -> tuple[int, str]:
    r = runner.invoke(app, ["--library", str(lib), *args])
    return r.exit_code, r.stdout


def test_cli_paper_show_json_superset(small_lib_path: Path) -> None:
    code, out = _run(small_lib_path, "paper", "show", CK, "--json")
    d = json.loads(out)
    assert code == 0 and d["paper"]["citekey"] == CK and d["sections"]
    assert d["main_file"].endswith(".pdf") and len(d["si_files"]) == 2


def test_cli_paper_search(small_lib_path: Path) -> None:
    code, out = _run(small_lib_path, "paper", "search", "Quantum", "--limit", "5", "--json")
    d = json.loads(out)
    assert code == 0 and CK in [r["citekey"] for r in d["items"]]
    code, out = _run(small_lib_path, "paper", "search", "Quantum")
    assert code == 0 and CK in out
    code, _ = _run(small_lib_path, "paper", "search", "x", "--limit", "0")
    assert code == 2


def test_cli_paper_open(small_lib_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import papernest.interfaces.cli.commands.paper as cli_paper

    opened: list[Path] = []
    monkeypatch.setattr(cli_paper, "open_path", opened.append)
    code, out = _run(small_lib_path, "paper", "open", CK, "--json")
    assert code == 0 and json.loads(out)["path"].endswith(f"{CK}.pdf")
    assert [p.name for p in opened] == [f"{CK}.pdf"]
    code, out = _run(small_lib_path, "paper", "open", CK, "--si", "2")
    assert code == 0 and out.strip().endswith("_SI2.docx")
    assert opened[-1].name == f"{CK}_SI2.docx"
    n = len(opened)
    code, out = _run(small_lib_path, "paper", "open", CK, "--print-only", "--json")
    assert code == 0 and len(opened) == n and json.loads(out)["path"].endswith(".pdf")
    code, out = _run(small_lib_path, "paper", "open", CK, "--si", "9", "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "source_missing"
    code, out = _run(small_lib_path, "paper", "open", "2099-No-Such-Paper", "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "citekey_not_found"
    assert len(opened) == n
