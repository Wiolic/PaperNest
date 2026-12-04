"""REST 导出：生成与下载，下载路径不可越出 exports/。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def test_export_then_download(client: TestClient, small_lib_path: Path) -> None:
    resp = client.post("/api/v1/exports/bib", json={"selection": {"tags": ["膜"]}})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kind"] == "bib" and body["paths"] == ["exports/library.bib"]
    dl = client.get("/api/v1/exports/library.bib")
    assert dl.status_code == 200
    assert "attachment" in dl.headers["content-disposition"]
    assert dl.content == (small_lib_path / "exports" / "library.bib").read_bytes()


def test_export_folder_preview_and_errors(client: TestClient, tmp_path: Path) -> None:
    sel = {"citekeys": ["2024-ACSNano-Quantum-Dot-Array"]}
    dest = tmp_path / "out"
    resp = client.post("/api/v1/exports/folder", json={"selection": sel, "dest": str(dest)})
    assert resp.status_code == 200
    assert resp.json()["applied"] is False and resp.json()["folder_plan"]["items"]
    assert not dest.exists()
    resp = client.post("/api/v1/exports/folder", json={"selection": sel})
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "invalid_argument"
    assert client.post("/api/v1/exports/nope", json={}).status_code == 422


@pytest.mark.parametrize(
    "path",
    [
        "..%2F..%2Fx",
        "..%2Flibrary.yaml",
        "%2E%2E%2Fpapernest.toml",
        "..%5C..%5Cpapernest.toml",
        "C%3A%5CWindows%5Cwin.ini",
        "C%3A%2FWindows%2Fwin.ini",
        "%2Fetc%2Fpasswd",
        "nothing.bib",
        "a%2F..%2F..%2Fpapernest.toml",
    ],
)
def test_download_rejects_escapes(client: TestClient, path: str) -> None:
    resp = client.get(f"/api/v1/exports/{path}")
    assert resp.status_code == 404, path
    assert resp.json()["error"]["code"] == "source_missing"


def test_download_literal_dotdot_path(client: TestClient) -> None:
    # 客户端不规范化时（如 curl --path-as-is）
    resp = client.get("/api/v1/exports/../papernest.toml")
    assert resp.status_code in (404, 401)  # 被规范化到别的路由或被拒，都不是 200


def test_export_folder_rejects_relative_dest(client: TestClient) -> None:
    sel = {"citekeys": ["2024-ACSNano-Quantum-Dot-Array"]}
    for dest in ("out", "../out", "C:out"):
        resp = client.post("/api/v1/exports/folder", json={"selection": sel, "dest": dest})
        assert resp.status_code == 422, dest
        assert resp.json()["error"]["code"] == "invalid_argument"
