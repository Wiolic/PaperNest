from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from papernest.core.library import sha256_file
from papernest.services import ingest as ingest_service

TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}


def _err(resp: Any) -> dict[str, Any]:
    return resp.json()["error"]  # type: ignore[no-any-return]


def _pdf(tag: str, size: int = 0) -> bytes:
    return (f"%PDF-1.4 {tag} ".encode() + b"x" * size)[: max(size, 20 + len(tag))]


def _upload(client: TestClient, *files: tuple[str, bytes]) -> Any:
    return client.post(
        "/api/v1/inbox",
        files=[("files", (name, data, "application/pdf")) for name, data in files],
    )


def _inbox_files(app: FastAPI) -> list[Path]:
    inbox: Path = app.state.library_path / "inbox"
    return sorted(p for p in inbox.rglob("*") if p.is_file()) if inbox.exists() else []


# ---- 上传 ----


def test_upload_single_and_list(client: TestClient, app: FastAPI) -> None:
    data = _pdf("one")
    resp = _upload(client, ("paper one.pdf", data))
    assert resp.status_code == 201
    [f] = resp.json()["files"]
    assert f == {"name": "paper one.pdf", "path": "paper one.pdf", "size": len(data)}
    assert (app.state.library_path / "inbox" / f["path"]).read_bytes() == data
    listed = client.get("/api/v1/inbox").json()
    assert [x["path"] for x in listed] == ["paper one.pdf"]
    assert listed[0]["size"] == len(data)


def test_upload_multiple_files_at_once(client: TestClient, app: FastAPI) -> None:
    items = [(f"m{i}.pdf", _pdf(f"m{i}")) for i in range(3)] + [("note.DOCX", _pdf("docx"))]
    resp = _upload(client, *items)
    assert resp.status_code == 201
    assert [f["path"] for f in resp.json()["files"]] == ["m0.pdf", "m1.pdf", "m2.pdf", "note.docx"]
    assert len(_inbox_files(app)) == 4


def test_upload_filename_sanitized_and_no_overwrite(client: TestClient, app: FastAPI) -> None:
    lib: Path = app.state.library_path
    nasty = [
        "../../evil.pdf",
        "..\\..\\evil2.pdf",
        "/etc/abs.pdf",
        "C:\\Windows\\win.pdf",
        "CON.pdf",
        "nul.PDF",
        "a<b>:c|d?.pdf",
    ]
    for i, name in enumerate(nasty):
        resp = _upload(client, (name, _pdf(f"n{i}")))
        assert resp.status_code == 201, (name, resp.text)
    inbox = lib / "inbox"
    got = {p.relative_to(inbox).as_posix() for p in _inbox_files(app)}
    assert len(got) == len(nasty)
    for rel in got:
        assert "/" not in rel and ".." not in rel and ":" not in rel
        assert rel.endswith(".pdf")
    assert {"evil.pdf", "evil2.pdf", "abs.pdf", "win.pdf"} <= got
    reserved = [r for r in got if r.startswith("upload-")]
    assert len(reserved) == 2  # CON.pdf 与 nul.PDF
    # 没有写到 inbox 外面
    assert not (lib / "evil.pdf").exists() and not (lib.parent / "evil.pdf").exists()
    assert not (lib.parent / "evil2.pdf").exists()

    # 同名不同内容：不覆盖，得 (2)；相同内容：不重复写
    first = _upload(client, ("same.pdf", _pdf("v1"))).json()["files"][0]["path"]
    second = _upload(client, ("same.pdf", _pdf("v2"))).json()["files"][0]["path"]
    again = _upload(client, ("same.pdf", _pdf("v1"))).json()["files"][0]["path"]
    assert (first, second) == ("same.pdf", "same (2).pdf")
    assert again == "same.pdf"
    assert (inbox / "same.pdf").read_bytes() == _pdf("v1")
    assert (inbox / "same (2).pdf").read_bytes() == _pdf("v2")
    assert not (inbox / "same (3).pdf").exists()
    digest = hashlib.sha256(_pdf("v1")).hexdigest()
    assert sum(1 for p in _inbox_files(app) if sha256_file(p) == digest) == 1


