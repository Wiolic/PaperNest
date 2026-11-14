"""阶段 3：旧库迁移 analyze → apply → verify 全流程（对虚构的 legacy_small）。"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from papernest.core.errors import PaperNestError
from papernest.core.library import Library
from papernest.core.note_io import read_note
from papernest.core.state import State
from papernest.interfaces.cli.main import app
from papernest.migrate import legacy, report, verify

CK1 = "2021-JACS-Cobalt-Oxide-Water-Splitting"
CK2 = "2022-NatCatal-Single-Atom-Dft"
CK3 = "2020-AdvMater-Perovskite-Film-Stability"
CK4 = "unknown-unknown-Sparse-Record"
CK5 = "2019-ACSCatal-Iridium-Oxide-Stability"
CK6 = "2023-AngewChemIntEd-Acidic-Oer-Review"
CK7 = "2022-NanoLett-Crlf-Format-Note"
CK8 = "2021-JAmChemSoc-Cobalt-Phosphide-Her"

runner = CliRunner()


def _set_mtime(path: Path, when: datetime) -> None:
    ts = when.timestamp()
    os.utime(path, (ts, ts))


@pytest.fixture
def migrated(legacy_path: Path, tmp_path: Path) -> tuple[Path, Path, Library]:
    _set_mtime(legacy_path / "notes" / f"{CK1}.md", datetime(2024, 3, 5, 13, 45, 10))
    _set_mtime(legacy_path / "notes" / f"{CK2}.md", datetime(2024, 12, 1, 8, 0, 0))
    plan = legacy.analyze(legacy_path)
    assert plan.ok, plan.blockers
    new = tmp_path / "new"
    lib = legacy.apply(plan, new)
    return legacy_path, new, lib


def _note(lib: Library, ck: str):  # type: ignore[no-untyped-def]
    return read_note(lib.note_path(ck), lib.config.note.sections).paper


# ---- analyze ----


def test_analyze_counts_and_no_blockers(legacy_path: Path) -> None:
    plan = legacy.analyze(legacy_path)
    assert plan.ok
    c = plan.counts
    assert (c["notes"], c["main_files"], c["si_files"], c["text_files"]) == (8, 8, 3, 8)
    assert c["performance_rows"] == 7 and c["reviews"] == 2
    assert plan.fixes["performance_citekey_fixed"] == 2
    assert plan.fixes["doi_placeholder_cleared"] == 1
    assert plan.fixes["unmapped_split"] == 2
    codes = {(i.code, i.citekey) for i in plan.warnings}
    assert ("authors_empty", CK4) in codes
    assert ("performance_orphan", "2018-XYZ-Missing-Paper") in codes
    assert any(i.code == "dangling_topic_ref" for i in plan.warnings)
    # 走了回退路径的笔记进"需人工看一眼"
    assert {(i.citekey) for i in plan.manual_review} == {CK1, CK3}


def test_analyze_does_not_write_anything(legacy_path: Path, tmp_path: Path) -> None:
    before = legacy.snapshot_tree(legacy_path)
    legacy.analyze(legacy_path)
    assert legacy.snapshot_tree(legacy_path) == before
    assert list(tmp_path.iterdir()) == [legacy_path]


def test_analyze_requires_notes_dir(tmp_path: Path) -> None:
    with pytest.raises(PaperNestError) as ei:
        legacy.analyze(tmp_path)
    assert ei.value.code == "source_missing"


def test_unknown_key_and_citekey_mismatch_block(legacy_path: Path) -> None:
    p = legacy_path / "notes" / f"{CK4}.md"
    p.write_text(
        p.read_text(encoding="utf-8").replace("status: read", "status: read\n新键: 值"), "utf-8"
    )
    q = legacy_path / "notes" / f"{CK5}.md"
    q.write_text(
        q.read_text(encoding="utf-8").replace(f"citekey: {CK5}", "citekey: other"), "utf-8"
    )
    plan = legacy.analyze(legacy_path)
    codes = {(i.code, i.citekey) for i in plan.blockers}
    assert ("unknown_key", CK4) in codes and ("citekey_mismatch", CK5) in codes
    assert not plan.ok
    with pytest.raises(PaperNestError):
        legacy.apply(plan, legacy_path.parent / "blocked")
    assert not (legacy_path.parent / "blocked").exists()


def test_body_change_blocks(legacy_path: Path) -> None:
    # 两个小节之间多一个空行：按小节再输出会变，必须阻断而不是悄悄改
    p = legacy_path / "notes" / f"{CK1}.md"
    p.write_text(p.read_text(encoding="utf-8").replace("\n## 研究问题", "\n\n## 研究问题"), "utf-8")
    plan = legacy.analyze(legacy_path)
    assert any(i.code == "body_changed" and i.citekey == CK1 for i in plan.blockers)


# ---- apply ----


def test_apply_field_mapping(migrated: tuple[Path, Path, Library]) -> None:
    _, _, lib = migrated
    p1 = _note(lib, CK1)
    assert p1.authors == ["Wei Li", "Anna Berg", "Chen Zhao"]
    assert (p1.year, p1.rating, p1.type, p1.entry_type) == (2021, 4, "experimental", "article")
    assert p1.characterization == ["XRD", "in situ Raman"]
    assert p1.characterization_unmapped == ["ECSA"]
    assert p1.si_files == [f"{CK1}_SI.pdf"]
    assert (p1.volume, p1.issue, p1.pages) == (None, None, None)
    assert p1.added == datetime(2024, 3, 5, 13, 45, 10)  # 同日：取旧文件 mtime 的时分秒

    p2 = _note(lib, CK2)
    assert p2.title == "Single-atom catalysts: a DFT study of CO2 reduction"
    assert "Fermi level, shift" in p2.keywords and p2.type == "computational"
    assert p2.related == [CK1]
    assert p2.added == datetime(2024, 4, 11, 0, 0, 0)  # 日期与 mtime 不同：T00:00:00

    p3 = _note(lib, CK3)
    assert p3.rating is None and p3.type == "combined" and p3.doi is None
    assert "Ni: Fe alloy" in p3.keywords
    assert p3.characterization_unmapped == ["PL decay", "TRPL"]

    p4 = _note(lib, CK4)
    assert (p4.year, p4.journal, p4.doi, p4.authors, p4.type) == (None, None, None, [], "review")

    p5 = _note(lib, CK5)
    assert p5.doi == "10.1021/acscatal.9b00001" and p5.rating == 5 and p5.type == "combined"
    assert _note(lib, CK6).type == "review"
    assert _note(lib, CK8).si_files == [f"{CK8}_SI.pdf", f"{CK8}_SI2.pdf"]


def test_apply_files(migrated: tuple[Path, Path, Library]) -> None:
    old, new, lib = migrated
    names = sorted(os.listdir(new / "papers"))
    assert f"{CK1}_SI.pdf" in names and f"{CK1}_SI.PDF" not in names  # 扩展名转小写
    assert len(names) == 11
    for n in names:
        src = (
            old
            / "papers"
            / (n if (old / "papers" / n).exists() else n.replace("_SI.pdf", "_SI.PDF"))
        )
        assert (new / "papers" / n).read_bytes() == src.read_bytes()
        assert abs((new / "papers" / n).stat().st_mtime_ns - src.stat().st_mtime_ns) < 1_000_000
    # 笔记与全文缓存换行统一为 LF；笔记 mtime 回到旧值
    assert b"\r" not in lib.note_path(CK7).read_bytes()
    assert b"\r" not in lib.text_path(CK7).read_bytes()
    old_note = old / "notes" / f"{CK1}.md"
    assert abs(lib.note_path(CK1).stat().st_mtime_ns - old_note.stat().st_mtime_ns) < 1_000_000
    assert "```text\n## 这不是小节标题\n```" in lib.note_path(CK7).read_text("utf-8")
    assert (new / "topics" / "HER-Overview.md").is_file()
    assert "虚构的课题" in (new / "profile.md").read_text("utf-8")
    assert (new / "inbox" / "pending-paper.pdf").is_file()
    assert not (new / "inbox" / ".meta_cache").exists()
    for skipped in ("INDEX.md", "KEYWORDS.md", "library.bib", "notes-readable", "scripts"):
        assert not (new / skipped).exists()
    assert lib.config.ingest.exclude_folder_names == ["电镜资料"]
    assert Library.open(new).config.library.name == "PaperNest 文献库"


def test_apply_performance(migrated: tuple[Path, Path, Library]) -> None:
    import csv

    _, new, _ = migrated
    rows = list(csv.reader((new / "data" / "performance.csv").read_text("utf-8").splitlines()))
    assert len(rows) == 8
    fixed = [r for r in rows if "AngewChemIntEd" in r[0]]
    assert [r[1] for r in fixed] == [f"{CK6}#1", f"{CK6}#2"]
    assert fixed[0][13] == "note, with comma"
    assert any(r[0] == "2018-XYZ-Missing-Paper" for r in rows)  # 找不到的原样保留


def test_apply_vocab(migrated: tuple[Path, Path, Library]) -> None:
    _, new, _ = migrated
    tags = {
        t["name"]: t for t in yaml.safe_load((new / "vocab/tags.yaml").read_text("utf-8"))["tags"]
    }
    assert tags["OER"]["unreviewed"] is False
    assert tags["oxygen evolution"]["unreviewed"] is True and tags["新标签A"]["unreviewed"] is True
    assert "Oxygen Evolution" not in tags  # 与 oxygen evolution 只差大小写，不重复收编
    js = {
        j["name"]: j
        for j in yaml.safe_load((new / "vocab/journals.yaml").read_text("utf-8"))["journals"]
    }
    jacs = js["Journal of the American Chemical Society"]
    assert jacs["abbr"] == "JACS" and jacs["top"] is True  # 冲突时取出现最多（并列取字典序小）
    assert js["Angewandte Chemie International Edition"]["abbr"] == "AngewChemIntEd"
    assert js["Nature Catalysis"]["top"] is False and js["Nature Catalysis"]["abbr"] == "NatCatal"
    ne = js["Nature Energy"]
    assert ne["abbr"] == "" and ne["top"] is True and ne["unreviewed"] is True
    ch = yaml.safe_load((new / "vocab/characterization.yaml").read_text("utf-8"))
    assert [m["name"] for m in ch["methods"]] == ["XRD", "Raman", "SEM"]
    assert ch["methods"][0]["aliases"] == ["PXRD", "powder XRD"]
    assert {p["name"] for p in ch["prefixes"]} >= {"in situ", "operando", "ex situ"}


def test_report_decisions(legacy_path: Path) -> None:
    plan = legacy.analyze(legacy_path)
    d = plan.decisions
    assert ("oxygen evolution", 2) in d["out_of_vocab_tags"]
    assert ("Oxygen Evolution", "oxygen evolution") in d["similar_tags"]
    conflict = d["journal_abbr_conflicts"][0]
    assert conflict["chosen"] == "JACS" and "JAmChemSoc" in conflict["others"]
    md = report.render_markdown(plan)
    for heading in (
        "## 1. 数量总览",
        "## 2. 阻断级问题",
        "## 5. 需要用户决定的事项",
        "## 6. 不迁移的内容",
    ):
        assert heading in md
    assert json.loads(json.dumps(report.render_json(plan)))["ok"] is True


def test_apply_state_watermarks_and_ledger(legacy_path: Path, tmp_path: Path) -> None:
    src = tmp_path / "sources"
    src.mkdir()
    a, b = src / "a.pdf", src / "b.pdf"
    a.write_bytes(b"AAA")
    b.write_bytes(b"BBB")
    (legacy_path / "scripts" / ".ingest_state.json").write_text(
        json.dumps(
            {
                str(a): {"status": "done", "citekey": CK1, "si": False},
                str(b): {"status": "skipped_non_journal", "citekey": ""},
                str(src / "gone.pdf"): {"status": "done", "citekey": CK2},
                str(src / "x.pdf"): {"status": "weird"},
            }
        ),
        "utf-8",
    )
    plan = legacy.analyze(legacy_path)
    assert (
        plan.counts["ledger_skipped_missing_source"] == 1
    )  # 只有 gone.pdf；x.pdf 因状态值不认识先被挡下
    assert plan.ledger_unmapped == {"weird": 1}
    new = tmp_path / "new"
    lib = legacy.apply(plan, new)
    st = State(lib)
    try:
        wm = st.watermark_get("PEM催化剂")
        assert wm is not None and wm.last_scanned == "2026-07-01"
        assert wm.history == [{"date": "2026-06-01", "journals": ["Nature Energy"], "note": "首次"}]
        import hashlib

        e1 = st.ledger_get(hashlib.sha256(b"AAA").hexdigest())
        assert e1 is not None and (e1.outcome, e1.citekey, e1.original_name) == (
            "ingested",
            CK1,
            "a.pdf",
        )
        e2 = st.ledger_get(hashlib.sha256(b"BBB").hexdigest())
        assert e2 is not None and (e2.outcome, e2.detail, e2.citekey) == (
            "skipped",
            "non_journal",
            None,
        )
        assert len(st.ledger_list()) == 2
    finally:
        st.close()


def test_apply_refuses_nonempty_or_overlapping_target(legacy_path: Path, tmp_path: Path) -> None:
    plan = legacy.analyze(legacy_path)
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "x.txt").write_text("x")
    with pytest.raises(PaperNestError) as ei:
        legacy.apply(plan, busy)
    assert ei.value.code == "file_exists"
    with pytest.raises(PaperNestError) as ei:
        legacy.apply(plan, legacy_path / "inner")
    assert ei.value.code == "invalid_argument"
    empty = tmp_path / "empty"
    empty.mkdir()
    legacy.apply(plan, empty)  # 空目录可以
    assert (empty / "papernest.toml").is_file()


# ---- verify ----


def test_full_flow_verify_passes_and_old_library_untouched(
    migrated: tuple[Path, Path, Library],
) -> None:
    old, new, _ = migrated
    snap_before = json.loads((new / ".papernest" / legacy.SNAPSHOT_FILE).read_text("utf-8"))
    vr = verify.verify(old, new)
    assert vr.ok, [c for c in vr.checks if not c.ok]
    assert {c.name for c in vr.checks} >= {
        "citekeys_equal",
        "papers_sha256",
        "notes_readable",
        "bodies_equal",
        "fields_equal",
        "text_count",
        "performance_rows",
        "index_rebuild",
        "doctor_equivalent",
        "old_library_untouched",
    }
    assert {k: tuple(v) for k, v in snap_before.items()} == legacy.snapshot_tree(old)


def test_verify_detects_problems(migrated: tuple[Path, Path, Library]) -> None:
    old, new, lib = migrated
    (new / "papers" / f"{CK1}.pdf").write_bytes(b"tampered")
    lib.note_path(CK2).unlink()
    (new / "notes" / f"{CK3}.md").write_text("---\ncitekey: bad\n---\n", "utf-8")
    (old / "INDEX.md").write_text("changed")  # 旧库被改动
    vr = verify.verify(old, new)
    failed = {c.name for c in vr.checks if not c.ok}
    assert not vr.ok
    assert {"citekeys_equal", "papers_sha256", "notes_readable", "old_library_untouched"} <= failed


def test_verify_needs_snapshot(migrated: tuple[Path, Path, Library]) -> None:
    old, new, _ = migrated
    (new / ".papernest" / legacy.SNAPSHOT_FILE).unlink()
    vr = verify.verify(old, new)
    assert [c.name for c in vr.checks if not c.ok] == ["old_library_untouched"]


# ---- CLI ----


def test_cli_analyze_apply_verify(legacy_path: Path, tmp_path: Path) -> None:
    new = tmp_path / "cli_new"
    rep = tmp_path / "out" / "report.md"
    r = runner.invoke(app, ["migrate-legacy", str(legacy_path), str(new), "--report", str(rep)])
    assert r.exit_code == 0 and "旧库迁移报告" in r.output
    assert not new.exists()  # 只分析不写
    assert "## 6. 不迁移的内容" in rep.read_text("utf-8")

    r = runner.invoke(app, ["migrate-legacy", str(legacy_path), str(new), "--apply", "--json"])
    assert r.exit_code == 0, r.output
    data = json.loads(r.stdout)
    assert data["ok"] is True and data["verify"]["ok"] is True
    assert data["counts"]["notes"] == 8

    r = runner.invoke(app, ["migrate-legacy", "--verify", str(legacy_path), str(new), "--json"])
    assert r.exit_code == 0 and json.loads(r.stdout)["ok"] is True

    # 新库打得开，doctor 无 error
    r = runner.invoke(app, ["--library", str(new), "doctor", "--json"])
    assert r.exit_code == 0 and json.loads(r.stdout)["summary"]["error"] == 0

    # 目标非空时再次 --apply 报错
    r = runner.invoke(app, ["migrate-legacy", str(legacy_path), str(new), "--apply", "--json"])
    assert r.exit_code == 1 and json.loads(r.stdout)["error"]["code"] == "file_exists"


def test_cli_blockers_exit_1(legacy_path: Path, tmp_path: Path) -> None:
    p = legacy_path / "notes" / f"{CK4}.md"
    p.write_text(p.read_text("utf-8").replace("status: read", "status: read\n新键: 值"), "utf-8")
    new = tmp_path / "n"
    r = runner.invoke(app, ["migrate-legacy", str(legacy_path), str(new), "--apply", "--json"])
    assert r.exit_code == 1 and not new.exists()
    assert json.loads(r.stdout)["blockers"][0]["code"] == "unknown_key"
