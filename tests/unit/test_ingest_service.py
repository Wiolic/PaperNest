"""入库服务：回归用例同名测试、落盘原子性、上传、扫描规则（规格 05 第 12.2 节）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from papernest.core import library as library_mod
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import sha256_file
from papernest.core.note_io import read_note
from papernest.core.vocab import Vocab
from papernest.services.ingest import (
    IngestParams,
    IngestReport,
    add_to_inbox,
    plan_ingest,
    sanitize_filename,
)
from papernest.services.jobs import run_foreground
from tests.helpers.ingest_env import FX, Env, make_env
from tests.helpers.ingest_fixture import load_llm_responses


@pytest.fixture
def env(small_lib_path: Path, tmp_path: Path) -> Env:
    return make_env(small_lib_path, tmp_path)


def go(env: Env, params: IngestParams) -> IngestReport:
    rec = run_foreground(env.ctx, "ingest", params.model_dump(mode="json"), console=False)
    assert rec.status == "succeeded", rec.error
    assert rec.result is not None
    return IngestReport.model_validate(rec.result)


def note(env: Env, ck: str) -> Any:
    lib = env.ctx.library
    return read_note(lib.note_path(ck), lib.config.note.sections)


def library_files(root: Path) -> set[str]:
    return {
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() and ".papernest" not in p.relative_to(root).parts
    }


# ---- 回归用例 ----


def test_scanned_pdf_flagged_not_silently_skipped(env: Env) -> None:
    report = go(env, env.solo("c12"))
    assert len(report.review) == 1 and not report.skipped and not report.errors
    item = env.ctx.state.review_get(report.review[0])
    assert item is not None and item.kind == "needs_ocr"
    assert item.payload["chars"] < 50
    assert env.llm.count() == 0
    assert env.ctx.state.ledger_list()[0].outcome == "pending_review"


def test_si_extension_case_normalized(env: Env) -> None:
    report = go(env, env.solo("c04", "c04_si"))
    ck = FX.by_id("c04").expect["citekey"]
    assert report.ingested[0].si == [f"{ck}_SI.pdf"]
    assert (env.ctx.library.papers_dir / f"{ck}_SI.pdf").is_file()
    assert not [p for p in env.ctx.library.papers_dir.iterdir() if p.suffix == ".PDF"]


def test_multiple_si_same_extension_no_overwrite(env: Env) -> None:
    go(env, env.solo("c05", "c05_si1", "c05_si2", "c05_si3"))
    ck = FX.by_id("c05").expect["citekey"]
    names = sorted(p.name for p in env.ctx.library.si_files(ck))
    assert names == [f"{ck}_SI.pdf", f"{ck}_SI2.pdf", f"{ck}_SI3.docx"]
    contents = {p.read_bytes() for p in env.ctx.library.si_files(ck)}
    assert len(contents) == 3  # 没有互相覆盖


def test_ingest_from_meta_checks_non_journal_and_missing_year(env: Env) -> None:
    before = set(env.ctx.library.list_citekeys())
    report = go(env, env.solo("c13", "c14", name="meta"))
    kinds = sorted(env.ctx.state.review_get(i).kind for i in report.review)  # type: ignore[union-attr]
    assert kinds == ["metadata_missing", "non_journal"]
    assert not report.ingested
    assert set(env.ctx.library.list_citekeys()) == before  # 不生成 unknown- citekey


def test_include_non_journal_flag_ingests_it(env: Env) -> None:
    env.ctx.crossref = None
    params = env.solo("c13", name="nj").model_copy(update={"skip_non_journal": False})
    report = go(env, params)
    # 非期刊被放行后仍因年份、期刊缺失进审核，而不是直接生成 unknown- citekey
    item = env.ctx.state.review_get(report.review[0])
    assert item is not None and item.kind == "metadata_missing"


@pytest.mark.parametrize(
    ("kind", "venue", "word"),
    [
        ("conference", "Proceedings of the Fictional Symposium", "Conf"),
        ("preprint", "FictRxiv", "Preprint"),
        ("chapter", "Handbook of Imaginary Chemistry", "Chapter"),
        ("book", "Imaginary Press", "Book"),
        ("thesis", "University of Nowhere", "Thesis"),
    ],
)
def test_non_journal_scholarly_types_ingest_with_entry_type_and_fallback_word(
    env: Env, kind: str, venue: str, word: str
) -> None:
    env.ctx.crossref = None
    env.llm.responses["c01"] = {
        **env.llm.responses["c01"],
        "entry_type": kind,
        "journal": venue,
        "journal_abbr": "ShouldNotBeUsed",
    }
    journals_before = [j.name for j in Vocab.load(env.lib / "vocab").journals]
    report = go(env, env.solo("c01", name=f"nj-{kind}"))
    assert len(report.ingested) == 1 and not report.review
    ck = report.ingested[0].citekey
    assert ck.split("-")[1] == word
    n = note(env, ck)
    assert n.paper.entry_type == kind and n.paper.journal == venue
    # 出处不由 LLM 建议缩写、不收编进期刊词表
    assert [j.name for j in Vocab.load(env.lib / "vocab").journals] == journals_before


def test_non_journal_type_uses_vocab_abbr_when_venue_listed(env: Env) -> None:
    env.ctx.crossref = None
    env.llm.responses["c01"] = {
        **env.llm.responses["c01"],
        "entry_type": "preprint",
        "journal": "Journal of the American Chemical Society",
    }
    report = go(env, env.solo("c01", name="nj-vocab"))
    assert "-JACS-" in report.ingested[0].citekey


def test_other_without_venue_goes_unknown_and_not_to_review(env: Env) -> None:
    env.ctx.crossref = None
    env.llm.responses["c01"] = {
        **env.llm.responses["c01"],
        "entry_type": "other",
        "journal": None,
    }
    params = env.solo("c01", name="nj-other").model_copy(update={"skip_non_journal": False})
    report = go(env, params)
    ck = report.ingested[0].citekey
    assert ck.split("-")[1] == "unknown"
    assert note(env, ck).paper.entry_type == "other"


def test_skip_non_journal_only_skips_other(env: Env) -> None:
    env.ctx.crossref = None
    env.llm.responses["c01"] = {**env.llm.responses["c01"], "entry_type": "other"}
    report = go(env, env.solo("c01", name="skip-other"))
    assert not report.ingested and len(report.review) == 1
    item = env.ctx.state.review_get(report.review[0])
    assert item is not None and item.kind == "non_journal"
    assert "非学术文献" in item.payload["message"]


@pytest.mark.parametrize(
    ("kind", "word"),
    [
        ("article", None),
        ("review", None),
        ("conference", "Conf"),
        ("preprint", "Preprint"),
        ("chapter", "Chapter"),
        ("book", "Book"),
        ("thesis", "Thesis"),
        ("webpage", "Web"),
        ("other", None),
    ],
)
def test_citekey_abbr_middle_word_per_entry_type(kind: str, word: str | None) -> None:
    from papernest.services.ingest_commit import citekey_abbr

    vocab = Vocab(Path("."), [], [], [], [])
    vocab.add_journal("Listed Venue", "LV", unreviewed=False)
    assert citekey_abbr(vocab, kind, "Listed Venue", None, None) == "LV"  # 词表里有就用缩写
    if kind in ("article", "review"):
        got = citekey_abbr(vocab, kind, "New Journal", "NewJ", None)
        assert got == "NewJ"
        assert [j.abbr for j in vocab.journals][-1] == "NewJ"  # 期刊照旧收编
    else:
        n = len(vocab.journals)
        assert citekey_abbr(vocab, kind, "Unlisted Venue", "Sugg", None) == word
        assert citekey_abbr(vocab, kind, None, None, None) == word
        assert len(vocab.journals) == n  # 不收编


def test_article_still_written_as_article(env: Env) -> None:
    report = go(env, env.solo("c01", name="plain-article"))
    assert note(env, report.ingested[0].citekey).paper.entry_type == "article"


def test_journal_abbr_canonical_mapping(env: Env) -> None:
    before = Vocab.load(env.lib / "vocab")
    report = go(env, env.solo("c01", "c07", name="abbr"))
    assert all("-JACS-" in i.citekey for i in report.ingested)
    after = Vocab.load(env.lib / "vocab")
    assert len(after.journals) == len(before.journals)  # 已在词表里的期刊不新增
    report2 = go(env, env.solo("c15b", name="conflict"))
    item = env.ctx.state.review_get(report2.review[0])
    assert item is not None and item.payload["reason"] == "abbr_conflict"
    assert len(Vocab.load(env.lib / "vocab").journals) == len(before.journals)


def test_citekey_collision_case_insensitive(env: Env) -> None:
    ck = FX.by_id("c01").expect["citekey"]
    trashed = env.lib / ".papernest" / "trash" / "20200101-000000-x" / "notes"
    trashed.mkdir(parents=True)
    (trashed / f"{ck.lower()}.md").write_text("x", encoding="utf-8")
    report = go(env, env.solo("c01", name="clash"))
    assert report.ingested[0].citekey == f"{ck}-2"
    # 台账里出现过的 citekey 同样不复用
    assert env.ctx.library.note_path(f"{ck}-2").is_file()


def test_unmapped_prefix_not_in_frontmatter(env: Env) -> None:
    resp = dict(load_llm_responses()["c02"])
    resp["characterization"] = ["in situ wacky probe", "unmapped: odd thing"]
    env.llm.responses["c02"] = resp
    report = go(env, env.solo("c02", name="unm"))
    p = note(env, report.ingested[0].citekey).paper
    assert p.characterization == []
    assert p.characterization_unmapped == ["in situ wacky probe", "odd thing"]
    raw = env.ctx.library.note_path(p.citekey).read_text(encoding="utf-8")
    assert "unmapped:" not in raw.replace("characterization_unmapped:", "")


def test_unmapped_characterization_enters_vocab_unreviewed(env: Env) -> None:
    resp = dict(load_llm_responses()["c02"])
    resp["characterization"] = ["in situ wacky probe", "XPS"]
    env.llm.responses["c02"] = resp
    report = go(env, env.solo("c02", name="unm2"))
    p = note(env, report.ingested[0].citekey).paper
    assert p.characterization == ["XPS"]
    assert p.characterization_unmapped == ["in situ wacky probe"]  # 笔记保留原文
    # 去掉前缀的方法名以 unreviewed 进词表，并随入库写出 characterization.yaml
    assert "wacky probe" in env.ctx.vocab.unreviewed_items()["characterization"]
    disk = Vocab.load(env.lib / "vocab")
    assert "wacky probe" in disk.unreviewed_items()["characterization"]


def test_orphan_si_word_documents_text_extraction(env: Env) -> None:
    report = go(env, env.solo("c17b", name="orph"))
    item = env.ctx.state.review_get(report.review[0])
    assert item is not None and item.payload["candidate_title"].startswith("Layered oxide")
    assert env.llm.count("c17b") == 1


def test_inbox_clear_goes_to_trash_with_confirmation(env: Env) -> None:
    params = env.solo("c01", name="batch", inbox=True)
    src = Path(params.sources[0]) / "cobalt-ketone-hydrogenation.pdf"
    sha = sha256_file(src)
    go(env, params)
    assert not src.exists() and not src.parent.exists()
    trashed = list((env.lib / ".papernest" / "trash").glob("*-ingest-inbox*/inbox/batch/*.pdf"))
    assert len(trashed) == 1 and sha256_file(trashed[0]) == sha


def test_external_source_untouched_even_for_duplicates(env: Env) -> None:
    from tests.helpers.ingest_fixture import tree_snapshot

    before = tree_snapshot(env.src.external_root)
    go(env, IngestParams(sources=[env.src.external_root]))
    assert tree_snapshot(env.src.external_root) == before


# ---- 原子性 ----


@pytest.mark.parametrize("point", ["copy_pdf", "write_text", "write_note"])
def test_ingest_is_atomic_on_failure(env: Env, monkeypatch: pytest.MonkeyPatch, point: str) -> None:
    lib_root = env.lib
    before = library_files(lib_root)
    vocab_before = (lib_root / "vocab" / "journals.yaml").read_bytes()
    real_replace = library_mod._replace_with_retry  # noqa: SLF001
    real_sha = library_mod.sha256_file

    def boom_replace(src: Path, dest: Path) -> None:
        if point == "write_text" and dest.suffix == ".txt":
            raise OSError("注入：写 text 失败")
        if point == "write_note" and dest.suffix == ".md":
            raise OSError("注入：写笔记失败")
        real_replace(src, dest)

    def boom_sha(path: Path) -> str:
        if point == "copy_pdf" and Path(path).name.startswith("."):
            raise OSError("注入：复制 PDF 失败")
        return real_sha(path)

    monkeypatch.setattr(library_mod, "_replace_with_retry", boom_replace)
    monkeypatch.setattr(library_mod, "sha256_file", boom_sha)
    report = go(env, env.solo("c15a", name="atomic"))
    assert report.errors and not report.ingested
    ck = FX.by_id("c15a").expect["citekey"]
    assert not [p for p in library_files(lib_root) - before if ck in p]
    assert library_files(lib_root) - before <= {p for p in library_files(lib_root) if "solo" in p}
    assert not list(lib_root.rglob(".*.tmp"))
    entry = env.ctx.state.ledger_list()[0]
    assert entry.outcome == "error"
    assert env.ctx.index.sync() is not None
    assert ck not in {c for c, _ in env.ctx.index.all_titles()}
    # 词表改动随失败一起丢弃
    assert (lib_root / "vocab" / "journals.yaml").read_bytes() == vocab_before
    assert env.ctx.vocab.journal("Journal of Fictional Materials Chemistry") is None


def test_vocab_saved_only_after_success(env: Env) -> None:
    go(env, env.solo("c15a", name="ok"))
    j = Vocab.load(env.lib / "vocab").journal("Journal of Fictional Materials Chemistry")
    assert j is not None and j.unreviewed


def test_crossref_unavailable_still_ingests_with_warning(env: Env) -> None:
    class Down:
        def by_doi(self, doi: str) -> Any:
            raise PaperNestError(ErrorCode.EXTERNAL_SERVICE, "down")

        def search_title(self, title: str, *, threshold: float) -> Any:
            raise PaperNestError(ErrorCode.EXTERNAL_SERVICE, "down")

    env.ctx.crossref = Down()  # type: ignore[assignment]
    report = go(env, env.solo("c01", name="down"))
    assert report.ingested and any("不可用" in w for w in report.ingested[0].warnings)


# ---- 扫描规则 ----


def test_scan_rules(env: Env, tmp_path: Path) -> None:
    root = tmp_path / "scan"
    (root / "电镜资料").mkdir(parents=True)
    (root / "sub" / "deep").mkdir(parents=True)
    pdf = env.src.path("c01").read_bytes()
    for rel in ("a-long-enough-name.pdf", "电镜资料/x.pdf", "sub/Upper.PDF", "sub/deep/d.pdf"):
        (root / rel).write_bytes(pdf)
    (root / ".hidden.pdf").write_bytes(pdf)
    (root / "~$tmp.docx").write_bytes(pdf)
    (root / "empty.pdf").write_bytes(b"")
    (root / "notes.txt").write_text("x")
    names = {
        f.path.relative_to(root).as_posix()
        for f in plan_ingest(env.ctx, IngestParams(sources=[root])).files
    }
    assert names == {"a-long-enough-name.pdf", "sub/Upper.PDF", "sub/deep/d.pdf"} or names == {
        "a-long-enough-name.pdf",
        "sub/Upper.PDF",
    }  # 内容相同的文件仍列在计划里；同批重复只是状态不同
    flat = plan_ingest(env.ctx, IngestParams(sources=[root], recursive=False))
    assert [f.name for f in flat.files] == ["a-long-enough-name.pdf"]


def test_library_internals_never_scanned(env: Env) -> None:
    plan = plan_ingest(env.ctx, IngestParams(sources=[env.lib]))
    # 库根作为来源时只扫 inbox/，不会把 papers/ 再入一遍
    assert all(env.lib / "inbox" in f.path.parents for f in plan.files)
    assert plan.files  # inbox 里有 c01、c06


def test_missing_source_path_errors(env: Env, tmp_path: Path) -> None:
    with pytest.raises(PaperNestError) as ei:
        plan_ingest(env.ctx, IngestParams(sources=[tmp_path / "nope"]))
    assert ei.value.code == ErrorCode.SOURCE_MISSING


def test_single_file_source(env: Env) -> None:
    plan = plan_ingest(env.ctx, IngestParams(sources=[env.src.path("c02")]))
    assert [f.name for f in plan.files] == ["no-doi-lithium-sulfur.pdf"]


# ---- 上传 ----


def test_upload_filename_sanitized_and_no_overwrite(env: Env) -> None:
    ctx = env.ctx
    p = add_to_inbox(ctx, "../../evil/..\\paper<>:?.PDF", b"one")
    assert p.parent == env.lib / "inbox" and p.name == "paper.pdf"
    assert add_to_inbox(ctx, "other.pdf", b"one") == p  # 相同内容不重复写
    p2 = add_to_inbox(ctx, "paper.pdf", b"two")
    p3 = add_to_inbox(ctx, "paper.pdf", b"three")
    assert (p2.name, p3.name) == ("paper (2).pdf", "paper (3).pdf")
    assert p.read_bytes() == b"one"
    for bad in ("CON.pdf", "nul", "  ..  ", "", "\x01\x02", "COM1.txt"):
        got = add_to_inbox(ctx, bad, bad.encode() + b"-data")
        assert got.name.startswith("upload-"), (bad, got.name)
    assert sanitize_filename("a b .pdf ", b"") == "a b.pdf"
    # 上传的文件落在 inbox 内，之后能被入库扫描到
    assert all(env.lib / "inbox" in q.parents for q in (p, p2, p3))


def test_upload_goes_through_atomic_write(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Path] = []
    real = type(env.ctx.library).atomic_write

    def spy(self: Any, path: Path, data: Any) -> None:
        calls.append(path)
        real(self, path, data)

    monkeypatch.setattr(type(env.ctx.library), "atomic_write", spy)
    add_to_inbox(env.ctx, "x.pdf", b"data")
    assert [c.name for c in calls] == ["x.pdf"]


def test_internal_error_traceback_goes_to_job_log(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from papernest.services import ingest as ingest_mod

    def boom(*_a: Any, **_k: Any) -> None:
        raise TypeError("'NoneType' object is not subscriptable")

    monkeypatch.setattr(ingest_mod, "extract_with_cache", boom)
    rec = run_foreground(
        env.ctx, "ingest", env.solo("c15a", name="tb").model_dump(mode="json"), console=False
    )
    report = IngestReport.model_validate(rec.result)
    assert report.errors and report.errors[0].code == ErrorCode.INTERNAL.value
    text = "\n".join(line.text for line in env.ctx.state.job_logs(rec.id))
    assert "Traceback" in text and "TypeError" in text


def test_llm_repair_and_retry_events_logged_and_counted(env: Env) -> None:
    from tests.helpers.ingest_fixture import FixtureLLM

    class Noisy(FixtureLLM):
        def complete_json(self, *a: Any, **k: Any) -> Any:
            on_event = k.get("on_event")
            if on_event is not None:
                on_event("重试 1：choices 为空")
                on_event("修正轮 1：JSON 解析失败：Expecting value")
            return super().complete_json(*a, **k)

    env.ctx.llm = Noisy()
    rec = run_foreground(env.ctx, "ingest", env.solo("c02").model_dump(mode="json"), console=False)
    assert rec.status == "succeeded", rec.error
    report = IngestReport.model_validate(rec.result)
    assert report.llm_calls == 3 and report.llm_repair_rounds == 1
    texts = [line.text for line in env.ctx.state.job_logs(rec.id)]
    assert any("修正轮 1：JSON 解析失败" in t and t.startswith("[") for t in texts), texts
    assert any("重试 1：choices 为空" in t for t in texts)


def test_strip_heading_echo_from_section_body() -> None:
    from papernest.services.ingest_commit import strip_heading_echo

    h = "值得追的参考文献"
    assert strip_heading_echo(h, "值得追的参考文献：1) Smith 2020") == "1) Smith 2020"
    assert strip_heading_echo(h, f"{h}: 1) Smith 2020") == "1) Smith 2020"
    assert strip_heading_echo(h, f"{h}\n1) Smith 2020") == "1) Smith 2020"
    assert strip_heading_echo(h, "1) Smith 2020") == "1) Smith 2020"
    assert strip_heading_echo(h, h) == h