def test_upload_extension_rejected(client: TestClient, app: FastAPI) -> None:
    for name in ("x.txt", "x.exe", "noext", "x.pdf.sh"):
        resp = _upload(client, (name, _pdf("bad")))
        assert resp.status_code == 422, name
        assert _err(resp)["code"] == "invalid_argument"
    # 一批里有一个不合格：整批都不写
    resp = _upload(client, ("good.pdf", _pdf("g")), ("bad.zip", _pdf("z")))
    assert resp.status_code == 422
    assert _inbox_files(app) == []


def test_upload_extension_case_insensitive(client: TestClient) -> None:
    assert _upload(client, ("UP.PDF", _pdf("up")), ("old.Doc", _pdf("doc"))).status_code == 201


def test_upload_too_large_aborts_and_leaves_nothing(
    client: TestClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ingest_service, "max_upload_bytes", lambda ctx: 1024)
    resp = _upload(client, ("ok.pdf", _pdf("ok")), ("big.pdf", _pdf("big", 5000)))
    assert resp.status_code == 422
    err = _err(resp)
    assert err["code"] == "invalid_argument"
    assert err["details"]["filename"] == "big.pdf"
    assert "max_upload_mb" in err["details"]
    assert _inbox_files(app) == []
    # 刚好等于上限可以
    assert _upload(client, ("edge.pdf", _pdf("edge", 1024))).status_code == 201


def test_upload_limit_comes_from_library_config(client: TestClient, app: FastAPI) -> None:
    ctx = app.state.ctx
    assert ingest_service.max_upload_bytes(ctx) == 200 * 1024 * 1024
    ctx.library.config.ingest.max_upload_mb = 1
    resp = _upload(client, ("big.pdf", _pdf("big", 1024 * 1024 + 1)))
    assert resp.status_code == 422 and _err(resp)["details"]["max_upload_mb"] == 1
    assert _inbox_files(app) == []
    assert _upload(client, ("fit.pdf", _pdf("fit", 1024 * 1024))).status_code == 201


def test_upload_bad_requests(client: TestClient, app: FastAPI) -> None:
    # 不是 multipart
    resp = client.post("/api/v1/inbox", json={"files": []})
    assert resp.status_code == 422 and _err(resp)["code"] == "invalid_argument"
    # multipart 但没有 files 字段
    resp = client.post("/api/v1/inbox", data={"other": "1"}, files=[("nope", ("a.pdf", b"x"))])
    assert resp.status_code == 422
    # 空文件
    resp = _upload(client, ("empty.pdf", b""))
    assert resp.status_code == 422
    assert _inbox_files(app) == []


def test_upload_requires_token(anon: TestClient) -> None:
    resp = anon.post("/api/v1/inbox", files=[("files", ("a.pdf", b"x", "application/pdf"))])
    assert resp.status_code == 401 and _err(resp)["code"] == "unauthorized"


# ---- plan / ingest ----


def test_plan_sees_uploaded_file(client: TestClient) -> None:
    _upload(client, ("plan me.pdf", _pdf("plan")))
    resp = client.post("/api/v1/ingest/plan", json={})
    assert resp.status_code == 200
    body = resp.json()
    assert [f["name"] for f in body["files"]] == ["plan me.pdf"]
    assert body["files"][0]["role"] == "main" and body["files"][0]["status"] == "pending"


def test_plan_invalid_body_422(client: TestClient) -> None:
    resp = client.post("/api/v1/ingest/plan", json={"bogus": 1})
    assert resp.status_code == 422 and _err(resp)["code"] == "invalid_argument"


def test_ingest_returns_202_with_location(client: TestClient, app: FastAPI) -> None:
    resp = client.post("/api/v1/ingest", json={})
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    assert resp.headers["location"] == f"/api/v1/jobs/{job_id}"
    deadline = time.monotonic() + 15
    while True:
        rec = app.state.ctx.state.job_get(job_id)
        assert rec is not None
        if rec.status in TERMINAL or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert rec.kind == "ingest" and rec.status in TERMINAL


def test_ingest_invalid_body_422(client: TestClient) -> None:
    resp = client.post("/api/v1/ingest", json={"limit": "many"})
    assert resp.status_code == 422 and _err(resp)["code"] == "invalid_argument"
