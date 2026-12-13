from __future__ import annotations

import os
import threading
import tomllib
from pathlib import Path

import pytest

from papernest.core import library as library_mod
from papernest.core.errors import PaperNestError
from papernest.core.library import Library, atomic_write, render_config
from papernest.core.models import LibraryConfig

CK = "2024-ACSNano-Quantum-Dot-Array"


def touch(p: Path) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x")


def test_create_and_open(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "new", "测试库")
    for d in ["notes", "papers", "text", "topics", "data", "vocab", "inbox", "exports"]:
        assert (lib.root / d).is_dir(), d
    assert (lib.root / ".papernest" / "trash").is_dir()
    assert (lib.root / "vocab" / "tags.yaml").is_file()
    again = Library.open(lib.root)
    assert again.config.library.name == "测试库"
    assert again.config == lib.config
    with pytest.raises(PaperNestError) as ei:
        Library.create(lib.root, "x")
    assert ei.value.code == "library_exists"


def test_config_render_roundtrip() -> None:
    cfg = LibraryConfig()
    cfg.library.name = 'He said "hi"\\ 你好'
    cfg.network.contact_email = "a@b.c"
    assert LibraryConfig.model_validate(tomllib.loads(render_config(cfg))) == cfg


def test_open_missing(tmp_path: Path) -> None:
    with pytest.raises(PaperNestError) as ei:
        Library.open(tmp_path)
    assert ei.value.code == "library_not_found"


def test_open_too_new(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "l", "n")
    lib.config.library.format_version = 99
    lib.save_config()
    with pytest.raises(PaperNestError) as ei:
        Library.open(lib.root)
    assert ei.value.code == "library_format_too_new"


def test_open_bad_config(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "l", "n")
    (lib.root / "papernest.toml").write_text("[library\nbroken", encoding="utf-8")
    with pytest.raises(PaperNestError) as ei:
        Library.open(lib.root)
    assert ei.value.code == "config_invalid"


def test_fixture_opens(small_lib_path: Path) -> None:
    lib = Library.open(small_lib_path)
    assert len(lib.list_citekeys()) == 12
    assert lib.list_citekeys() == sorted(lib.list_citekeys())


def test_main_file_does_not_match_prefix_siblings(small_lib_path: Path) -> None:
    lib = Library.open(small_lib_path)
    x = "2022-Nature-Hybrid-Membrane-Design"
    (lib.papers_dir / f"{x}.pdf").unlink()
    assert lib.main_file(x) is None  # X-2.pdf 不算 X 的
    assert lib.main_file(f"{x}-2") == lib.papers_dir / f"{x}-2.pdf"
    touch(lib.papers_dir / f"{x}-2_SI.pdf")
    assert lib.si_files(x) == []
    assert lib.files_of(x) == [lib.note_path(x)]


def test_si_files_sorted_by_number(small_lib_path: Path) -> None:
    lib = Library.open(small_lib_path)
    assert [p.name for p in lib.si_files(CK)] == [f"{CK}_SI.pdf", f"{CK}_SI2.docx"]
    for n in ("_SI10.pdf", "_SI3.pdf"):
        touch(lib.papers_dir / f"{CK}{n}")
    assert [p.name for p in lib.si_files(CK)] == [
        f"{CK}_SI.pdf",
        f"{CK}_SI2.docx",
        f"{CK}_SI3.pdf",
        f"{CK}_SI10.pdf",
    ]
    assert lib.main_file(CK) == lib.papers_dir / f"{CK}.pdf"


def test_main_file_prefers_pdf(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "l", "n")
    touch(lib.papers_dir / "2024-A-B.docx")
    assert lib.main_file("2024-A-B") == lib.papers_dir / "2024-A-B.docx"
    touch(lib.papers_dir / "2024-A-B.pdf")
    found = lib.main_file("2024-A-B")
    assert found is not None and found.suffix == ".pdf"


def test_files_of_includes_text(small_lib_path: Path) -> None:
    lib = Library.open(small_lib_path)
    touch(lib.text_path(CK))
    names = [p.name for p in lib.files_of(CK)]
    assert names == [f"{CK}.md", f"{CK}.pdf", f"{CK}_SI.pdf", f"{CK}_SI2.docx", f"{CK}.txt"]


