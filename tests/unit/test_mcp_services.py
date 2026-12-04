"""为 MCP 补的薄服务：裁决预览、本机文件进 inbox、建库预览、读笔记原文。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from papernest.core.errors import PaperNestError
from papernest.core.library import sha256_file
from papernest.core.state import ReviewItem
from papernest.services import inbox, papers, settings
from papernest.services.context import ServiceContext
from papernest.services.review_preview import preview_resolve
from tests.helpers.minipdf import write_pdf

CK = "2024-ACSNano-Quantum-Dot-Array"


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    yield c
    c.close()


def _item(ctx: ServiceContext, kind: str = "needs_ocr", name: str = "scan.pdf") -> ReviewItem:
    f = ctx.library.root / "inbox" / name
    f.parent.mkdir(exist_ok=True)
    f.write_bytes(b"%PDF-1.4 scanned " + name.encode())
    payload: dict[str, Any] = {
        "source": {"path": str(f), "sha256": sha256_file(f), "original_name": name},
        "job_id": None,
        "extract_ref": None,
        "resolved": None,
        "si": [],
        "message": "扫描版",
    }
    return ctx.state.review_add(kind, payload)  # type: ignore[arg-type]


def _code(e: pytest.ExceptionInfo[PaperNestError]) -> str:
    return e.value.code


def test_preview_resolve_describes_without_changes(ctx: ServiceContext) -> None:
    item = _item(ctx)
    src = Path(item.payload["source"]["path"])
    p = preview_resolve(ctx, item.id, {"action": "skip"})
    assert p.valid and p.action == "skip" and not p.will_ingest and p.description
    assert src.exists()
    assert ctx.state.review_get(item.id).status == "open"  # type: ignore[union-attr]


def test_preview_resolve_validates(ctx: ServiceContext) -> None:
    item = _item(ctx)
    with pytest.raises(PaperNestError) as e:
        preview_resolve(ctx, item.id, {"action": "bind", "citekey": CK})  # needs_ocr 不允许
    assert _code(e) == "invalid_argument"
    with pytest.raises(PaperNestError) as e:
        preview_resolve(ctx, "nope", {"action": "skip"})
    assert _code(e) == "review_not_found"

    dup = _item(ctx, "doi_unverified", "d.pdf")
    with pytest.raises(PaperNestError) as e:
        preview_resolve(ctx, dup.id, {"action": "use_doi", "doi": "not a doi"})
    assert _code(e) == "invalid_argument"
    ok = preview_resolve(ctx, dup.id, {"action": "use_doi", "doi": "10.1000/abc"})
    assert ok.will_ingest and ok.decision["doi"] == "10.1000/abc"

    si = _item(ctx, "si_pairing", "s.pdf")
    with pytest.raises(PaperNestError) as e:
        preview_resolve(ctx, si.id, {"action": "bind", "citekey": "2099-No-Such-Paper"})
    assert _code(e) == "citekey_not_found"
    assert preview_resolve(ctx, si.id, {"action": "bind", "citekey": CK}).will_ingest


def test_preview_resolve_closed_item(ctx: ServiceContext) -> None:
    item = _item(ctx)
    ctx.state.review_resolve(item.id, {"action": "keep"}, "agent:mcp", dismissed=True)
    with pytest.raises(PaperNestError) as e:
        preview_resolve(ctx, item.id, {"action": "skip"})
    assert _code(e) == "review_closed"


def test_add_local_files(ctx: ServiceContext, tmp_path: Path) -> None:
    a = write_pdf(tmp_path / "a.pdf", ["alpha"])
    b = write_pdf(tmp_path / "b.pdf", ["beta"])
    out = inbox.add_local_files(ctx, [a, b])
    assert [o.inbox for o in out] == ["a.pdf", "b.pdf"]
    assert (ctx.library.root / "inbox" / "a.pdf").is_file()
    # 相同内容不重复
    again = inbox.add_local_files(ctx, [a])
    assert again[0].inbox == "a.pdf"


def test_add_local_files_all_or_nothing(ctx: ServiceContext, tmp_path: Path) -> None:
    good = write_pdf(tmp_path / "good.pdf", ["x"])
    bad = tmp_path / "notes.txt"
    bad.write_text("x", encoding="utf-8")
    empty = tmp_path / "empty.pdf"
    empty.write_bytes(b"")
    for files, code in (
        ([good, bad], "invalid_argument"),
        ([good, empty], "invalid_argument"),
        ([good, tmp_path / "missing.pdf"], "source_missing"),
        ([], "invalid_argument"),
    ):
        with pytest.raises(PaperNestError) as e:
            inbox.add_local_files(ctx, files)
        assert _code(e) == code
    assert not (ctx.library.root / "inbox" / "good.pdf").exists()


def test_plan_init_library(tmp_path: Path) -> None:
    target = tmp_path / "new-lib"
    plan = settings.plan_init_library(target, "测试库")
    assert plan.name == "测试库" and "papernest.toml" in plan.will_create
    assert not target.exists()
    settings.init_library(target, "测试库")
    with pytest.raises(PaperNestError) as e:
        settings.plan_init_library(target, "测试库")
    assert _code(e) == "library_exists"


def test_read_note_text(ctx: ServiceContext) -> None:
    text = papers.read_note_text(ctx, CK)
    assert text.startswith("---") and CK in text
    with pytest.raises(PaperNestError) as e:
        papers.read_note_text(ctx, "2099-No-Such-Paper")
    assert _code(e) == "citekey_not_found"


def test_mcp_export_tool(small_lib_path: Path, tmp_path: Path) -> None:
    from tests.helpers.mcp_env import make_env

    env = make_env(small_lib_path)
    try:
        out = env.ok("export", kind="bib", tags=["膜"], year_from=2022, name="m")
        assert out["applied"] is True and out["paths"] == ["exports/m.bib"]
        assert (small_lib_path / "exports" / "m.bib").is_file()
        outside = tmp_path / "out"
        err = env.err("export", kind="folder", citekeys=[CK], dest=str(outside))
        assert err["code"] == "invalid_argument" and "exports" in err["message"]
        dest = small_lib_path / "exports" / "pick"
        out = env.ok("export", kind="folder", citekeys=[CK], dest=str(dest))
        assert out["applied"] is False and out["folder_plan"]["items"] and not dest.exists()
        out = env.ok("export", kind="folder", citekeys=[CK], dest=str(dest), apply=True)
        assert out["applied"] is True and (dest / f"{CK}.md").is_file()
        # dest 缺省：落在 exports/folder-<时间戳>
        out = env.ok("export", kind="folder", citekeys=[CK])
        assert out["applied"] is False and "/exports/folder-" in out["folder_plan"]["dest"].replace(
            "\\", "/"
        )
        assert (
            env.err("export", kind="bib", citekeys=["2099-No-Such"])["code"] == "invalid_argument"
        )
        assert (
            env.err("export", kind="bib", year_from=2025, year_to=2020)["code"]
            == "invalid_argument"
        )
    finally:
        env.runner.shutdown(wait=False)
        env.ctx.close()


def test_mcp_maintenance_tools(small_lib_path: Path) -> None:
    from tests.helpers.maint import NEW, OTHER, X2, X, note_citekeys
    from tests.helpers.mcp_env import library_digest, make_env

    env = make_env(small_lib_path)
    try:
        before = library_digest(small_lib_path)
        # 预览不改库
        out = env.ok("paper_delete", citekeys=[OTHER])
        assert out["applied"] is False and out["preview"]["citekeys"] == [OTHER]
        out = env.ok("paper_rename", old=X, new=NEW)
        assert out["applied"] is False and out["preview"]["renames"][0]["new"] == NEW
        out = env.ok("paper_merge", winner=X, loser=X2)
        assert out["applied"] is False and out["preview"]["loser"] == X2
        assert env.ok("trash_list") == {"items": []}
        assert library_digest(small_lib_path) == before

        # 超过 5 篇无 confirm：报错且不改库
        cks = note_citekeys(small_lib_path)[:6]
        assert env.err("paper_delete", citekeys=cks, apply=True)["code"] == "confirmation_required"
        assert library_digest(small_lib_path) == before
        assert env.err("paper_delete", citekeys=["2099-No-Such"])["code"] == "citekey_not_found"

        # apply
        out = env.ok("paper_rename", old=X, new=NEW, apply=True)
        assert out["applied"] is True and out["result"]["renamed"] == [{"old": X, "new": NEW}]
        out = env.ok("paper_merge", winner=NEW, loser=X2, apply=True)
        assert out["applied"] is True and out["result"]["trash_id"]
        out = env.ok("paper_delete", citekeys=[OTHER], apply=True)
        assert out["applied"] is True and out["result"]["deleted"] == [OTHER]
        trash = env.ok("trash_list")["items"]
        assert len(trash) == 2
        assert not (small_lib_path / "notes" / f"{OTHER}.md").exists()
    finally:
        env.runner.shutdown(wait=False)
        env.ctx.close()
