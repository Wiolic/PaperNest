"""REST：只有题录的条目（规格 10e 第 9 节）：题录入库、附上 PDF、找 PDF、去标记、导出题录。"""

from __future__ import annotations

import base64
from pathlib import Path

from fastapi.testclient import TestClient

from papernest.core.state import DiscoveryHit
from papernest.services.context import ServiceContext

REFS = Path(__file__).resolve().parents[1] / "fixtures" / "refs"
CK = "2023-JACS-Nickel-Catalyst-Selective"


def _file_source(name: str) -> dict[str, str]:
    data = (REFS / name).read_bytes()
    return {"kind": "file", "filename": name, "data_b64": base64.b64encode(data).decode()}


def test_meta_plan_doi_and_file(client: TestClient) -> None:
    r = client.post(
        "/api/v1/ingest/meta/plan",
        json={"source": {"kind": "doi", "dois": ["10.5555/rest.1", "10.1000/fix.0001"]}},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    verdicts = {i["doi"]: i["verdict"] for i in body["items"]}
    assert verdicts["10.5555/rest.1"] == "new" and verdicts["10.1000/fix.0001"] == "duplicate"
    assert body["write_notes"] is True

    r = client.post("/api/v1/ingest/meta/plan", json={"source": _file_source("sample.ris")})
    assert r.status_code == 200 and r.json()["write_notes"] is False
    assert len(r.json()["items"]) >= 5


def test_meta_plan_rejects_local_path(client: TestClient) -> None:
    r = client.post(
        "/api/v1/ingest/meta/plan",
        json={"source": {"kind": "file", "path": str(REFS / "sample.ris")}},
    )
    assert r.status_code == 422


def test_meta_apply_errors(client: TestClient) -> None:
    r = client.post("/api/v1/ingest/meta/apply", json={"plan_id": "0123456789ab"})
    assert r.status_code == 422  # 计划不存在 = 过期
    dois = [f"10.5555/many.{i}" for i in range(21)]
    plan = client.post(
        "/api/v1/ingest/meta/plan", json={"source": {"kind": "doi", "dois": dois}}
    ).json()
    r = client.post("/api/v1/ingest/meta/apply", json={"plan_id": plan["plan_id"]})
    assert r.status_code == 409  # LLM 次数超过 20 要 confirm
    r = client.post(
        "/api/v1/ingest/meta/apply", json={"plan_id": plan["plan_id"], "selected": ["nope"]}
    )
    assert r.status_code == 422


def test_attach_errors(client: TestClient) -> None:
    body = {"filename": "a.pdf", "data_b64": base64.b64encode(b"%PDF-1.4 x").decode()}
    assert (
        client.post("/api/v1/papers/2099-Fict-Missing-Paper/attach/plan", json=body).status_code
        == 404
    )
    bad = {
        "citekey": CK,
        "path": "C:/elsewhere/a.pdf",
        "pdf_name": "a.pdf",
        "sha256": "0" * 64,
        "pages": 1,
        "char_count": 1,
        "scanned": False,
    }
    assert client.post(f"/api/v1/papers/{CK}/attach/apply", json=bad).status_code == 422
    r = client.post(
        f"/api/v1/papers/{CK}/attach/plan",
        json={"filename": "a.pdf", "data_b64": "!!!"},
    )
    assert r.status_code == 422


def test_clear_basis_and_wanted(client: TestClient) -> None:
    r = client.post(f"/api/v1/papers/{CK}/clear-basis")
    assert r.status_code == 200 and r.json() == {"citekey": CK, "changed": False}
    assert client.post("/api/v1/papers/2099-Fict-Missing-Paper/clear-basis").status_code == 404
    assert client.post("/api/v1/papers/2099-Fict-Missing-Paper/wanted").status_code == 404


def test_export_refs(client: TestClient, small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        run = ctx.state.discovery_run_create("fictional", "backfill", None, None, {})
        ctx.state.discovery_hits_put(
            run.id,
            [
                DiscoveryHit(
                    run_id=run.id,
                    key="h1",
                    doi="10.7777/rest.1",
                    title="Fictional REST export",
                    abstract="Fictional abstract.",
                )
            ],
        )
    finally:
        ctx.close()
    r = client.post(
        f"/api/v1/discovery/runs/{run.id}/export-refs", json={"format": "ris", "keys": ["h1"]}
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["format"] == "ris" and out["path"].endswith(".ris")
    got = client.get(out["url"])
    assert got.status_code == 200 and "AB  - Fictional abstract." in got.text
    r = client.post(f"/api/v1/discovery/runs/{run.id}/export-refs", json={"format": "bibtex"})
    assert r.status_code == 200
    assert (
        client.post("/api/v1/discovery/runs/r-none/export-refs", json={"format": "ris"}).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/discovery/runs/{run.id}/export-refs", json={"format": "ris", "keys": ["x"]}
        ).status_code
        == 422
    )