@pytest.mark.parametrize("bad", ["../evil-x-y", "a/b", "", "2024-A", "x"])
def test_paths_reject_bad_citekey(small_lib_path: Path, bad: str) -> None:
    lib = Library.open(small_lib_path)
    for fn in (lib.note_path, lib.text_path, lib.main_file, lib.si_files, lib.files_of):
        with pytest.raises(PaperNestError) as ei:
            fn(bad)
        assert ei.value.code == "citekey_invalid"


def test_atomic_write_text_lf_and_bytes(tmp_path: Path) -> None:
    p = tmp_path / "sub" / "f.txt"
    atomic_write(p, "a\nb\n中文")
    assert p.read_bytes() == "a\nb\n中文".encode()
    atomic_write(p, b"\x00\x01")
    assert p.read_bytes() == b"\x00\x01"
    assert [x.name for x in p.parent.iterdir()] == ["f.txt"]


def test_state_write_is_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = tmp_path / "state.json"
    atomic_write(p, "old")

    def boom(src: object, dst: object) -> None:
        raise OSError("simulated crash")

    monkeypatch.setattr(library_mod.os, "replace", boom)
    with pytest.raises(OSError):
        atomic_write(p, "new")
    assert p.read_text() == "old"
    assert [x.name for x in tmp_path.iterdir()] == ["state.json"]


def test_atomic_write_retries_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "f.txt"
    real = os.replace
    calls = {"n": 0}

    def flaky(src: str, dst: str) -> None:
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError("busy")
        real(src, dst)

    monkeypatch.setattr(library_mod.os, "replace", flaky)
    atomic_write(p, "ok")
    assert p.read_text() == "ok" and calls["n"] == 3


def test_concurrent_writes_no_lost_update(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "l", "n")
    target = lib.root / "counter.txt"
    lib.atomic_write(target, "0")
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            for _ in range(25):
                with lib.write_lock():
                    v = int(target.read_text())
                    lib.atomic_write(target, str(v + 1))
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert target.read_text() == "50"


def test_write_lock_reentrant_and_timeout(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "l", "n")
    with lib.write_lock(), lib.write_lock():
        pass
    other = Library.open(lib.root)  # 另一个实例，等价于另一个进程
    with lib.write_lock():
        with pytest.raises(PaperNestError) as ei, other.write_lock(timeout=0.1):
            pass
        assert ei.value.code == "locked"
    with other.write_lock(timeout=1):
        pass


def test_trash_and_restore(small_lib_path: Path) -> None:
    lib = Library.open(small_lib_path)
    files = lib.files_of(CK)
    d = lib.trash(files, "remove")
    assert d.parent == lib.state_dir / "trash" and d.name.endswith("-remove")
    assert lib.files_of(CK) == []
    assert (d / "notes" / f"{CK}.md").is_file()
    assert (d / "papers" / f"{CK}_SI2.docx").is_file()
    back = lib.restore(d)
    assert sorted(back) == sorted(files)
    assert lib.files_of(CK) == files
    assert not d.exists()


def test_trash_same_second_gets_distinct_dirs(small_lib_path: Path) -> None:
    lib = Library.open(small_lib_path)
    a = lib.trash([lib.papers_dir / f"{CK}_SI.pdf"], "op")
    b = lib.trash([lib.papers_dir / f"{CK}_SI2.docx"], "op")
    assert a != b and a.is_dir() and b.is_dir()


