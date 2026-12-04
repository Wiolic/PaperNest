"""services/export_ops：分发与 exports/ 下载路径解析。"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.cli.main import app as cli_app
from papernest.services.context import ServiceContext
from papernest.services.export_ops import (
    DestPolicy,
    ExportKind,
    ExportRequest,
    resolve_export_file,
    run_export,
)
from papernest.services.papers import PaperSelection

CK = "2024-ACSNano-Quantum-Dot-Array"
MEMBRANE = PaperSelection(tags=["膜"])


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    yield c
    c.close()


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (ExportKind.BIB, ["exports/library.bib"]),
        (ExportKind.RIS, ["exports/library.ris"]),
        (ExportKind.XLSX, ["exports/library.xlsx"]),
        (ExportKind.INDEX, ["exports/INDEX.md"]),
        (ExportKind.KEYWORDS, ["exports/KEYWORDS.md"]),
    ],
)
def test_run_export_single_file_kinds(
    ctx: ServiceContext, kind: ExportKind, expected: list[str]
) -> None:
    res = run_export(ctx, kind, ExportRequest(selection=MEMBRANE))
    assert res.applied and res.kind == kind and res.folder_plan is None
    assert res.paths == expected
    assert (ctx.library.root / expected[0]).is_file()


def test_run_export_name_and_readable(ctx: ServiceContext) -> None:
    res = run_export(ctx, ExportKind.BIB, ExportRequest(selection=MEMBRANE, name="mine"))
    assert res.paths == ["exports/mine.bib"]
    res = run_export(ctx, ExportKind.READABLE, ExportRequest(selection=MEMBRANE))
    assert len(res.paths) == 2
    assert all(p.startswith("exports/readable/") and p.endswith(".md") for p in res.paths)


def test_run_export_folder_preview_then_apply(ctx: ServiceContext, tmp_path: Path) -> None:
    dest = tmp_path / "out"
    req = ExportRequest(selection=PaperSelection(citekeys=[CK]), dest=str(dest))
    res = run_export(ctx, ExportKind.FOLDER, req)
    assert not res.applied and res.paths == [] and res.folder_plan is not None
    assert res.folder_plan.items and not dest.exists()
    res = run_export(ctx, ExportKind.FOLDER, req.model_copy(update={"apply": True}))
    assert res.applied and len(res.paths) == len(res.folder_plan.items if res.folder_plan else [])
    assert (dest / f"{CK}.md").is_file()
    assert all(Path(p).is_absolute() for p in res.paths)  # 库外给绝对路径


def test_run_export_folder_requires_dest(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as e:
        run_export(ctx, ExportKind.FOLDER, ExportRequest(selection=MEMBRANE))
    assert e.value.code == ErrorCode.INVALID_ARGUMENT


@pytest.mark.parametrize(
    "rel",
    [
        "../library.yaml",
        "..\\x",
        "a/../../x",
        "..",
        "/etc/passwd",
        "\\Windows\\win.ini",
        "C:/Windows/win.ini",
        "C:\\Windows\\win.ini",
        "C:win.ini",
        "",
        ".",  # 目录本身
        "sub",  # 存在的目录
        "nothing.bib",
        "../papernest.toml",
        "a\x00b",
    ],
)
def test_resolve_export_file_rejects(ctx: ServiceContext, rel: str) -> None:
    (ctx.library.root / "exports" / "sub").mkdir(parents=True, exist_ok=True)
    with pytest.raises(PaperNestError) as e:
        resolve_export_file(ctx, rel)
    assert e.value.code == ErrorCode.SOURCE_MISSING


def test_resolve_export_file_accepts(ctx: ServiceContext) -> None:
    run_export(ctx, ExportKind.BIB, ExportRequest(selection=MEMBRANE))
    got = resolve_export_file(ctx, "library.bib")
    assert got == (ctx.library.root / "exports" / "library.bib").resolve()
    run_export(ctx, ExportKind.READABLE, ExportRequest(selection=MEMBRANE))
    assert resolve_export_file(ctx, "readable/2022-Nature-Hybrid-Membrane-Design.md").is_file()


def test_resolve_export_file_symlink_outside(ctx: ServiceContext, tmp_path: Path) -> None:
    outside = tmp_path / "secret.txt"
    outside.write_text("x", encoding="utf-8")
    ex = ctx.library.root / "exports"
    ex.mkdir(exist_ok=True)
    link = ex / "link.txt"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("本机不允许建符号链接")
    with pytest.raises(PaperNestError) as e:
        resolve_export_file(ctx, "link.txt")
    assert e.value.code == ErrorCode.SOURCE_MISSING


# ---- CLI ----

runner = CliRunner()


def test_cli_export_bib(small_lib_path: Path) -> None:
    r = runner.invoke(
        cli_app, ["export", "bib", "--tag", "膜", "--library", str(small_lib_path), "--json"]
    )
    assert r.exit_code == 0, r.output
    body = json.loads(r.output)
    assert body["paths"] == ["exports/library.bib"] and body["applied"] is True
    assert (small_lib_path / "exports" / "library.bib").is_file()
    r = runner.invoke(
        cli_app, ["export", "ris", "--year-from", "2023", "--library", str(small_lib_path)]
    )
    assert r.exit_code == 0 and "exports/library.ris" in r.output


def test_cli_export_nothing_selected(small_lib_path: Path) -> None:
    r = runner.invoke(
        cli_app,
        ["export", "bib", "--citekey", "2099-No-Such", "--library", str(small_lib_path), "--json"],
    )
    assert r.exit_code == 1
    assert json.loads(r.output)["error"]["code"] == "invalid_argument"


def test_cli_export_folder_preview_writes_nothing(small_lib_path: Path, tmp_path: Path) -> None:
    dest = tmp_path / "out"
    args = ["export", "folder", str(dest), "--citekey", CK, "--library", str(small_lib_path)]
    r = runner.invoke(cli_app, args)
    assert r.exit_code == 0, r.output
    assert "预览" in r.output and not dest.exists()
    r = runner.invoke(cli_app, [*args, "--apply"])
    assert r.exit_code == 0 and (dest / f"{CK}.md").is_file()
    # 没有筛选条件时拒绝
    r = runner.invoke(
        cli_app, ["export", "folder", str(tmp_path / "o2"), "--library", str(small_lib_path)]
    )
    assert r.exit_code == 1


def test_cli_export_index_and_keywords(small_lib_path: Path) -> None:
    for cmd, fname in (("index", "INDEX.md"), ("keywords", "KEYWORDS.md")):
        r = runner.invoke(cli_app, ["export", cmd, "--library", str(small_lib_path)])
        assert r.exit_code == 0, r.output
        assert (small_lib_path / "exports" / fname).is_file()


# ---- dest 策略 ----


def _folder_req(dest: str | None) -> ExportRequest:
    return ExportRequest(selection=PaperSelection(citekeys=[CK]), dest=dest)


def test_dest_policy_any_accepts_relative(
    ctx: ServiceContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    res = run_export(ctx, ExportKind.FOLDER, _folder_req("rel-out"), dest_policy=DestPolicy.ANY)
    assert res.folder_plan is not None and res.folder_plan.dest == (tmp_path / "rel-out").resolve()


@pytest.mark.parametrize("bad", ["out", "../out", "C:foo", "sub/dir"])
def test_dest_policy_absolute_rejects_non_absolute(ctx: ServiceContext, bad: str) -> None:
    with pytest.raises(PaperNestError) as e:
        run_export(ctx, ExportKind.FOLDER, _folder_req(bad), dest_policy=DestPolicy.ABSOLUTE)
    assert e.value.code == ErrorCode.INVALID_ARGUMENT
    assert "绝对路径" in e.value.message


def test_dest_policy_absolute_accepts_outside_and_exports(
    ctx: ServiceContext, tmp_path: Path
) -> None:
    for d in (tmp_path / "abs-out", ctx.library.root / "exports" / "x"):
        res = run_export(
            ctx, ExportKind.FOLDER, _folder_req(str(d)), dest_policy=DestPolicy.ABSOLUTE
        )
        assert res.folder_plan is not None
    # 库内非 exports/ 仍按服务现有规则拒绝
    with pytest.raises(PaperNestError):
        run_export(
            ctx,
            ExportKind.FOLDER,
            _folder_req(str(ctx.library.root / "notes" / "x")),
            dest_policy=DestPolicy.ABSOLUTE,
        )


def test_dest_policy_exports_only_default_name(ctx: ServiceContext) -> None:
    res = run_export(ctx, ExportKind.FOLDER, _folder_req(None), dest_policy=DestPolicy.EXPORTS_ONLY)
    assert res.folder_plan is not None and not res.applied
    d = res.folder_plan.dest
    assert d.parent == (ctx.library.root / "exports").resolve()
    assert re.fullmatch(r"folder-\d{8}-\d{6}", d.name)


def test_dest_policy_exports_only_inside_ok(ctx: ServiceContext) -> None:
    d = ctx.library.root / "exports" / "mine"
    res = run_export(
        ctx, ExportKind.FOLDER, _folder_req(str(d)), dest_policy=DestPolicy.EXPORTS_ONLY
    )
    assert res.folder_plan is not None and res.folder_plan.dest == d.resolve()


def test_dest_policy_exports_only_rejects(ctx: ServiceContext, tmp_path: Path) -> None:
    ex = ctx.library.root / "exports"
    bad = [
        str(tmp_path / "elsewhere"),  # exports 外的绝对路径
        str(ex / ".." / "notes"),  # .. 越界
        str(ex.parent),  # 库根
        "relative",  # 相对路径
        "C:foo",  # 盘符相对
    ]
    for dest in bad:
        with pytest.raises(PaperNestError) as e:
            run_export(
                ctx, ExportKind.FOLDER, _folder_req(dest), dest_policy=DestPolicy.EXPORTS_ONLY
            )
        assert e.value.code == ErrorCode.INVALID_ARGUMENT, dest
        assert str(ex.resolve()) in e.value.message, dest
