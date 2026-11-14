"""阶段 3 规格第 0 节的核心层修补：每项一组测试。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import Library
from papernest.core.models import (
    LibraryConfig,
    Note,
    Section,
    is_valid_doi,
    normalize_doi,
)
from papernest.core.note_io import dump_note, parse_note
from papernest.core.state import SCHEMA_VERSION, State
from papernest.core.vocab import Vocab
from papernest.services import doctor
from papernest.services.context import ServiceContext

from .test_models import make_paper

CFG = LibraryConfig().note.sections


# ---- 2. note_io：围栏代码块 ----


def _roundtrip(n: Note) -> Note:
    text = dump_note(n)
    n2 = parse_note(text, CFG)
    assert n2 == n
    assert dump_note(n2) == text
    return n2


def test_fenced_block_with_heading_lines_roundtrips() -> None:
    n = Note(
        paper=make_paper(),
        sections=[
            Section(id="summary", heading="三句话总结", content="a\n```\n## x\ncode\n```\nb"),
            Section(id="method_points", heading="方法要点", content="~~~md\n## y\n~~~"),
        ],
    )
    n2 = _roundtrip(n)
    assert [s.heading for s in n2.sections] == ["三句话总结", "方法要点"]


def test_unclosed_fence_runs_to_end_of_file() -> None:
    n = Note(
        paper=make_paper(),
        sections=[
            Section(id="summary", heading="三句话总结", content="```\n## not a heading\n## still")
        ],
    )
    n2 = _roundtrip(n)
    assert [s.heading for s in n2.sections] == ["三句话总结"]


def test_longer_fence_not_closed_by_shorter() -> None:
    text = dump_note(Note(paper=make_paper()))
    body = "## 三句话总结\n````\n```\n## inner\n````\n## 方法要点\nok\n"
    n = parse_note(text + "\n" + body, CFG)
    assert [s.heading for s in n.sections] == ["三句话总结", "方法要点"]


# ---- 3. models：整数宽松规则 ----


def test_integers_become_strings_but_bools_and_floats_rejected() -> None:
    p = make_paper(volume=12, keywords=["2D", 3], pages=7)
    assert p.volume == "12" and p.keywords == ["2D", "3"] and p.pages == "7"
    for bad in (True, 1.5):
        with pytest.raises(ValidationError):
            make_paper(volume=bad)
    with pytest.raises(ValidationError):
        make_paper(keywords=[True])
    with pytest.raises(ValidationError):
        make_paper(year=2024.0)


def test_integer_fields_roundtrip_through_note_file() -> None:
    text = dump_note(Note(paper=make_paper()))
    text = text.replace("volume:\n", "volume: 12\n").replace("keywords: []", "keywords: [2D, 3]")
    n = parse_note(text, CFG)
    assert n.paper.volume == "12"
    assert n.paper.keywords == ["2D", "3"]
    assert 'volume: "12"' in dump_note(n)


# ---- 4. DOI ----


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://doi.org/10.1/ABC.", "10.1/abc"),
        ("doi:10.1/x)", "10.1/x"),
        ("DOI: 10.1/x;", "10.1/x"),
        ("doi.org/10.1/x", "10.1/x"),
        ("10.1016/S0000-0000(00)00000-0", "10.1016/s0000-0000(00)00000-0"),
        ("10.1/x(1)", "10.1/x(1)"),
        ("10.1/x]", "10.1/x"),
        ("N/A", None),
        ("unknown", None),
        ("", None),
        ("https://doi.org/10.1021%2Fjacs.1c00001", "10.1021/jacs.1c00001"),
    ],
)
def test_normalize_doi_rules(raw: str, expected: str | None) -> None:
    assert normalize_doi(raw) == expected
    assert make_paper(doi=raw).doi == expected


def test_is_valid_doi() -> None:
    assert is_valid_doi("10.1021/jacs.1c00001")
    assert not is_valid_doi("not a doi")
    assert not is_valid_doi(None)


def test_doctor_reports_doi_invalid(small_lib_path: Path) -> None:
    bad = make_paper(citekey="2024-JACS-Bad-Doi-Case", doi="not-a-doi")
    good = make_paper(citekey="2024-JACS-Good-Doi-Case", doi="10.1021/jacs.1c00001")
    for p in (bad, good):
        (small_lib_path / "notes" / f"{p.citekey}.md").write_text(
            dump_note(Note(paper=p)), encoding="utf-8", newline="\n"
        )
    ctx = ServiceContext.open(small_lib_path)
    try:
        report = doctor.check(ctx)
    finally:
        ctx.close()
    issues = [i for i in report.issues if i.code == "doi_invalid"]
    assert len(issues) == 1
    assert issues[0].citekeys == ["2024-JACS-Bad-Doi-Case"]
    assert issues[0].severity == "warning"


# ---- 5. 表征方法前缀 ----

_CHAR_YAML = (
    "prefixes:\n"
    "- {name: in situ, aliases: [in-situ, insitu, 原位]}\n"
    "- {name: operando, aliases: [工况下, 工况]}\n"
    "- {name: ex situ, aliases: [ex-situ, 非原位, 离线]}\n"
    "methods:\n"
    "- {name: Raman, aliases: [拉曼]}\n- {name: XAS}\n- {name: XPS}\n- {name: XRD}\n"
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("原位Raman", ("in situ Raman", True)),
        ("原位 拉曼", ("in situ Raman", True)),
        ("工况下 XAS", ("operando XAS", True)),
        ("工况XAS", ("operando XAS", True)),
        ("非原位XPS", ("ex situ XPS", True)),
        ("In-Situ XRD", ("in situ XRD", True)),
        # 西文前缀必须以空格或连字符隔开，粘连写法不是前缀
        ("insituXRD", ("insituXRD", False)),
    ],
)
def test_chinese_and_glued_prefixes(tmp_path: Path, raw: str, expected: tuple[str, bool]) -> None:
    (tmp_path / "characterization.yaml").write_text(_CHAR_YAML, encoding="utf-8")
    assert Vocab.load(tmp_path).normalize_characterization(raw) == expected


def test_prefixes_accept_plain_strings_and_write_mapping_form(tmp_path: Path) -> None:
    (tmp_path / "characterization.yaml").write_text(
        'prefixes: ["in situ", {name: operando, aliases: [工况]}]\nmethods: []\n',
        encoding="utf-8",
    )
    v = Vocab.load(tmp_path)
    assert [(p.name, p.aliases) for p in v.prefixes] == [("in situ", []), ("operando", ["工况"])]
    v.save()
    text = (tmp_path / "characterization.yaml").read_text(encoding="utf-8")
    assert "- name: in situ" in text and "aliases: [工况]" in text
    assert Vocab.load(tmp_path).prefixes == v.prefixes


def test_default_characterization_file_matches_vocab_save(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    path = lib.root / "vocab" / "characterization.yaml"
    created = path.read_bytes()
    v = Vocab.load(lib.root / "vocab")
    assert [p.name for p in v.prefixes] == ["in situ", "operando", "ex situ"]
    assert "原位" in v.prefixes[0].aliases and "非原位" in v.prefixes[2].aliases
    assert v.methods == []
    v.save()
    assert path.read_bytes() == created


# ---- 6. 配置 ----


def test_exclude_folder_names_default_empty() -> None:
    assert LibraryConfig().ingest.exclude_folder_names == []


# ---- 1. 错误码 ----


def test_every_error_code_has_http_status_except_internal() -> None:
    from papernest.interfaces.api.app import _STATUS

    missing = [c for c in ErrorCode if c != ErrorCode.INTERNAL and c not in _STATUS]
    assert missing == []


# ---- 7. state.db ----


@pytest.fixture
def state(tmp_path: Path):  # type: ignore[no-untyped-def]
    s = State(Library.create(tmp_path / "lib", "t"))
    yield s
    s.close()


def test_new_enum_values_and_tables(state: State) -> None:
    state.ledger_put("a" * 64, "x.pdf", "excluded")
    state.ledger_put("b" * 64, "y.pdf", "in_progress", detail="job1")
    assert state.review_add("needs_ocr", {"file": "scan.pdf"}).kind == "needs_ocr"
    with sqlite3.connect(state.db_path) as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(jobs)")}
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "heartbeat_at" in cols and "extract_cache" in names


def test_invalid_values_use_invalid_argument(state: State) -> None:
    with pytest.raises(PaperNestError) as ei:
        state.ledger_put("c" * 64, "z.pdf", "bogus")  # type: ignore[arg-type]
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError) as ei:
        state.review_add("bogus", {})  # type: ignore[arg-type]
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_review_resolve_error_codes(state: State) -> None:
    with pytest.raises(PaperNestError) as ei:
        state.review_resolve("nope", {}, "u")
    assert ei.value.code == ErrorCode.REVIEW_NOT_FOUND
    item = state.review_add("duplicate", {})
    state.review_resolve(item.id, {"k": 1}, "u")
    with pytest.raises(PaperNestError) as ei:
        state.review_resolve(item.id, {}, "u")
    assert ei.value.code == ErrorCode.REVIEW_CLOSED


def test_open_v1_state_db_upgrades(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    db = lib.state_dir / "state.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db) as c:
        c.executescript(
            """
            CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO meta VALUES('schema_version', '1');
            CREATE TABLE jobs(
                id TEXT PRIMARY KEY, kind TEXT, params_json TEXT, status TEXT,
                progress_done INTEGER, progress_total INTEGER, message TEXT,
                result_json TEXT, error_json TEXT, created_at TEXT, started_at TEXT,
                finished_at TEXT);
            INSERT INTO jobs(id, kind) VALUES('j1', 'ingest');
            CREATE TABLE ingest_ledger(
                sha256 TEXT PRIMARY KEY, original_name TEXT, outcome TEXT, citekey TEXT,
                detail TEXT, at TEXT);
            INSERT INTO ingest_ledger VALUES('s1', 'a.pdf', 'ingested', NULL, NULL, 't');
            """
        )
    s = State(lib)
    try:
        assert s.schema_version() == SCHEMA_VERSION
        assert s.ledger_get("s1") is not None
        s.ledger_put("s2", "b.pdf", "excluded")
        with sqlite3.connect(db) as c:
            assert "heartbeat_at" in {r[1] for r in c.execute("PRAGMA table_info(jobs)")}
            assert c.execute("SELECT id FROM jobs").fetchall() == [("j1",)]
            assert c.execute("SELECT * FROM extract_cache").fetchall() == []
    finally:
        s.close()