def test_trash_rejects_outside_and_missing(small_lib_path: Path, tmp_path: Path) -> None:
    lib = Library.open(small_lib_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    with pytest.raises(PaperNestError):
        lib.trash([outside], "op")
    assert outside.exists()
    with pytest.raises(FileNotFoundError):
        lib.trash([lib.note_path(CK), lib.papers_dir / "nope.pdf"], "op")
    assert lib.note_path(CK).exists()  # 校验失败时不动任何文件
    with pytest.raises(PaperNestError):
        lib.trash([lib.state_dir / "state.db"], "op")


def test_restore_refuses_on_conflict(small_lib_path: Path) -> None:
    lib = Library.open(small_lib_path)
    note = lib.note_path(CK)
    d = lib.trash([note, lib.papers_dir / f"{CK}.pdf"], "op")
    note.write_text("new")
    with pytest.raises(PaperNestError) as ei:
        lib.restore(d)
    assert ei.value.code == "file_exists"
    assert (d / "papers" / f"{CK}.pdf").exists()  # 整体拒绝，没有部分还原
    assert not (lib.papers_dir / f"{CK}.pdf").exists()


def test_restore_rejects_non_trash_dir(small_lib_path: Path) -> None:
    lib = Library.open(small_lib_path)
    with pytest.raises(PaperNestError):
        lib.restore(lib.notes_dir)
    with pytest.raises(PaperNestError):
        lib.restore(lib.state_dir / "trash")


def test_upgrade_noop_at_current(small_lib_path: Path) -> None:
    lib = Library.open(small_lib_path)
    lib.upgrade()
    assert not (lib.state_dir / "backups").exists() or not any(
        (lib.state_dir / "backups").iterdir()
    )


def test_upgrade_runs_migrations_with_backup(
    small_lib_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = Library.open(small_lib_path)
    (lib.state_dir).mkdir(exist_ok=True)
    (lib.state_dir / "state.db").write_bytes(b"db")
    calls: list[int] = []

    def m2(lib: Library) -> None:
        calls.append(2)

    def m3(lib: Library) -> None:
        calls.append(3)

    monkeypatch.setattr(library_mod, "FORMAT_VERSION", 5)
    monkeypatch.setitem(library_mod.MIGRATIONS, 3, m2)
    monkeypatch.setitem(library_mod.MIGRATIONS, 4, m3)
    reopened = Library.open(small_lib_path)  # 打开时自动升级
    assert calls == [2, 3]
    assert reopened.config.library.format_version == 5
    assert Library.open(small_lib_path).config.library.format_version == 5
    assert calls == [2, 3]
    (backup,) = list((lib.state_dir / "backups").iterdir())
    assert len(list((backup / "notes").glob("*.md"))) == 12
    assert (backup / "state.db").read_bytes() == b"db"


def test_upgrade_missing_migration(small_lib_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(library_mod, "FORMAT_VERSION", 4)
    with pytest.raises(PaperNestError) as ei:
        Library.open(small_lib_path)
    assert ei.value.code == "not_supported"


def test_new_library_writes_current_format(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "l", "n")
    assert library_mod.FORMAT_VERSION == 3
    assert Library.open(lib.root).config.library.format_version == 3


def test_open_format_4_too_new(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "l", "n")
    lib.config.library.format_version = 4
    lib.save_config()
    with pytest.raises(PaperNestError) as ei:
        Library.open(lib.root)
    assert ei.value.code == "library_format_too_new"


_V1_JOURNALS = """journals:
- name: Journal of the American Chemical Society
  abbr: JACS
  aliases: [JACS, J. Am. Chem. Soc.]
  top: true
  unreviewed: false
- name: Nature Communications
  abbr: NatCommun
  aliases: [Nat Commun]
  top: false
  unreviewed: false
- name: Advanced Materials
  abbr: AdvMater
  aliases: [Advanced Materials, Adv. Mater.]
  iso_abbr: Adv. Mater. Existing
  top: false
  unreviewed: false
- name: Matter.
  abbr: Matter
  aliases: ["Matter."]
  top: false
  unreviewed: false
"""


def test_migrate_v1_to_v2_backfills_iso_abbr(small_lib_path: Path) -> None:
    import hashlib

    from papernest.core.vocab import Vocab

    toml = small_lib_path / "papernest.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("format_version = 3", "format_version = 1"),
        encoding="utf-8",
    )
    (small_lib_path / "vocab" / "journals.yaml").write_text(_V1_JOURNALS, encoding="utf-8")
    notes_before = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in (small_lib_path / "notes").glob("*.md")
    }
    assert notes_before

    lib = Library.open(small_lib_path)  # 打开时自动升级

    assert lib.config.library.format_version == 3  # v1 → v2 → v3 一路升上来
    assert "format_version = 3" in toml.read_text(encoding="utf-8")
    vocab = Vocab.load(small_lib_path / "vocab")
    by_name = {j.name: j for j in vocab.journals}
    assert by_name["Journal of the American Chemical Society"].iso_abbr == "J. Am. Chem. Soc."
    assert by_name["Nature Communications"].iso_abbr is None  # 别名无句点：不写
    assert by_name["Advanced Materials"].iso_abbr == "Adv. Mater. Existing"  # 已有的不覆盖
    assert by_name["Matter."].iso_abbr is None  # 句点别名等于全名：不算
    text = (small_lib_path / "vocab" / "journals.yaml").read_text(encoding="utf-8")
    assert text.count("iso_abbr") == 2  # 取不到的不写出键
    notes_after = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in (small_lib_path / "notes").glob("*.md")
    }
    assert notes_after == notes_before  # 笔记字节不变
    backups = list((small_lib_path / ".papernest" / "backups").iterdir())
    assert len(backups) == 1 and (backups[0] / "notes").is_dir()
    # 迁移前的词表与配置原样备份
    assert (backups[0] / "vocab" / "journals.yaml").read_text(encoding="utf-8") == _V1_JOURNALS
    assert "format_version = 1" in (backups[0] / "papernest.toml").read_text(encoding="utf-8")


def test_migrate_v2_to_v3_only_bumps_version(small_lib_path: Path) -> None:
    """v3（10e）：新增可选键 note_basis；旧笔记缺键即全文笔记，字节不变，备份在。"""
    import hashlib

    toml = small_lib_path / "papernest.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("format_version = 3", "format_version = 2"),
        encoding="utf-8",
    )

    def digests() -> dict[str, str]:
        return {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (small_lib_path / "notes").glob("*.md")
        }

    notes_before = digests()
    vocab_before = (small_lib_path / "vocab" / "journals.yaml").read_bytes()
    assert notes_before

    lib = Library.open(small_lib_path)  # 打开时自动升级

    assert lib.config.library.format_version == 3
    assert "format_version = 3" in toml.read_text(encoding="utf-8")
    assert digests() == notes_before
    assert (small_lib_path / "vocab" / "journals.yaml").read_bytes() == vocab_before
    (backup,) = (small_lib_path / ".papernest" / "backups").iterdir()
    assert len(list((backup / "notes").glob("*.md"))) == len(notes_before)
    assert "format_version = 2" in (backup / "papernest.toml").read_text(encoding="utf-8")


# ---- attach_main（10e 第 1.3 节） ----

PDF_BYTES = b"%PDF-1.4\n% fake\n"


def _bare_ck(lib: Library) -> str:
    """样例库里一个没有主文件的 citekey。"""
    for ck in lib.list_citekeys():
        if lib.main_file(ck) is None:
            return ck
    ck = lib.list_citekeys()[0]
    for p in lib.papers_dir.glob(f"{ck}.*"):
        p.unlink()
    return ck


def test_attach_main_copies_outside_file(small_lib_path: Path, tmp_path: Path) -> None:
    lib = Library.open(small_lib_path)
    ck = _bare_ck(lib)
    src = tmp_path / "x.pdf"
    src.write_bytes(PDF_BYTES)
    dest = lib.attach_main(ck, src, move=False)
    assert dest == lib.papers_dir / f"{ck}.pdf" and dest.read_bytes() == PDF_BYTES
    assert src.exists()  # 复制不删源
    assert lib.main_file(ck) == dest
    assert not list(lib.papers_dir.glob(".*.tmp"))


def test_attach_main_move_from_inbox_deletes_source(small_lib_path: Path) -> None:
    lib = Library.open(small_lib_path)
    ck = _bare_ck(lib)
    src = lib.root / "inbox" / "dl.pdf"
    src.write_bytes(PDF_BYTES)
    lib.attach_main(ck, src, move=True)
    assert not src.exists() and (lib.papers_dir / f"{ck}.pdf").read_bytes() == PDF_BYTES


def test_attach_main_move_outside_inbox_rejected(small_lib_path: Path, tmp_path: Path) -> None:
    lib = Library.open(small_lib_path)
    ck = _bare_ck(lib)
    src = tmp_path / "x.pdf"
    src.write_bytes(PDF_BYTES)
    with pytest.raises(PaperNestError) as ei:
        lib.attach_main(ck, src, move=True)
    assert ei.value.code == "invalid_argument"
    assert src.exists() and lib.main_file(ck) is None


def test_attach_main_rejects_non_pdf_and_existing(small_lib_path: Path, tmp_path: Path) -> None:
    lib = Library.open(small_lib_path)
    ck = _bare_ck(lib)
    txt = tmp_path / "x.txt"
    txt.write_bytes(b"hi")
    with pytest.raises(PaperNestError) as ei:
        lib.attach_main(ck, txt, move=False)
    assert ei.value.code == "invalid_argument"
    src = tmp_path / "x.pdf"
    src.write_bytes(PDF_BYTES)
    lib.attach_main(ck, src, move=False)
    with pytest.raises(PaperNestError) as ei:
        lib.attach_main(ck, src, move=False)  # 已有主文件
    assert ei.value.code == "file_exists"
    # 已有非 pdf 主文件也算
    ck2 = next(c for c in lib.list_citekeys() if lib.main_file(c) is None)
    (lib.papers_dir / f"{ck2}.html").write_text("<p>x</p>", encoding="utf-8")
    with pytest.raises(PaperNestError) as ei:
        lib.attach_main(ck2, src, move=False)
    assert ei.value.code == "file_exists"


# ---- commit_files ----

NEW = "2030-ACSNano-Brand-New-Paper"


def _files(lib: Library) -> set[str]:
    return {
        str(p.relative_to(lib.root)).replace("\\", "/")
        for d in ("notes", "papers", "text")
        for p in (lib.root / d).rglob("*")
        if p.is_file()
    }


def test_commit_files_writes_all_in_order(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    src = tmp_path / "src.pdf"
    src.write_bytes(b"%PDF-big" * 1000)
    order: list[str] = []
    real_replace = os.replace

    def spy(a: object, b: object) -> None:
        order.append(Path(str(b)).name)
        real_replace(a, b)  # type: ignore[arg-type]

    items: list[tuple[Path, bytes | Path]] = [
        (lib.papers_dir / f"{NEW}.pdf", src),
        (lib.root / "text" / f"{NEW}.txt", "正文".encode()),
        (lib.note_path(NEW), b"note"),
    ]
    with lib.write_lock():
        import unittest.mock as mock

        with mock.patch.object(library_mod.os, "replace", spy):
            lib.commit_files(items, "ingest")
    assert order == [f"{NEW}.pdf", f"{NEW}.txt", f"{NEW}.md"]
    assert (lib.papers_dir / f"{NEW}.pdf").read_bytes() == src.read_bytes()
    assert (lib.root / "text" / f"{NEW}.txt").read_bytes() == "正文".encode()
    assert not list(lib.root.rglob("*.tmp"))


def test_commit_files_requires_write_lock(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    with pytest.raises(PaperNestError) as ei:
        lib.commit_files([(lib.note_path(NEW), b"x")], "ingest")
    assert ei.value.code == "internal"


def test_commit_files_rejects_existing_and_outside(small_lib_path: Path, tmp_path: Path) -> None:
    lib = Library.open(small_lib_path)
    before = _files(lib)
    with lib.write_lock():
        with pytest.raises(PaperNestError) as ei:
            lib.commit_files(
                [(lib.papers_dir / "new.pdf", b"x"), (lib.note_path(CK), b"y")], "ingest"
            )
        assert ei.value.code == "file_exists"
        with pytest.raises(PaperNestError):
            lib.commit_files([(tmp_path / "outside.txt", b"x")], "ingest")
        with pytest.raises(PaperNestError) as ei2:
            lib.commit_files([(lib.papers_dir / "d.pdf", b"x")] * 2, "ingest")
        assert ei2.value.code == "invalid_argument"
    assert _files(lib) == before


def test_commit_files_tmp_stage_failure_leaves_nothing(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    missing = tmp_path / "does-not-exist.pdf"
    with lib.write_lock(), pytest.raises(FileNotFoundError):
        lib.commit_files(
            [(lib.papers_dir / f"{NEW}.pdf", b"x"), (lib.papers_dir / f"{NEW}-2.pdf", missing)],
            "ingest",
        )
    assert _files(lib) == set()
    assert not list(lib.root.rglob("*.tmp"))


def test_commit_files_replace_stage_failure_rolls_back_to_trash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    real_replace = os.replace
    calls = {"n": 0}

    def flaky(a: object, b: object) -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            raise OSError("disk gone")
        real_replace(a, b)  # type: ignore[arg-type]

    monkeypatch.setattr(library_mod.os, "replace", flaky)
    items: list[tuple[Path, bytes | Path]] = [
        (lib.papers_dir / f"{NEW}.pdf", b"pdf"),
        (lib.root / "text" / f"{NEW}.txt", b"txt"),
        (lib.note_path(NEW), b"note"),
    ]
    with lib.write_lock(), pytest.raises(OSError, match="disk gone"):
        lib.commit_files(items, "ingest")
    assert _files(lib) == set()
    assert not list(lib.root.rglob("*.tmp"))
    trash = [p for p in (lib.state_dir / "trash").iterdir() if p.name.endswith("-ingest-rollback")]
    assert len(trash) == 1
    assert {p.name for p in trash[0].rglob("*") if p.is_file()} == {f"{NEW}.pdf", f"{NEW}.txt"}


def test_commit_files_sha256_mismatch_fails_before_any_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    src = tmp_path / "src.pdf"
    src.write_bytes(b"%PDF-content" * 100)
    replaced: list[str] = []
    real_replace = os.replace

    def spy(a: object, b: object) -> None:
        replaced.append(str(b))
        real_replace(a, b)  # type: ignore[arg-type]

    # 模拟临时文件写坏：重读得到的哈希与来源不一致
    monkeypatch.setattr(library_mod, "sha256_file", lambda p: "0" * 64)
    monkeypatch.setattr(library_mod.os, "replace", spy)
    items: list[tuple[Path, bytes | Path]] = [
        (lib.papers_dir / f"{NEW}.pdf", src),
        (lib.note_path(NEW), b"note"),
    ]
    with lib.write_lock(), pytest.raises(PaperNestError) as ei:
        lib.commit_files(items, "ingest")
    assert ei.value.code == "internal"
    assert replaced == []
    assert _files(lib) == set()
    assert not list(lib.root.rglob("*.tmp"))


def test_commit_files_sha256_ok_for_bytes_and_path(tmp_path: Path) -> None:
    lib = Library.create(tmp_path / "lib", "t")
    src = tmp_path / "big.bin"
    src.write_bytes(os.urandom(3 * 1024 * 1024 + 17))
    with lib.write_lock():
        lib.commit_files(
            [(lib.papers_dir / f"{NEW}.pdf", src), (lib.note_path(NEW), b"n")], "ingest"
        )
    assert (lib.papers_dir / f"{NEW}.pdf").read_bytes() == src.read_bytes()


# ---- known_citekeys ----


def test_known_citekeys_covers_notes_papers_text_and_trash(small_lib_path: Path) -> None:
    lib = Library.open(small_lib_path)
    touch(lib.papers_dir / "2030-X-Only-Pdf_SI2.docx")
    touch(lib.papers_dir / "2030-X-Only-Pdf.PDF")
    touch(lib.root / "text" / "2031-Y-Only-Text.txt")
    touch(lib.state_dir / "trash" / "20260101-000000-remove" / "notes" / "2032-Z-Trashed.md")
    keys = lib.known_citekeys()
    assert CK in keys
    assert {"2030-X-Only-Pdf", "2031-Y-Only-Text", "2032-Z-Trashed"} <= keys
    assert not any("_SI" in k for k in keys)
    assert keys >= set(lib.list_citekeys())


# ---- commit_files 扩展：覆盖 / 移动 / 回收 / 钩子 / 故障注入 ----


def _snapshot(lib: Library) -> dict[str, bytes]:
    return {
        p.relative_to(lib.root).as_posix(): p.read_bytes()
        for p in sorted(lib.root.rglob("*"))
        if p.is_file() and not p.relative_to(lib.root).as_posix().startswith(".papernest/")
    }


def _mixed_steps(lib: Library, log: list[str]) -> list[library_mod.CommitItem]:
    return [
        library_mod.WriteItem(lib.root / "data" / "a.txt", b"new-a"),
        library_mod.WriteItem(lib.root / "data" / "b.txt", b"over-b", overwrite=True),
        library_mod.MoveItem(lib.root / "data" / "m.txt", lib.root / "data" / "m2.txt"),
        library_mod.TrashItem(lib.root / "data" / "t.txt"),
        library_mod.TrashWriteItem("data/side.csv", b"side"),
        library_mod.HookItem("钩子", lambda: log.append("do"), lambda: log.append("undo")),
    ]


def _mixed_lib(tmp_path: Path) -> Library:
    lib = Library.create(tmp_path / "lib", "t")
    for name, data in (("b.txt", b"old-b"), ("m.txt", b"move-me"), ("t.txt", b"trash-me")):
        lib.atomic_write(lib.root / "data" / name, data)
    return lib


def test_commit_files_mixed_items_success(tmp_path: Path) -> None:
    lib = _mixed_lib(tmp_path)
    log: list[str] = []
    with lib.write_lock():
        trash = lib.commit_files(_mixed_steps(lib, log), "mixed")
    assert trash is not None
    assert (lib.root / "data" / "a.txt").read_bytes() == b"new-a"
    assert (lib.root / "data" / "b.txt").read_bytes() == b"over-b"
    assert not (lib.root / "data" / "m.txt").exists()
    assert (lib.root / "data" / "m2.txt").read_bytes() == b"move-me"
    assert not (lib.root / "data" / "t.txt").exists()
    assert (trash / "data" / "t.txt").read_bytes() == b"trash-me"
    assert (trash / "data" / "side.csv").read_bytes() == b"side"
    assert log == ["do"]
    assert not list(lib.root.rglob("*.tmp")) and not list(lib.root.rglob("*.bak"))


def test_commit_files_fault_at_every_step_restores_bytes(tmp_path: Path) -> None:
    lib = _mixed_lib(tmp_path)
    before = _snapshot(lib)
    n = len(_mixed_steps(lib, []))
    for k in range(n + 1):  # n 即"完成前"
        log: list[str] = []

        def hook(step: int, _label: str, k: int = k) -> None:
            if step == k:
                raise RuntimeError("boom")

        lib.fault_hook = hook
        with lib.write_lock(), pytest.raises(RuntimeError):
            lib.commit_files(_mixed_steps(lib, log), "mixed")
        lib.fault_hook = None
        assert _snapshot(lib) == before, f"k={k}"
        assert not list(lib.root.rglob("*.tmp")) and not list(lib.root.rglob("*.bak"))
        # 钩子执行过就必须被撤销
        assert log.count("do") == log.count("undo")
        leftovers = [p.name for p in (lib.state_dir / "trash").iterdir()]
        assert all("-rollback" in name for name in leftovers), leftovers


def test_commit_files_preflight_rejects_before_touching_anything(tmp_path: Path) -> None:
    lib = _mixed_lib(tmp_path)
    before = _snapshot(lib)
    bad_sets: list[tuple[list[library_mod.CommitItem], str]] = [
        ([library_mod.WriteItem(lib.root / "data" / "zz.txt", b"x", True)], "source_missing"),
        (
            [library_mod.MoveItem(lib.root / "data" / "nope", lib.root / "data" / "q")],
            "source_missing",
        ),
        (
            [library_mod.MoveItem(lib.root / "data" / "m.txt", lib.root / "data" / "t.txt")],
            "file_exists",
        ),
        ([library_mod.TrashItem(lib.state_dir / "lock")], "internal"),
        ([library_mod.TrashItem(lib.root / "data" / "nope")], "source_missing"),
        ([library_mod.TrashWriteItem("../x", b"")], "invalid_argument"),
        (
            [
                library_mod.WriteItem(lib.root / "data" / "n.txt", b"1"),
                library_mod.WriteItem(lib.root / "data" / "n.txt", b"2"),
            ],
            "invalid_argument",
        ),
    ]
    for steps, code in bad_sets:
        with lib.write_lock(), pytest.raises(PaperNestError) as ei:
            lib.commit_files(steps, "bad")
        assert ei.value.code == code
        assert _snapshot(lib) == before


def test_commit_files_move_then_overwrite_same_path(tmp_path: Path) -> None:
    lib = _mixed_lib(tmp_path)
    src, dest = lib.root / "data" / "m.txt", lib.root / "data" / "moved.txt"
    with lib.write_lock():
        lib.commit_files(
            [library_mod.MoveItem(src, dest), library_mod.WriteItem(dest, b"edited", True)], "mv"
        )
    assert dest.read_bytes() == b"edited" and not src.exists()


def test_commit_files_hook_failure_rolls_back_earlier_steps(tmp_path: Path) -> None:
    lib = _mixed_lib(tmp_path)
    before = _snapshot(lib)

    def bad() -> None:
        raise RuntimeError("hook-fail")

    steps: list[library_mod.CommitItem] = [
        library_mod.TrashItem(lib.root / "data" / "t.txt"),
        library_mod.HookItem("坏钩子", bad, lambda: None),
    ]
    with lib.write_lock(), pytest.raises(RuntimeError):
        lib.commit_files(steps, "h")
    assert _snapshot(lib) == before
